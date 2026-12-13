"""
Account routes: sign-up, login, email verification, username changes,
notifications, credits and admin credit tools.
"""

import os
import re
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import credits
import email_service
from db import get_db
from models import (
    MAX_USERNAME_CHANGES,
    AuthSession,
    CreditTransaction,
    EmailToken,
    Notification,
    User,
    utcnow,
)
from rate_limit import enforce
from security import (
    burn_password_check,
    hash_password,
    hash_token,
    new_token,
    password_missing,
    password_needs_rehash,
    password_problem,
    verify_password,
)

SESSION_LIFETIME = timedelta(days=30)
UNVERIFIED_LIFETIME = timedelta(hours=72)
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,20}$")

router = APIRouter(prefix="/api")


# =========================================================
# Request bodies (extra fields such as "balance" are rejected)
# =========================================================

class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegisterBody(StrictModel):
    email: EmailStr
    # Length and characters are checked by clean_username, which explains
    # exactly what's wrong ("Spaces aren't allowed", ...).
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)   # rules: check_new_password
    # The page the person signed up on, so the email link opens the same site.
    app_url: str | None = Field(default=None, max_length=300)
    # A friend's referral code (optional). Only accepted here, while the account is created.
    referral_code: str | None = Field(default=None, max_length=20)


class PasswordBody(StrictModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


def check_new_password(password, email):
    problem = password_problem(password)
    if problem:
        raise HTTPException(status_code=422, detail={
            "message": problem, "code": "weak_password",
            "missing": [key for key, _text in password_missing(password)],
        })
    if password.strip().lower() == (email or "").lower():
        raise HTTPException(status_code=422, detail="Choose a password that isn't your email.")


class ResendBody(StrictModel):
    app_url: str | None = Field(default=None, max_length=300)


class LoginBody(StrictModel):
    # Email address or username. Browsers sometimes autofill the username
    # here, so both are accepted. The field keeps the name "email" so saved
    # logins and existing clients keep working.
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class VerifyBody(StrictModel):
    token: str = Field(min_length=20, max_length=200)


class UsernameBody(StrictModel):
    username: str = Field(min_length=1, max_length=64)


class NotificationsReadBody(StrictModel):
    ids: list[int] | None = None


class AdminCreditBody(StrictModel):
    amount: int = Field(ge=-credits.MAX_ADMIN_ADJUSTMENT, le=credits.MAX_ADMIN_ADJUSTMENT)
    reason: str = Field(default="", max_length=150)


# =========================================================
# Helpers
# =========================================================

def normalize_email(email):
    return str(email).strip().lower()


def username_problem(username):
    """The specific reason a username isn't allowed, or None if it's fine."""

    if " " in username or any(ch.isspace() for ch in username):
        suggestion = "_".join(username.split())
        hint = f" Try {suggestion}." if suggestion and USERNAME_PATTERN.fullmatch(suggestion) else ""
        return f"Spaces aren't allowed in usernames. Use an underscore instead.{hint}"
    if len(username) < 3:
        return "Usernames need at least 3 characters."
    if len(username) > 20:
        return f"Usernames can be at most 20 characters (yours has {len(username)})."
    bad = []
    for ch in username:
        if not (ch.isascii() and (ch.isalnum() or ch == "_")) and ch not in bad:
            bad.append(ch)
    if bad:
        shown = " ".join(bad[:5])
        return f"Usernames can only use letters, numbers and underscores. Remove: {shown}"
    return None


def clean_username(username):
    username = username.strip()
    problem = username_problem(username)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    return username


def admin_emails():
    raw = os.getenv("ADMIN_EMAILS", "")
    return {email.strip().lower() for email in raw.split(",") if email.strip()}


def is_admin(user):
    return user.email_verified_at is not None and user.email in admin_emails()


def iso(value):
    return value.isoformat() + "Z" if value else None


def _profile_bits(db, user):
    from models import UserProfile
    row = db.get(UserProfile, user.id)
    version = row.avatar_version if row else None
    import headshots
    return {"display_name": row.display_name if row else None,
            "avatar": f"/api/avatars/{user.id}/{version}" if version else None,
            # Picture uploads need image checking configured on the server (IMAGE_MODERATION).
            "pictures_enabled": headshots.moderation_mode() is not None}


def _features(db, user):
    """Features unlocked for this account (e.g. "2k_matchups")."""
    import matchups
    return matchups.features(db, user.id)


def user_payload(db, user):
    available_at = credits.daily_reward_available_at(user)
    now = utcnow()
    unread = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user.id, Notification.read_at.is_(None)
        )
    )
    return {
        "id": user.id,
        "email": user.email,
        "username": user.username,
        "verified": user.email_verified_at is not None,
        "created_at": iso(user.created_at),
        "deletes_at": None if user.email_verified_at else iso(user.created_at + UNVERIFIED_LIFETIME),
        "balance": user.balance,
        "username_changes_left": MAX_USERNAME_CHANGES - user.username_changes,
        "daily_reward": {
            "amount": credits.DAILY_REWARD,
            "available": available_at is None or available_at <= now,
            "available_at": iso(available_at) if available_at and available_at > now else None,
            "last_claimed_at": iso(user.last_daily_reward_at),
        },
        "unread_notifications": unread or 0,
        **_profile_bits(db, user),
        "is_admin": is_admin(user),
        "features": _features(db, user),
        "server_time": iso(now),
    }


