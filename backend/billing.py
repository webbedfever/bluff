"""Bluff Premium billing: the backend foundation (Stripe, TEST MODE ONLY for now).

Nothing here is purchasable yet. Checkout answers 404 to everyone except admins until
PREMIUM_PURCHASES_ENABLED=1, and a live Stripe key (sk_live_…) is refused outright until
BILLING_ALLOW_LIVE=1. No new paid service: Stripe charges per successful payment only.

Rules this module keeps:
  * Premium is granted ONLY by verified Stripe webhooks (signature checked with STRIPE_WEBHOOK_SECRET).
    The checkout success page, a redirect URL or anything the browser sends never changes access.
  * Bluff never sees or stores card numbers, expiry dates or CVCs: Stripe Checkout and the Stripe
    customer portal collect and update them (invalid numbers, past or invalid expiry dates and declines
    are rejected there, before anything reaches Bluff).
  * Every event is handled once (billing_events), and an older event never overwrites a newer one.

Who has Premium (has_premium): an unexpired PremiumGrant (promo codes), or a subscription that is
  active / trialing ............................ yes
  past_due (a renewal failed; Stripe retries) .. yes, for PREMIUM_GRACE_DAYS after the failure (default 3)
  canceled at period end ........................ yes, until the paid period ends
  unpaid / canceled / incomplete / expired ...... no
  open chargeback ............................... no, until the dispute is won
  refunded period ............................... no, for that period

Endpoints (/api/billing):
  GET  /status     your Premium state (read from Bluff's records, never from the browser)
  POST /checkout   a Stripe Checkout link for Bluff Premium (admins only until purchases are enabled)
  POST /portal     a Stripe customer-portal link: update the card, see invoices, cancel
  POST /webhook    Stripe -> Bluff (signature required)

Environment (all server-side; nothing goes to the browser):
  STRIPE_SECRET_KEY            sk_test_… (a live key is refused unless BILLING_ALLOW_LIVE=1)
  STRIPE_WEBHOOK_SECRET        whsec_… from the webhook endpoint you add in Stripe's dashboard
  STRIPE_PRICE_PREMIUM         price_… for the monthly Bluff Premium price (create it in test mode)
  PREMIUM_PURCHASES_ENABLED    unset = only admins can open Checkout (testing)
  PREMIUM_GRACE_DAYS           days of access after a failed renewal while Stripe retries (default 3)
  SITE_URL                     where Checkout returns (default https://bluffsports.app)
"""

import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timedelta, timezone

import requests
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from accounts import current_user, iso, is_admin, verified_user
from db import get_db
from models import BillingCustomer, BillingEvent, BillingSubscription, PremiumGrant, User, utcnow

router = APIRouter(prefix="/api/billing")
STRIPE_API = "https://api.stripe.com/v1"
SIGNATURE_TOLERANCE = 300          # seconds: a replayed webhook older than this is refused
ACCESS = {"active", "trialing"}


class BillingError(Exception):
    pass


# ---------------------------------------------------------
# Configuration
# ---------------------------------------------------------

def secret_key():
    key = os.getenv("STRIPE_SECRET_KEY", "").strip()
    if not key:
        return None
    if key.startswith(("sk_live_", "rk_live_")) and os.getenv("BILLING_ALLOW_LIVE") != "1":
        raise BillingError("A live Stripe key is set, but live billing isn't approved yet (BILLING_ALLOW_LIVE).")
    return key


def purchases_open():
    return os.getenv("PREMIUM_PURCHASES_ENABLED") == "1"


def grace():
    try:
        return timedelta(days=max(0, int(os.getenv("PREMIUM_GRACE_DAYS", "3"))))
    except ValueError:
        return timedelta(days=3)


def site():
    return os.getenv("SITE_URL", "https://bluffsports.app").rstrip("/")


def _stripe(method, path, data=None, key=None):
    key = key or secret_key()
    if not key:
        raise BillingError("Stripe isn't configured (STRIPE_SECRET_KEY).")
    r = requests.request(method, f"{STRIPE_API}{path}", data=data, auth=(key, ""), timeout=20)
    body = r.json() if r.content else {}
    if r.status_code >= 400:
        raise BillingError((body.get("error") or {}).get("message") or f"Stripe answered {r.status_code}.")
    return body


# ---------------------------------------------------------
# Who has Premium
# ---------------------------------------------------------

def _ts(value):
    return datetime.fromtimestamp(int(value), tz=timezone.utc).replace(tzinfo=None) if value else None


def subscription_gives_access(sub, now=None):
    now = now or utcnow()
    if sub is None or sub.disputed:
        return False
    if sub.refunded_period_end and sub.current_period_end and sub.refunded_period_end >= sub.current_period_end:
        return False
    if sub.status in ACCESS:
        return sub.current_period_end is None or sub.current_period_end > now - timedelta(hours=1)
    if sub.status == "past_due":
        return bool(sub.payment_failed_at and now - sub.payment_failed_at <= grace())
    return False


