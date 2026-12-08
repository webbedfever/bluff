"""
Friend referrals: every account has one permanent code; a new account can use one
code, only while signing up; both people get credits once the new account verifies
its email.

Rules are enforced here, on the server:
- a code is claimed at registration only (there is no other way to claim one), once,
  and the attribution (Referral row, unique per referred account) is never changed;
- nobody refers themselves, and two accounts can't refer each other;
- each account: at most MAX_SUCCESSFUL referrals (lifetime, counted from the credit
  ledger so deleting accounts doesn't free slots) and MAX_INVITES "Text a friend" taps;
- each reward is paid once (credit idempotency keys), and an email inbox that already
  earned a reward (Gmail dots and +tags ignored) can't earn another with a new account.
Concurrency: the referrer's code row is locked (SELECT ... FOR UPDATE on Postgres;
SQLite runs one writer at a time), so two sign-ups at once can't pass the limit.
"""

import os
import secrets
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import credits
import email_service
from db import get_db
from models import CreditTransaction, Referral, ReferralCode, ReferralEmailUse, ReferralInvite, User, utcnow

# Rewards and limits live here (env overrides for testing), nowhere else.
REWARD_REFERRER = int(os.getenv("REFERRAL_REWARD_REFERRER", "500"))
REWARD_REFERRED = int(os.getenv("REFERRAL_REWARD_REFERRED", "500"))
MAX_SUCCESSFUL = 5
MAX_INVITES = 5
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no 0/O or 1/I mix-ups
CODE_LENGTH = 8
SMS_TEXT = ("Hey! I'm using Bluff, an NBA platform with stats, player props, analytics, and Groups. "
            "Join so we can go head-to-head in a Group! Sign up here: {link}")

router = APIRouter(prefix="/api/referrals", tags=["referrals"])