def create_session(db, user):
    """Sign a browser in (after a correct password, or right after signing up)."""
    import activity
    activity.record_login(db, user)
    token = new_token()
    db.add(AuthSession(
        token_hash=hash_token(token),
        user_id=user.id,
        expires_at=utcnow() + SESSION_LIFETIME,
    ))
    return token


def issue_verification(db, user):
    """
    Create a verification link. Earlier links keep working until the account's
    72-hour deadline: people often click an older email in the same Gmail thread.
    Returns the raw token.
    """
    now = utcnow()
    token = new_token()
    deletes_at = user.created_at + UNVERIFIED_LIFETIME
    db.add(EmailToken(
        token_hash=hash_token(token),
        user_id=user.id,
        purpose="verify",
        expires_at=deletes_at,
    ))
    return token, max(1, int((deletes_at - now).total_seconds() // 3600))


def notify(db, user_id, kind, title, body="", dedupe_key=None):
    db.add(Notification(user_id=user_id, kind=kind, title=title, body=body, dedupe_key=dedupe_key))


# =========================================================
# Dependencies
# =========================================================

def current_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Please log in.")

    token = authorization[7:].strip()
    session = db.get(AuthSession, hash_token(token)) if token else None

    if session is None or session.expires_at <= utcnow():
        raise HTTPException(status_code=401, detail="Your session has ended. Please log in again.")

    user = db.get(User, session.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Please log in.")

    return user


def verified_user(user: User = Depends(current_user)):
    if user.email_verified_at is None:
        raise HTTPException(status_code=403, detail="Verify your email to use this feature.")
    return user


def admin_or_404(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    """Admin-only pages that shouldn't even admit they exist (Advanced preview, Analytics):
    anyone who isn't a verified admin, signed out included, gets the same 404 as a wrong URL."""
    try:
        user = current_user(authorization, db)
    except HTTPException:
        user = None
    if user is None or not is_admin(user):
        raise HTTPException(status_code=404, detail="Not Found")
    return user


def admin_user(user: User = Depends(current_user)):
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Admin access required.")
    return user


# =========================================================
# Sign-up, login, logout
# =========================================================

@router.post("/auth/register", status_code=201)
def register(body: RegisterBody, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    enforce(request, "register", limit=10, window_seconds=3600)

    email = normalize_email(body.email)
    username = clean_username(body.username)

    check_new_password(body.password, email)

    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    if db.scalar(select(User.id).where(User.username_key == username.lower())):
        raise HTTPException(status_code=409, detail="That username is taken.")

    user = User(
        email=email,
        username=username,
        username_key=username.lower(),
        password_hash=hash_password(body.password),
        created_at=utcnow(),
        balance=0,
    )
    db.add(user)

    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="That email or username is already in use.")

    import referrals
    try:
        referrals.attach_at_signup(db, user, body.referral_code)
    except referrals.ReferralError as error:
        db.rollback()                       # nothing is created: fix or clear the code and try again
        raise HTTPException(status_code=error.status, detail={"message": str(error), "code": "referral"})
    referrals.code_for(db, user.id)         # their own code, from day one
    credits.grant_starting_credits(db, user)
    raw_verify, hours_left = issue_verification(db, user)
    notify(
        db, user.id, "verify_pending", "Verify your email",
        f"We sent a link to {email}. Unverified accounts are deleted 72 hours after sign-up.",
    )
    session_token = create_session(db, user)
    db.commit()
    db.refresh(user)

    background.add_task(
        email_service.send_email,
        email_service.verification_email(email, username, raw_verify, hours_left, body.app_url),
    )

    return {"token": session_token, "user": user_payload(db, user)}


@router.post("/auth/login")
def login(body: LoginBody, request: Request, db: Session = Depends(get_db)):
    identifier = body.email.strip()
    enforce(request, "login", limit=10, window_seconds=300)
    enforce(request, "login-email", limit=8, window_seconds=900, extra=identifier.lower())

    if "@" in identifier:
        try:
            user = db.scalar(select(User).where(User.email == normalize_email(identifier)))
        except HTTPException:
            user = None
    else:
        user = db.scalar(select(User).where(User.username_key == identifier.lower()))

    if user is None:
        burn_password_check(body.password)
        raise HTTPException(status_code=401, detail="Incorrect email, username or password.")

    if not verify_password(user.password_hash, body.password):
        raise HTTPException(status_code=401, detail="Incorrect email, username or password.")

    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)

    token = create_session(db, user)
    db.commit()
    db.refresh(user)
    return {"token": token, "user": user_payload(db, user)}


@router.post("/auth/logout", status_code=204)
def logout(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    if authorization and authorization.lower().startswith("bearer "):
        db.execute(delete(AuthSession).where(AuthSession.token_hash == hash_token(authorization[7:].strip())))
        db.commit()
    return Response(status_code=204)


@router.post("/auth/password")
def change_password(body: PasswordBody, request: Request, authorization: str | None = Header(default=None),
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Change your password. Needs the current one; signs out every other browser."""
    enforce(request, "password-change", limit=6, window_seconds=900, extra=user.id)
    if not verify_password(user.password_hash, body.current_password):
        raise HTTPException(status_code=403, detail={"message": "Your current password is incorrect.", "code": "wrong_password"})
    check_new_password(body.new_password, user.email)
    if verify_password(user.password_hash, body.new_password):
        raise HTTPException(status_code=422, detail="Your new password must be different from the current one.")
    user.password_hash = hash_password(body.new_password)
    keep = hash_token(authorization[7:].strip()) if authorization else ""
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.token_hash != keep))
    db.commit()
    return {"ok": True}


@router.get("/auth/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return user_payload(db, user)


# =========================================================
# Email verification
# =========================================================

@router.post("/auth/verify")
def verify_email(body: VerifyBody, request: Request, db: Session = Depends(get_db)):
    enforce(request, "verify", limit=20, window_seconds=600)

    record = db.get(EmailToken, hash_token(body.token.strip()))
    now = utcnow()

    if record is None or record.purpose != "verify" or record.expires_at <= now:
        raise HTTPException(status_code=400, detail="This verification link is invalid or has expired.")

    user = db.get(User, record.user_id)
    if user is None:
        raise HTTPException(status_code=400, detail="This verification link is invalid or has expired.")

    # Opening a link again is harmless: email scanners (Gmail's included) open
    # links before or after the person does, so a used link still says "verified".
    # Only the request that actually flips the account to verified sends the notice.
    changed = db.execute(
        update(User)
        .where(User.id == user.id, User.email_verified_at.is_(None))
        .values(email_verified_at=now)
    ).rowcount == 1
    already = not changed
    db.execute(
        update(EmailToken)
        .where(EmailToken.token_hash == record.token_hash, EmailToken.used_at.is_(None))
        .values(used_at=now)
    )
    if changed:
        notify(db, user.id, "verified", "Email verified", "Your account is fully set up. Groups and drafts are unlocked.")
        import referrals
        referrals.reward_on_verify(db, user)   # only the request that verified the account pays referral rewards

    db.commit()
    db.refresh(user)
    return {"verified": True, "already_verified": already, "username": user.username}


@router.post("/auth/resend-verification", status_code=202)
def resend_verification(request: Request, background: BackgroundTasks, body: ResendBody | None = None,
                        user: User = Depends(current_user), db: Session = Depends(get_db)):
    if user.email_verified_at is not None:
        raise HTTPException(status_code=400, detail="Your email is already verified.")

    enforce(request, "resend", limit=3, window_seconds=3600, extra=user.id)

    raw_token, hours_left = issue_verification(db, user)
    db.commit()
    background.add_task(
        email_service.send_email,
        email_service.verification_email(user.email, user.username, raw_token, hours_left,
                                         body.app_url if body else None),
    )
    return {"sent": True}


# =========================================================
# Username
# =========================================================

@router.patch("/auth/username")
def change_username(body: UsernameBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
    username = clean_username(body.username)

    if username == user.username:
        raise HTTPException(status_code=400, detail="That's already your username.")

    if user.username_changes >= MAX_USERNAME_CHANGES:
        raise HTTPException(status_code=403, detail="You've used all of your username changes.")

    taken = db.scalar(
        select(User.id).where(User.username_key == username.lower(), User.id != user.id)
    )
    if taken:
        raise HTTPException(status_code=409, detail="That username is taken.")

    # Atomic: the change count can never pass the limit, even with two requests at once.
    result = db.execute(
        update(User)
        .where(User.id == user.id, User.username_changes < MAX_USERNAME_CHANGES)
        .values(
            username=username,
            username_key=username.lower(),
            username_changes=User.username_changes + 1,
        )
    )

    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=403, detail="You've used all of your username changes.")

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="That username is taken.")

    db.refresh(user)
    return user_payload(db, user)


# =========================================================
# Notifications
# =========================================================

@router.get("/notifications")
def list_notifications(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.id.desc())
        .limit(50)
    ).all()
    return [
        {
            "id": n.id,
            "kind": n.kind,
            "title": n.title,
            "body": n.body,
            "created_at": iso(n.created_at),
            "read": n.read_at is not None,
        }
        for n in rows
    ]


@router.post("/notifications/read", status_code=204)
def mark_notifications_read(body: NotificationsReadBody, user: User = Depends(current_user),
                            db: Session = Depends(get_db)):
    query = update(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None))
    if body.ids:
        query = query.where(Notification.id.in_(body.ids))
    db.execute(query.values(read_at=utcnow()))
    db.commit()
    return Response(status_code=204)


# =========================================================
# Credits
# =========================================================

def transaction_payload(tx):
    return {
        "id": tx.id,
        "amount": tx.amount,
        "balance_after": tx.balance_after,
        "kind": tx.kind,
        "description": tx.description,
        "created_at": iso(tx.created_at),
    }


@router.get("/credits/transactions")
def credit_history(before: int | None = None, limit: int = 30,
                   user: User = Depends(current_user), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 100))
    query = select(CreditTransaction).where(CreditTransaction.user_id == user.id)
    if before:
        query = query.where(CreditTransaction.id < before)
    rows = db.scalars(query.order_by(CreditTransaction.id.desc()).limit(limit)).all()
    return {"balance": user.balance, "transactions": [transaction_payload(tx) for tx in rows]}


@router.post("/credits/daily")
def claim_daily(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    try:
        transaction = credits.claim_daily_reward(db, user)
    except credits.RewardNotReady as not_ready:
        raise HTTPException(
            status_code=409,
            detail={"message": "Daily reward already claimed.", "available_at": iso(not_ready.available_at)},
        )
    return {"transaction": transaction_payload(transaction), "user": user_payload(db, user)}


# =========================================================
# Admin credit tools (ADMIN_EMAILS only, enforced on the server)
# =========================================================

def admin_view(user):
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "verified": user.email_verified_at is not None,
        "balance": user.balance,
        "created_at": iso(user.created_at),
    }


@router.get("/admin/users/{user_id}")
def admin_lookup(user_id: str, _admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    target = db.get(User, user_id.strip().lower())
    if target is None:
        raise HTTPException(status_code=404, detail="No user with that ID.")
    return admin_view(target)


@router.post("/admin/users/{user_id}/credits")
def admin_adjust_credits(user_id: str, body: AdminCreditBody, admin: User = Depends(admin_user),
                         db: Session = Depends(get_db)):
    if body.amount == 0:
        raise HTTPException(status_code=422, detail="Enter a non-zero amount.")

    target = db.get(User, user_id.strip().lower())
    if target is None:
        raise HTTPException(status_code=404, detail="No user with that ID.")

    reason = body.reason.strip() or ("Admin grant" if body.amount > 0 else "Admin deduction")

    try:
        credits.apply_credit(
            db, target.id, body.amount, "admin_adjustment", reason,
            f"admin:{admin.id}:{target.id}:{new_token()}", actor_user_id=admin.id,
        )
    except credits.InsufficientCredits:
        db.rollback()
        raise HTTPException(status_code=400, detail="That would take the balance below zero.")

    notify(
        db, target.id, "admin_credits",
        f"{'+' if body.amount > 0 else '−'}{abs(body.amount):,} credits",
        f"Credit adjustment: {reason}",
    )
    db.commit()
    db.refresh(target)
    return admin_view(target)