def premium_state(db, user_id, now=None):
    now = now or utcnow()
    subs = db.scalars(select(BillingSubscription).where(BillingSubscription.user_id == user_id)
                      .order_by(BillingSubscription.updated_at.desc())).all()
    sub = next((s for s in subs if subscription_gives_access(s, now)), subs[0] if subs else None)
    grant_until = db.scalar(select(func.max(PremiumGrant.ends_at)).where(PremiumGrant.user_id == user_id))
    by_sub = subscription_gives_access(sub, now)
    by_grant = bool(grant_until and grant_until > now)
    return {
        "premium": by_sub or by_grant,
        "source": "subscription" if by_sub else "promo" if by_grant else None,
        "promo_until": iso(grant_until) if by_grant else None,
        "subscription": None if sub is None else {
            "status": sub.status, "renews": sub.status in ACCESS and not sub.cancel_at_period_end,
            "current_period_end": iso(sub.current_period_end), "cancel_at_period_end": sub.cancel_at_period_end,
            "payment_failed": sub.status == "past_due", "disputed": sub.disputed, "test_mode": not sub.livemode,
        },
    }


def has_premium(db, user_id):
    return premium_state(db, user_id)["premium"]


# ---------------------------------------------------------
# Webhooks: the only way access changes
# ---------------------------------------------------------

def verify_signature(payload: bytes, header: str, secret: str, now=None, tolerance=SIGNATURE_TOLERANCE):
    """Stripe's scheme: header 't=<unix>,v1=<hex hmac-sha256 of "<t>.<payload>">' (several v1 allowed)."""
    if not secret or not header:
        return False
    parts = {}
    for item in header.split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        t = int((parts.get("t") or [""])[0])
    except ValueError:
        return False
    if abs((now or time.time()) - t) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in parts.get("v1") or [])


def _user_for_customer(db, customer_id):
    row = db.scalar(select(BillingCustomer).where(BillingCustomer.stripe_customer_id == customer_id)) if customer_id else None
    return row.user_id if row else None


def _sub_row(db, sub_id, user_id=None):
    row = db.get(BillingSubscription, sub_id)
    if row is None and user_id:
        row = BillingSubscription(stripe_subscription_id=sub_id, user_id=user_id, status="incomplete")
        db.add(row)
    return row


def apply_event(db, event):
    """Apply one verified Stripe event. Returns a short outcome string. Idempotent."""
    etype, obj = event.get("type", ""), (event.get("data") or {}).get("object") or {}
    created = _ts(event.get("created")) or utcnow()
    live = bool(event.get("livemode"))

    if etype == "checkout.session.completed":
        user_id = obj.get("client_reference_id") or (obj.get("metadata") or {}).get("bluff_user")
        customer = obj.get("customer")
        if not (user_id and customer and db.get(User, user_id)):
            return "ignored: no Bluff account on this checkout"
        if db.get(BillingCustomer, user_id) is None and _user_for_customer(db, customer) is None:
            db.add(BillingCustomer(user_id=user_id, stripe_customer_id=customer, livemode=live))
        if obj.get("subscription"):
            row = _sub_row(db, obj["subscription"], user_id)
            row.livemode = live
        return "linked"                      # access comes from the subscription events, not from checkout itself

    if etype.startswith("customer.subscription."):
        user_id = _user_for_customer(db, obj.get("customer")) or (obj.get("metadata") or {}).get("bluff_user")
        if not user_id or not db.get(User, user_id):
            return "ignored: unknown customer"
        row = _sub_row(db, obj["id"], user_id)
        if row.stripe_event_at and row.stripe_event_at > created:
            return "ignored: older than what's recorded"
        items = ((obj.get("items") or {}).get("data") or [{}])
        period_end = obj.get("current_period_end") or (items[0] or {}).get("current_period_end")
        row.status = "canceled" if etype == "customer.subscription.deleted" else str(obj.get("status") or row.status)
        row.price_id = ((items[0] or {}).get("price") or {}).get("id") or row.price_id
        row.current_period_end = _ts(period_end) or row.current_period_end
        row.cancel_at_period_end = bool(obj.get("cancel_at_period_end"))
        row.canceled_at = _ts(obj.get("canceled_at")) or (created if row.status == "canceled" else None)
        if row.status in ACCESS:
            row.payment_failed_at = None
        row.livemode, row.stripe_event_at, row.updated_at = live, created, utcnow()
        return f"subscription {row.status}"

    if etype in ("invoice.paid", "invoice.payment_succeeded", "invoice.payment_failed"):
        sub_id = obj.get("subscription") or ((obj.get("parent") or {}).get("subscription_details") or {}).get("subscription")
        row = db.get(BillingSubscription, sub_id) if sub_id else None
        if row is None:
            return "ignored: no subscription"
        if etype == "invoice.payment_failed":
            row.payment_failed_at = created
            if row.status in ACCESS:
                row.status = "past_due"          # Stripe also sends subscription.updated; this keeps the grace clock honest
            row.updated_at = utcnow()
            return "payment failed"
        row.payment_failed_at = None
        row.updated_at = utcnow()
        return "paid"

    if etype == "charge.refunded":
        row = _sub_for_charge(db, obj)
        if row is None:
            return "ignored: no subscription"
        if obj.get("refunded"):                  # fully refunded: that period gives no access
            row.refunded_period_end = row.current_period_end
            row.updated_at = utcnow()
            return "refunded"
        return "partial refund"

    if etype in ("charge.dispute.created", "charge.dispute.closed"):
        row = _sub_for_charge(db, obj)
        if row is None:
            return "ignored: no subscription"
        # Opened: Premium pauses. Won: it comes back. Lost: the money went back to the card, so it stays off.
        row.disputed = etype == "charge.dispute.created" or obj.get("status") != "won"
        row.updated_at = utcnow()
        return "dispute " + ("opened" if etype.endswith("created") else str(obj.get("status")))

    return "ignored: not used"


