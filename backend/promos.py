"""
Promo codes.

Every code is exactly four letters, a hyphen and four digits (XMAS-2026).
People can type it in any case; it's matched against the exact code a
developer created, never transformed, guessed or completed. A code that
doesn't exist, has been removed, expired or switched off gives nothing.

Redemption happens in one database transaction:
  1. the code is looked up and checked (active, not expired, not used up);
  2. a PromoRedemption row is inserted; (code, account, n) is unique, so a
     standard code can't be redeemed twice by one account, even by two
     requests at the same moment;
  3. the code's redemption counter is raised with a conditional UPDATE that
     also enforces max_redemptions;
  4. the reward is given (credits through the ledger with an idempotency key).
If any step fails, nothing is kept.

The developer testing code is a separate code (rotating=True) that the server
replaces every three days. It gives 1,000 credits, works for any number of
accounts (and more than once per account) and is only shown to developers.
"""

import re
import secrets
import string
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import credits
from accounts import StrictModel, admin_user, iso, verified_user
from db import get_db
from models import PremiumGrant, PromoCode, PromoRedemption, User, utcnow
from rate_limit import enforce

router = APIRouter(prefix="/api", tags=["promos"])

CODE_RE = re.compile(r"^[A-Z]{4}-[0-9]{4}$")
DEV_CODE_DAYS = 3
DEV_CODE_CREDITS = 1_000
MAX_CREDIT_REWARD = 100_000
MAX_PREMIUM_DAYS = 366


class PromoError(Exception):
    pass


# ---------- Rewards (add a kind here; redemption doesn't change) ----------

def _grant_credits(db, user, code, redemption):
    credits.apply_credit(db, user.id, code.reward_value, "promo", f"Promo code {code.code}",
                         f"promo:{code.id}:{user.id}:{redemption.n}", reference=f"promo:{code.id}")
    return f"+{code.reward_value:,} Credits"


def _grant_premium(db, user, code, redemption):
    now = utcnow()
    current_end = db.scalar(select(func.max(PremiumGrant.ends_at)).where(PremiumGrant.user_id == user.id))
    start = current_end if current_end and current_end > now else now
    db.add(PremiumGrant(user_id=user.id, source=f"promo:{code.code}", starts_at=start,
                        ends_at=start + timedelta(days=code.reward_value)))
    months = code.reward_value // 30
    return f"{months} month{'s' if months != 1 else ''} of Bluff Premium" if code.reward_value % 30 == 0 else f"{code.reward_value} days of Bluff Premium"


REWARDS = {
    "credits": {"label": "Credits", "grant": _grant_credits, "max": MAX_CREDIT_REWARD},
    "premium_days": {"label": "Premium days", "grant": _grant_premium, "max": MAX_PREMIUM_DAYS},
}


def normalize(text):
    """What people type -> the stored form (uppercase, trimmed). Not a correction: it must still match exactly."""
    return str(text or "").strip().upper()


def random_code(db):
    for _ in range(50):
        code = "".join(secrets.choice(string.ascii_uppercase) for _ in range(4)) + "-" + "".join(secrets.choice(string.digits) for _ in range(4))
        import matchups
        if db.scalar(select(PromoCode.id).where(PromoCode.code == code)) is None and not matchups.is_unlock_code(code):
            return code
    raise RuntimeError("couldn't find an unused promo code")


def ensure_dev_code(db, now=None):
    """The current developer testing code, made (and the old one retired) every three days."""

    now = now or utcnow()
    current = db.scalar(
        select(PromoCode).where(PromoCode.rotating.is_(True), PromoCode.active.is_(True), PromoCode.removed_at.is_(None))
        .order_by(PromoCode.id.desc()).limit(1)
    )
    if current is not None and current.expires_at and current.expires_at > now:
        return current
    db.execute(update(PromoCode).where(PromoCode.rotating.is_(True), PromoCode.active.is_(True)).values(active=False))
    code = PromoCode(code=random_code(db), reward_kind="credits", reward_value=DEV_CODE_CREDITS,
                     description="Developer testing code (rotates every 3 days)", policy="repeatable",
                     rotating=True, created_at=now, expires_at=now + timedelta(days=DEV_CODE_DAYS))
    db.add(code)
    db.commit()
    return code


