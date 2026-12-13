"""Bluff Premium billing foundation: Premium only through signed Stripe webhooks, the whole subscription
lifecycle, and nothing purchasable yet. No network: Stripe's answers are faked; webhooks are signed here
exactly as Stripe signs them."""
import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

import billing
import db as db_module
from accounts import router as accounts_router
from models import BillingSubscription, PremiumGrant, User, utcnow
from rate_limit import limiter
from tests.conftest import auth, token_from_email

SECRET = "whsec_test_123"
NOW = int(time.time())


@pytest.fixture()
def client(db_url, outbox, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    monkeypatch.setenv("STRIPE_PRICE_PREMIUM", "price_test_premium")
    monkeypatch.delenv("PREMIUM_PURCHASES_ENABLED", raising=False)
    monkeypatch.delenv("BILLING_ALLOW_LIVE", raising=False)
    calls = []

    def fake_stripe(method, path, data=None, key=None):
        billing.secret_key()                                   # the live-key guard runs as in production
        calls.append((method, path, dict(data or {})))
        if path == "/customers":
            return {"id": "cus_T1", "livemode": False}
        if path == "/checkout/sessions":
            return {"id": "cs_T1", "url": "https://checkout.stripe.com/c/pay/cs_T1"}
        if path == "/billing_portal/sessions":
            return {"url": "https://billing.stripe.com/p/session/T1"}
        raise AssertionError(path)
    monkeypatch.setattr(billing, "_stripe", fake_stripe)
    db_module.init_db(db_url)
    limiter.reset()
    app = FastAPI()
    app.include_router(accounts_router)
    app.include_router(billing.router)
    c = TestClient(app)
    c.stripe_calls = calls
    yield c
    db_module.get_engine().dispose()


def member(client, outbox, name, email):
    r = client.post("/api/auth/register", json={"email": email, "username": name, "password": "Hoops-2026!"})
    msg = [m for m in outbox if m.to == email and "Verify" in m.subject][-1]
    client.post("/api/auth/verify", json={"token": token_from_email(msg)})
    return auth(r.json()["token"]), r.json()["user"]["id"]


def signed(event, secret=SECRET, t=None):
    body = json.dumps(event).encode()
    t = t or int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return body, {"Stripe-Signature": f"t={t},v1={sig}", "Content-Type": "application/json"}


def send(client, event, **kw):
    body, headers = signed(event, **kw)
    return client.post("/api/billing/webhook", content=body, headers=headers)


_n = [0]


def ev(etype, obj, created=None):
    _n[0] += 1
    return {"id": f"evt_{_n[0]}", "type": etype, "livemode": False, "created": created or NOW + _n[0], "data": {"object": obj}}


def sub_obj(status="active", period_end=None, cancel=False):
    return {"id": "sub_T1", "customer": "cus_T1", "status": status, "cancel_at_period_end": cancel,
            "current_period_end": period_end or NOW + 30 * 86400, "items": {"data": [{"price": {"id": "price_test_premium"}}]}}


def premium(client, h):
    return client.get("/api/billing/status", headers=h).json()


def subscribe(client, uid):
    assert send(client, ev("checkout.session.completed", {"client_reference_id": uid, "customer": "cus_T1", "subscription": "sub_T1"})).status_code == 200
    assert send(client, ev("customer.subscription.created", sub_obj())).json()["outcome"] == "subscription active"


# ---------------------------------------------------------
# Not purchasable yet; the browser can't grant anything
# ---------------------------------------------------------

def test_checkout_is_closed_to_everyone_but_admins(client, outbox):
    h, _ = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    assert client.post("/api/billing/checkout", headers=h).status_code == 404
    admin, _ = member(client, outbox, "Boss", "admin@hoopsmail.com")
    r = client.post("/api/billing/checkout", headers=admin)
    assert r.status_code == 200 and r.json()["url"].startswith("https://checkout.stripe.com/")
    sent = dict(client.stripe_calls[-1][2])
    assert sent["mode"] == "subscription" and sent["success_url"].endswith("premium=processing")
    assert not any("card" in k for k in sent)                    # no card data ever passes through Bluff


def test_returning_from_checkout_or_forging_a_webhook_grants_nothing(client, outbox):
    h, uid = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    # The success page is just a page: no endpoint takes "I paid" from the browser.
    assert client.post("/api/billing/status", headers=h).status_code == 405
    assert premium(client, h)["premium"] is False
    forged = ev("customer.subscription.created", sub_obj())
    body = json.dumps(forged).encode()
    for headers in ({}, {"Stripe-Signature": "t=1,v1=deadbeef"}, signed(forged, secret="whsec_wrong")[1],
                    signed(forged, t=int(time.time()) - 3600)[1]):                     # replayed an hour later
        assert client.post("/api/billing/webhook", content=body, headers=headers).status_code == 400
    assert premium(client, h)["premium"] is False


def test_a_live_key_is_refused_until_live_billing_is_approved(client, outbox, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_real")
    admin, _ = member(client, outbox, "Boss", "admin@hoopsmail.com")
    with pytest.raises(billing.BillingError):
        billing.secret_key()
    r = client.post("/api/billing/checkout", headers=admin)
    assert r.status_code in (500, 502)
    ev_live = {**ev("customer.subscription.created", sub_obj()), "livemode": True}
    assert send(client, ev_live).json()["outcome"] == "ignored: live mode isn't enabled"


# ---------------------------------------------------------
# The lifecycle
# ---------------------------------------------------------

def test_new_subscription_renewal_and_duplicate_events(client, outbox):
    h, uid = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    with db_module.SessionLocal() as db:
        db.add(billing.BillingCustomer(user_id=uid, stripe_customer_id="cus_T1"))
        db.commit()
    e = ev("customer.subscription.created", sub_obj())
    assert send(client, e).json()["outcome"] == "subscription active"
    assert send(client, e).json()["outcome"] == "duplicate"                        # Stripe retries: handled once
    st = premium(client, h)
    assert st["premium"] is True and st["source"] == "subscription" and st["subscription"]["renews"] is True
    renewed = sub_obj(period_end=NOW + 60 * 86400)
    send(client, ev("invoice.paid", {"subscription": "sub_T1", "customer": "cus_T1"}))
    send(client, ev("customer.subscription.updated", renewed))
    assert premium(client, h)["subscription"]["current_period_end"].startswith(billing.iso(billing._ts(NOW + 60 * 86400))[:10])
    # An older event arriving late never overwrites a newer one.
    stale = ev("customer.subscription.updated", sub_obj(status="incomplete"), created=NOW - 999)
    assert send(client, stale).json()["outcome"] == "ignored: older than what's recorded"
    assert premium(client, h)["premium"] is True


def test_failed_renewal_keeps_access_only_for_the_grace_period(client, outbox, monkeypatch):
    h, uid = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    subscribe(client, uid)
    send(client, ev("invoice.payment_failed", {"subscription": "sub_T1", "customer": "cus_T1"}))   # expired or declined card
    st = premium(client, h)
    assert st["premium"] is True and st["subscription"]["payment_failed"] is True
    with db_module.SessionLocal() as db:
        db.get(BillingSubscription, "sub_T1").payment_failed_at = utcnow() - timedelta(days=4)
        db.commit()
    assert premium(client, h)["premium"] is False                                   # past the 3-day grace
    # The card is updated in Stripe's portal and the retry succeeds: access is back.
    send(client, ev("invoice.paid", {"subscription": "sub_T1", "customer": "cus_T1"}))
    send(client, ev("customer.subscription.updated", sub_obj()))
    assert premium(client, h)["premium"] is True
    # Stripe gives up after its retries: unpaid, no access.
    send(client, ev("customer.subscription.updated", sub_obj(status="unpaid")))
    assert premium(client, h)["premium"] is False


def test_cancel_keeps_the_paid_period_then_ends(client, outbox):
    h, uid = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    subscribe(client, uid)
    send(client, ev("customer.subscription.updated", sub_obj(cancel=True)))
    st = premium(client, h)
    assert st["premium"] is True and st["subscription"]["renews"] is False
    send(client, ev("customer.subscription.deleted", sub_obj(status="canceled", cancel=True)))
    assert premium(client, h)["premium"] is False


def test_refunds_and_chargebacks(client, outbox):
    h, uid = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    subscribe(client, uid)
    send(client, ev("charge.refunded", {"customer": "cus_T1", "refunded": False, "amount_refunded": 100}))
    assert premium(client, h)["premium"] is True                                    # a partial refund changes nothing
    send(client, ev("charge.dispute.created", {"customer": "cus_T1", "status": "needs_response"}))
    assert premium(client, h)["premium"] is False                                   # chargeback: paused
    send(client, ev("charge.dispute.closed", {"customer": "cus_T1", "status": "won"}))
    assert premium(client, h)["premium"] is True
    send(client, ev("charge.refunded", {"customer": "cus_T1", "refunded": True}))
    assert premium(client, h)["premium"] is False                                   # a fully refunded period gives no access


def test_promo_premium_still_counts(client, outbox):
    h, uid = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    with db_module.SessionLocal() as db:
        db.add(PremiumGrant(user_id=uid, source="promo:TEST", ends_at=utcnow() + timedelta(days=30)))
        db.commit()
    st = premium(client, h)
    assert st["premium"] is True and st["source"] == "promo"
    assert premium(client, h)["subscription"] is None


def test_portal_for_card_changes_and_cancellation(client, outbox):
    h, uid = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    assert client.post("/api/billing/portal", headers=h).status_code == 404         # no billing account yet
    subscribe(client, uid)
    r = client.post("/api/billing/portal", headers=h)
    assert r.status_code == 200 and r.json()["url"].startswith("https://billing.stripe.com/")