def _sub_for_charge(db, obj):
    user_id = _user_for_customer(db, obj.get("customer"))
    if not user_id:
        return None
    return db.scalar(select(BillingSubscription).where(BillingSubscription.user_id == user_id)
                     .order_by(BillingSubscription.updated_at.desc()))


@router.post("/webhook", include_in_schema=False)
async def webhook(request: Request, stripe_signature: str | None = Header(default=None), db: Session = Depends(get_db)):
    payload = await request.body()
    secret = os.getenv("STRIPE_WEBHOOK_SECRET", "")
    if not verify_signature(payload, stripe_signature or "", secret):
        raise HTTPException(status_code=400, detail="Invalid signature.")
    try:
        event = json.loads(payload)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid payload.")
    if event.get("livemode") and os.getenv("BILLING_ALLOW_LIVE") != "1":
        return {"received": True, "outcome": "ignored: live mode isn't enabled"}
    if not event.get("id") or db.get(BillingEvent, event["id"]):
        return {"received": True, "outcome": "duplicate"}
    outcome = apply_event(db, event)
    obj = (event.get("data") or {}).get("object") or {}
    db.add(BillingEvent(event_id=event["id"], type=str(event.get("type"))[:64], livemode=bool(event.get("livemode")),
                        user_id=_user_for_customer(db, obj.get("customer")) or obj.get("client_reference_id"), outcome=outcome[:120]))
    try:
        db.commit()
    except IntegrityError:                      # the same event arriving twice at once
        db.rollback()
        return {"received": True, "outcome": "duplicate"}
    return {"received": True, "outcome": outcome}


# ---------------------------------------------------------
# Account endpoints
# ---------------------------------------------------------

@router.get("/status")
def status(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return {**premium_state(db, user.id), "purchases_open": purchases_open(), "configured": bool(os.getenv("STRIPE_SECRET_KEY"))}


def _customer(db, user):
    row = db.get(BillingCustomer, user.id)
    if row:
        return row.stripe_customer_id
    created = _stripe("POST", "/customers", {"email": user.email, "metadata[bluff_user]": user.id})
    db.add(BillingCustomer(user_id=user.id, stripe_customer_id=created["id"], livemode=bool(created.get("livemode"))))
    db.commit()
    return created["id"]


@router.post("/checkout")
def checkout(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    if not (purchases_open() or is_admin(user)):
        raise HTTPException(status_code=404, detail="Not Found")      # not purchasable yet
    if premium_state(db, user.id)["source"] == "subscription":
        raise HTTPException(status_code=409, detail="You already have Bluff Premium.")
    price = os.getenv("STRIPE_PRICE_PREMIUM", "")
    if not price:
        raise HTTPException(status_code=503, detail="Bluff Premium isn't set up yet.")
    try:
        session = _stripe("POST", "/checkout/sessions", {
            "mode": "subscription", "customer": _customer(db, user), "client_reference_id": user.id,
            "line_items[0][price]": price, "line_items[0][quantity]": "1",
            "subscription_data[metadata][bluff_user]": user.id, "metadata[bluff_user]": user.id,
            # The success page only says "processing": access arrives with the webhook.
            "success_url": f"{site()}/#account?premium=processing", "cancel_url": f"{site()}/#account?premium=canceled",
            "allow_promotion_codes": "false",
        })
    except BillingError as error:
        raise HTTPException(status_code=502, detail=str(error))
    return {"url": session["url"]}


@router.post("/portal")
def portal(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = db.get(BillingCustomer, user.id)
    if row is None:
        raise HTTPException(status_code=404, detail="No billing account yet.")
    try:
        session = _stripe("POST", "/billing_portal/sessions", {"customer": row.stripe_customer_id, "return_url": f"{site()}/#account"})
    except BillingError as error:
        raise HTTPException(status_code=502, detail=str(error))
    return {"url": session["url"]}