def redeem(db, user, raw):
    """Redeem a code for this account. Returns (code, message). Raises PromoError with what to show."""

    text = normalize(raw)
    if not CODE_RE.match(text):
        raise PromoError("Invalid promo code.")
    if db.scalar(select(PromoCode.id).where(PromoCode.rotating.is_(True))) is not None:
        ensure_dev_code(db)   # retire an expired testing code before looking anything up
    code = db.scalar(select(PromoCode).where(PromoCode.code == text))
    now = utcnow()
    if code is None or code.removed_at is not None:
        raise PromoError("Invalid promo code.")
    if code.expires_at is not None and code.expires_at <= now:
        raise PromoError("This promo code has expired.")
    if not code.active:
        raise PromoError("This promo code is no longer available.")
    reward = REWARDS.get(code.reward_kind)
    if reward is None:
        raise PromoError("This promo code is no longer available.")

    if code.policy == "repeatable":
        n = (db.scalar(select(func.max(PromoRedemption.n)).where(PromoRedemption.code_id == code.id,
                                                                PromoRedemption.user_id == user.id)) or 0) + 1
    else:
        n = 1
    redemption = PromoRedemption(code_id=code.id, user_id=user.id, n=n, redeemed_at=now)
    db.add(redemption)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        if code.policy == "repeatable":
            raise PromoError("That code is already being redeemed. Try again in a moment.")
        raise PromoError("This code has already been redeemed.")

    used = db.execute(
        update(PromoCode)
        .where(PromoCode.id == code.id, PromoCode.active.is_(True),
               (PromoCode.max_redemptions.is_(None)) | (PromoCode.redemptions < PromoCode.max_redemptions))
        .values(redemptions=PromoCode.redemptions + 1)
    )
    if used.rowcount != 1:
        db.rollback()
        raise PromoError("This promo code is no longer available.")
    try:
        message = reward["grant"](db, user, code, redemption)
    except credits.DuplicateTransaction:
        db.rollback()
        raise PromoError("This code has already been redeemed.")
    db.commit()
    return code, message


# ---------- People ----------

class RedeemBody(StrictModel):
    code: str = Field(min_length=1, max_length=20)