class ReferralError(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def normalize_code(raw):
    return "".join(ch for ch in str(raw or "").upper() if ch.isalnum())[:CODE_LENGTH + 4]


def email_key(email):
    """The inbox behind an address: lowercase, "+tag" removed, and Gmail's ignored dots removed."""
    local, _, domain = str(email or "").strip().lower().partition("@")
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


def code_for(db, user_id):
    """The account's code, made the first time it's needed (accounts from before referrals get one too)."""
    row = db.get(ReferralCode, user_id)
    if row is not None:
        return row.code
    for _ in range(20):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        if db.scalar(select(ReferralCode.user_id).where(ReferralCode.code == code)):
            continue
        try:
            with db.begin_nested():
                db.add(ReferralCode(user_id=user_id, code=code))
            return code
        except IntegrityError:          # the same code picked at the same moment, or the row was just made
            existing = db.get(ReferralCode, user_id)
            if existing is not None:
                return existing.code
    raise RuntimeError("Could not make a unique referral code.")


def link_for(code, app_url=None):
    return f"{email_service.frontend_url().rstrip('/')}/?ref={quote(code)}#register"


def rewarded_count(db, user_id):
    """Lifetime successful referrals, from the append-only credit ledger."""
    return db.scalar(select(func.count()).select_from(CreditTransaction).where(
        CreditTransaction.user_id == user_id, CreditTransaction.kind == "referral_reward")) or 0


def pending_count(db, user_id):
    return db.scalar(select(func.count()).select_from(Referral).where(
        Referral.referrer_id == user_id, Referral.status == "pending")) or 0


def _lock_code(db, code):
    query = select(ReferralCode).where(ReferralCode.code == code)
    if db.get_bind().dialect.name == "postgresql":
        query = query.with_for_update()
    return db.scalar(query)


def owner_of(db, raw_code):
    code = normalize_code(raw_code)
    row = db.scalar(select(ReferralCode).where(ReferralCode.code == code)) if code else None
    return db.get(User, row.user_id) if row else None


def attach_at_signup(db, new_user, raw_code):
    """Record who invited a brand-new account (the caller commits with the account). Raises ReferralError."""
    code = normalize_code(raw_code)
    if not code:
        return None
    row = _lock_code(db, code)
    if row is None:
        raise ReferralError("That referral code doesn't exist. Check it, or leave the field empty.")
    referrer_id = row.user_id
    if referrer_id == new_user.id:
        raise ReferralError("You can't use your own referral code.")
    if db.scalar(select(Referral.id).where(Referral.referred_id == new_user.id)):
        raise ReferralError("This account already used a referral code.", 409)
    if db.scalar(select(Referral.id).where(Referral.referrer_id == new_user.id, Referral.referred_id == referrer_id)):
        raise ReferralError("Two accounts can't refer each other.", 409)
    if rewarded_count(db, referrer_id) + pending_count(db, referrer_id) >= MAX_SUCCESSFUL:
        raise ReferralError("That referral code has reached its limit of 5 friends. You can still sign up without it.", 409)
    referral = Referral(referrer_id=referrer_id, referred_id=new_user.id, code=code, email_key=email_key(new_user.email))
    db.add(referral)
    db.flush()
    return referral


def reward_on_verify(db, user):
    """Called once, when an account's email becomes verified. Pays both people (the caller commits)."""
    from notify import notify

    referral = db.scalar(select(Referral).where(Referral.referred_id == user.id))
    if referral is None or referral.status != "pending":
        return None
    _lock_code(db, referral.code)
    reason = None
    if db.get(ReferralEmailUse, referral.email_key) is not None:
        reason = "This email already earned a referral reward"
    elif rewarded_count(db, referral.referrer_id) >= MAX_SUCCESSFUL:
        reason = "The inviter already has 5 successful referrals"
    elif db.get(User, referral.referrer_id) is None:
        reason = "The inviter's account no longer exists"
    if reason:
        referral.status, referral.reason = "not_rewarded", reason
        return referral
    referrer = db.get(User, referral.referrer_id)
    try:
        with db.begin_nested():
            db.add(ReferralEmailUse(email_key=referral.email_key))
            credits.apply_credit(db, referral.referrer_id, REWARD_REFERRER, "referral_reward",
                                 f"Referral: @{user.username} joined Bluff", f"referral:{referral.id}:referrer",
                                 reference=str(referral.id))
            credits.apply_credit(db, user.id, REWARD_REFERRED, "referral_bonus",
                                 f"Joined with @{referrer.username}'s referral code", f"referral:{referral.id}:referred",
                                 reference=str(referral.id))
    except (IntegrityError, credits.DuplicateTransaction):
        return referral                    # already paid by another request
    referral.status, referral.rewarded_at = "rewarded", utcnow()
    notify(db, referral.referrer_id, "referrals", f"+{REWARD_REFERRER} credits: @{user.username} joined",
           "Thanks for inviting a friend to Bluff.", link="#friends", dedupe_key=f"referral-reward:{referral.id}:referrer")
    notify(db, user.id, "referrals", f"+{REWARD_REFERRED} credits for joining with a referral",
           f"@{referrer.username} invited you to Bluff.", link="#account", dedupe_key=f"referral-reward:{referral.id}:referred")
    return referral


# =========================================================
# Routes
# =========================================================

def _verified():
    from accounts import verified_user
    return verified_user


def _current():
    from accounts import current_user
    return current_user


def summary(db, user):
    code = code_for(db, user.id)
    db.commit()
    rows = db.execute(select(Referral, User.username).join(User, User.id == Referral.referred_id)
                      .where(Referral.referrer_id == user.id).order_by(Referral.id.desc())).all()
    invites = db.scalar(select(func.count()).select_from(ReferralInvite).where(ReferralInvite.user_id == user.id)) or 0
    earned = db.scalar(select(func.coalesce(func.sum(CreditTransaction.amount), 0)).where(
        CreditTransaction.user_id == user.id, CreditTransaction.kind.in_(("referral_reward", "referral_bonus")))) or 0
    joined = db.scalar(select(Referral).where(Referral.referred_id == user.id))
    inviter = db.get(User, joined.referrer_id) if joined else None
    label = {"pending": "Waiting for them to verify their email", "rewarded": "Joined · you both got credits",
             "not_rewarded": "Joined · no reward"}
    return {
        "code": code, "link": link_for(code),
        "sms_text": SMS_TEXT.format(link=link_for(code)),
        "invites_used": invites, "invites_max": MAX_INVITES,
        "successful": rewarded_count(db, user.id), "successful_max": MAX_SUCCESSFUL,
        "pending": pending_count(db, user.id),
        "credits_earned": int(earned),
        "rewards": {"referrer": REWARD_REFERRER, "referred": REWARD_REFERRED},
        "invited_by": {"username": inviter.username} if inviter else None,
        "history": [{"username": name, "status": r.status, "label": label.get(r.status, r.status),
                     "reason": r.reason, "joined_at": r.created_at.isoformat() + "Z"} for r, name in rows],
    }


@router.get("/me")
def my_referrals(user: User = Depends(_current()), db: Session = Depends(get_db)):
    return summary(db, user)


@router.post("/invites")
def use_invite(user: User = Depends(_verified()), db: Session = Depends(get_db)):
    """Uses one of the 5 "Text a friend" slots and returns the message to put in the phone's composer."""
    code = code_for(db, user.id)
    _lock_code(db, code)
    used = db.scalar(select(func.count()).select_from(ReferralInvite).where(ReferralInvite.user_id == user.id)) or 0
    if used >= MAX_INVITES:
        raise HTTPException(status_code=409, detail="You've used all 5 text invites. You can still copy your link and share it.")
    try:
        with db.begin_nested():
            db.add(ReferralInvite(user_id=user.id, n=used + 1))   # (user, slot) is unique: a double tap can't use 6
    except IntegrityError:
        raise HTTPException(status_code=409, detail="That invite was just used. Try again.")
    db.commit()
    link = link_for(code)
    text = SMS_TEXT.format(link=link)
    return {"text": text, "sms_url": "sms:?&body=" + quote(text), "invites_used": used + 1, "invites_max": MAX_INVITES}


@router.get("/check/{code}")
def check_code(code: str, request: Request, db: Session = Depends(get_db)):
    """For the sign-up page: does this code exist, and whose is it (usernames are public)."""
    from rate_limit import enforce
    enforce(request, "referral-check", limit=30, window_seconds=600)
    owner = owner_of(db, code)
    if owner is None:
        raise HTTPException(status_code=404, detail="That referral code doesn't exist.")
    return {"code": normalize_code(code), "username": owner.username}