@router.post("/promos/redeem")
def redeem_code(body: RedeemBody, request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    enforce(request, "promo", limit=10, window_seconds=600)
    enforce(request, "promo-user", limit=10, window_seconds=600, extra=user.id)
    import matchups                         # the permanent feature unlock rides on the same box
    text = normalize(body.code)
    ordinary = CODE_RE.match(text) and db.scalar(select(PromoCode.id).where(PromoCode.code == text)) is not None
    unlocked = None if ordinary else matchups.try_unlock(db, user, text)
    if unlocked:
        return {"message": unlocked, "reward_kind": "feature", "reward_value": 0, "feature": matchups.FEATURE,
                "balance": user.balance}
    try:
        code, message = redeem(db, user, body.code)
    except PromoError as error:
        raise HTTPException(status_code=400, detail=str(error))
    db.refresh(user)
    return {"message": f"Promo code redeemed! {message}", "reward_kind": code.reward_kind,
            "reward_value": code.reward_value, "balance": user.balance}


@router.get("/promos/mine")
def my_redemptions(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    rows = db.execute(
        select(PromoRedemption, PromoCode).join(PromoCode, PromoCode.id == PromoRedemption.code_id)
        .where(PromoRedemption.user_id == user.id).order_by(PromoRedemption.id.desc()).limit(50)
    ).all()
    premium_until = db.scalar(select(func.max(PremiumGrant.ends_at)).where(PremiumGrant.user_id == user.id))
    return {
        "redeemed": [{"code": c.code if not c.rotating else "Testing code", "reward_kind": c.reward_kind,
                      "reward_value": c.reward_value, "at": iso(r.redeemed_at)} for r, c in rows],
        "premium_until": iso(premium_until) if premium_until and premium_until > utcnow() else None,
    }


# ---------- Developers (ADMIN_EMAILS only) ----------

class PromoCreateBody(StrictModel):
    code: str | None = Field(default=None, max_length=9)      # leave empty to generate one
    reward_kind: str = Field(pattern="^(credits|premium_days)$")
    reward_value: int = Field(ge=1)
    description: str = Field(default="", max_length=120)
    expires_at: str | None = None                             # ISO date or datetime (UTC)
    max_redemptions: int | None = Field(default=None, ge=1, le=1_000_000)


class PromoUpdateBody(StrictModel):
    active: bool


def _admin_payload(code):
    return {"id": code.id, "code": code.code, "reward_kind": code.reward_kind, "reward_value": code.reward_value,
            "description": code.description, "policy": code.policy, "max_redemptions": code.max_redemptions,
            "redemptions": code.redemptions, "active": code.active, "rotating": code.rotating,
            "created_at": iso(code.created_at), "expires_at": iso(code.expires_at), "removed_at": iso(code.removed_at)}


def _parse_when(text):
    from datetime import datetime, timezone
    if not text:
        return None
    try:
        value = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail="Use a date like 2026-12-31.")
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    if len(str(text)) == 10:
        value = value + timedelta(days=1) - timedelta(seconds=1)   # a date means "through the end of that day" (UTC)
    return value


@router.get("/admin/promos")
def list_codes(_admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    ensure_dev_code(db)
    codes = db.scalars(select(PromoCode).where(PromoCode.removed_at.is_(None)).order_by(PromoCode.id.desc()).limit(200)).all()
    return {"codes": [_admin_payload(c) for c in codes]}


@router.get("/admin/promos/dev-code")
def dev_code(_admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    return _admin_payload(ensure_dev_code(db))


@router.post("/admin/promos", status_code=201)
def create_code(body: PromoCreateBody, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    if body.reward_value > REWARDS[body.reward_kind]["max"]:
        raise HTTPException(status_code=422, detail=f"That reward is too large (max {REWARDS[body.reward_kind]['max']:,}).")
    code = normalize(body.code) if body.code else random_code(db)
    if not CODE_RE.match(code):
        raise HTTPException(status_code=422, detail="Codes are four letters, a hyphen and four digits, like XMAS-2026.")
    import matchups
    if matchups.is_unlock_code(code):
        raise HTTPException(status_code=409, detail="That code already exists (codes are never reused).")
    expires = _parse_when(body.expires_at)
    if expires is not None and expires <= utcnow():
        raise HTTPException(status_code=422, detail="That expiration date has already passed.")
    row = PromoCode(code=code, reward_kind=body.reward_kind, reward_value=body.reward_value, description=body.description,
                    policy="once_per_account", max_redemptions=body.max_redemptions, created_by=admin.id, expires_at=expires)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="That code already exists (codes are never reused).")
    return _admin_payload(row)


@router.patch("/admin/promos/{code_id}")
def update_code(code_id: int, body: PromoUpdateBody, _admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    row = db.get(PromoCode, code_id)
    if row is None or row.removed_at is not None:
        raise HTTPException(status_code=404, detail="Code not found.")
    if row.rotating and body.active:
        raise HTTPException(status_code=409, detail="The testing code turns itself on and off as it rotates.")
    row.active = body.active
    db.commit()
    return _admin_payload(row)


@router.delete("/admin/promos/{code_id}", status_code=204)
def remove_code(code_id: int, _admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Removing keeps the row (so the code is never reused and redemptions keep their history) but kills it for good."""
    row = db.get(PromoCode, code_id)
    if row is not None and row.removed_at is None:
        row.active = False
        row.removed_at = utcnow()
        db.commit()
    return None
