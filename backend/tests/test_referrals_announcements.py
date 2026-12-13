"""Referrals, admin announcements, push subscriptions and text opt-in.
No real email, text or push is ever sent: every provider is replaced by a recorder."""
import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import announcements
import db as db_module
import push
import referrals
import sms_provider
from accounts import router as accounts_router
from models import (AnnouncementDelivery, CreditTransaction, Notification, PushSubscription, Referral, ReferralCode,
                    SmsConsent, User)
from rate_limit import limiter
from social import router as social_router
from tests.conftest import auth, register, token_from_email


@pytest.fixture()
def app(db_url, outbox, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    monkeypatch.setenv("FRONTEND_URL", "https://bluffsports.app")
    monkeypatch.setenv("EMAIL_PROVIDER", "console")
    for name in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
                 "TWILIO_MESSAGING_SERVICE_SID", "TWILIO_FROM_NUMBER"):
        monkeypatch.delenv(name, raising=False)
    db_module.init_db(db_url)
    limiter.reset()
    a = FastAPI()
    for r in (accounts_router, social_router, referrals.router, announcements.router):
        a.include_router(r)
    yield a
    push.set_sender(None)
    sms_provider.set_sender(None)
    db_module.get_engine().dispose()


@pytest.fixture()
def client(app):
    return TestClient(app)


def signup(client, name, code=None, email=None):
    body = {"email": email or f"{name.lower()}@hoopsmail.com", "username": name, "password": "Hoops-2026!"}
    if code is not None:
        body["referral_code"] = code
    return client.post("/api/auth/register", json=body)


def verify_email(client, outbox, email):
    message = [m for m in outbox if m.to == email and "Verify" in m.subject][-1]
    r = client.post("/api/auth/verify", json={"token": token_from_email(message)})
    assert r.status_code == 200, r.text


def member(client, outbox, name, code=None, email=None):
    r = signup(client, name, code, email)
    assert r.status_code == 201, r.text
    verify_email(client, outbox, email or f"{name.lower()}@hoopsmail.com")
    return auth(r.json()["token"])


def me(client, h):
    return client.get("/api/referrals/me", headers=h).json()


def balance(client, h):
    return client.get("/api/auth/me", headers=h).json()["balance"]


# =========================================================
# Referrals
# =========================================================

def test_every_account_gets_one_unique_permanent_code(client, outbox):
    a, b = member(client, outbox, "Carlos"), member(client, outbox, "Caleb")
    ca, cb = me(client, a)["code"], me(client, b)["code"]
    assert ca != cb and len(ca) == 8 and me(client, a)["code"] == ca          # stable
    assert me(client, a)["link"] == f"https://bluffsports.app/?ref={ca}#register"
    with db_module.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ReferralCode)) == 2


def test_signup_with_code_pays_both_after_verification(client, outbox):
    a = member(client, outbox, "Carlos")
    code = me(client, a)["code"]
    before = balance(client, a)
    r = signup(client, "Duffy", code.lower())                       # case and spacing don't matter
    assert r.status_code == 201, r.text
    d = auth(r.json()["token"])
    assert balance(client, a) == before                              # nothing until the new account is verified
    assert me(client, a)["history"][0]["status"] == "pending"
    verify_email(client, outbox, "duffy@hoopsmail.com")
    assert balance(client, a) == before + 500 and balance(client, d) == 300 + 500
    m = me(client, a)
    assert m["successful"] == 1 and m["credits_earned"] == 500 and m["history"][0] == {**m["history"][0], "username": "Duffy", "status": "rewarded"}
    assert "email" not in json.dumps(m["history"])                    # no private details about referred people
    assert me(client, d)["invited_by"] == {"username": "Carlos"} and me(client, d)["code"] != code   # they get their own code
    # Verifying again (an email scanner re-opening the link) pays nothing more.
    verify_email(client, outbox, "duffy@hoopsmail.com")
    with db_module.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(CreditTransaction).where(CreditTransaction.kind.like("referral%"))) == 2


def test_signup_without_code_and_with_bad_codes(client, outbox):
    a = member(client, outbox, "Carlos")
    assert signup(client, "Plain").status_code == 201
    bad = signup(client, "Typo", "ZZZZZZZZ")
    assert bad.status_code == 422 and "doesn't exist" in bad.json()["detail"]["message"]
    with db_module.SessionLocal() as db:
        assert db.scalar(select(User).where(User.username_key == "typo")) is None   # nothing created: fix the code and retry
    assert signup(client, "Typo", "").status_code == 201
    assert me(client, a)["history"] == []


def test_existing_accounts_cant_claim_and_attribution_is_one_time(client, outbox):
    a = member(client, outbox, "Carlos")
    b = member(client, outbox, "Caleb", me(client, a)["code"])
    c = member(client, outbox, "Duffy")
    # There is no claim route for existing accounts: the only way in is the sign-up form.
    assert client.post("/api/referrals/claim", json={"code": me(client, c)["code"]}, headers=b).status_code in (404, 405)
    with db_module.SessionLocal() as db:
        caleb = db.scalar(select(User).where(User.username_key == "caleb"))
        with pytest.raises(referrals.ReferralError):
            referrals.attach_at_signup(db, caleb, me(client, c)["code"])          # a second attribution is refused
        db.rollback()
        assert db.scalar(select(Referral.referrer_id).where(Referral.referred_id == caleb.id)) == \
            db.scalar(select(User.id).where(User.username_key == "carlos"))


def test_self_and_reciprocal_referrals_are_refused(client, outbox):
    a = member(client, outbox, "Carlos")
    b = member(client, outbox, "Caleb", me(client, a)["code"])
    with db_module.SessionLocal() as db:
        carlos = db.scalar(select(User).where(User.username_key == "carlos"))
        with pytest.raises(referrals.ReferralError, match="own"):
            referrals.attach_at_signup(db, carlos, me(client, a)["code"])
        db.rollback()
        with pytest.raises(referrals.ReferralError):
            referrals.attach_at_signup(db, carlos, me(client, b)["code"])          # Caleb can't refer the one who referred him
        db.rollback()


def test_five_successful_referrals_and_a_referred_user_can_refer_others(client, outbox):
    a = member(client, outbox, "Carlos")
    code = me(client, a)["code"]
    for i in range(5):
        member(client, outbox, f"Friend{i}", code)
    assert me(client, a)["successful"] == 5
    sixth = signup(client, "Friend5", code)
    assert sixth.status_code == 409 and "limit" in sixth.json()["detail"]["message"]
    # Friend0 was referred, and can still refer people of their own.
    f0 = client.post("/api/auth/login", json={"email": "friend0@hoopsmail.com", "password": "Hoops-2026!"}).json()["token"]
    member(client, outbox, "Grandkid", me(client, auth(f0))["code"])
    assert me(client, auth(f0))["successful"] == 1


def test_same_inbox_cant_earn_twice_with_a_new_account(client, outbox):
    a = member(client, outbox, "Carlos")
    code = me(client, a)["code"]
    member(client, outbox, "First", code, email="sam.smith@gmail.com")
    with db_module.SessionLocal() as db:            # the account goes away (e.g. deleted), then the same inbox signs up again
        db.delete(db.scalar(select(User).where(User.username_key == "first")))
        db.commit()
    member(client, outbox, "Second", code, email="samsmith+again@gmail.com")
    hist = {h["username"]: h for h in me(client, a)["history"]}
    assert hist["Second"]["status"] == "not_rewarded" and "already earned" in hist["Second"]["reason"]
    assert me(client, a)["successful"] == 1


def test_concurrent_signups_cant_pass_the_limit(client, outbox):
    a = member(client, outbox, "Carlos")
    code = me(client, a)["code"]
    for i in range(4):
        member(client, outbox, f"Early{i}", code)
    results = []
    def go(i):
        results.append(signup(TestClient(client.app), f"Race{i}", code).status_code)
    threads = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    with db_module.SessionLocal() as db:
        referrer = db.scalar(select(User.id).where(User.username_key == "carlos"))
        total = db.scalar(select(func.count()).select_from(Referral).where(Referral.referrer_id == referrer))
    assert total == 5, results                                       # one more at most, however many raced


def test_five_text_invites_then_refused(client, outbox):
    a = member(client, outbox, "Carlos")
    for i in range(5):
        r = client.post("/api/referrals/invites", headers=a)
        assert r.status_code == 200 and r.json()["invites_used"] == i + 1
        assert r.json()["sms_url"].startswith("sms:?&body=") and "head-to-head" in r.json()["text"]
    r = client.post("/api/referrals/invites", headers=a)
    assert r.status_code == 409 and "all 5" in r.json()["detail"]
    m = me(client, a)
    assert m["invites_used"] == 5 and m["successful"] == 0             # attempts are not referrals


# =========================================================
# Announcements
# =========================================================

def admin_and_people(client, outbox):
    boss = member(client, outbox, "Admin", email="admin@hoopsmail.com")
    a, b = member(client, outbox, "Carlos"), member(client, outbox, "Caleb")
    return boss, a, b


def send(client, h, key, **over):
    body = {"title": "Playoff Groups are live", "body": "Start a Group with friends.\n\nDrafts open Friday.",
            "link": "#groups", "audience": "all", "channels": ["inbox"], "send_key": key}
    body.update(over)
    return client.post("/api/admin/announcements", json=body, headers=h)


def inbox(client, h):
    return client.get("/api/inbox", headers=h).json()["items"]


def test_only_admins_can_use_announcements(client, outbox):
    _boss, a, _b = admin_and_people(client, outbox)
    assert send(client, a, "k-user-0001").status_code == 403
    assert client.get("/api/admin/announcements", headers=a).status_code == 403
    assert client.post("/api/admin/announcements/preview", json={"title": "x", "body": "y", "channels": ["inbox"], "send_key": "k-0000001"}, headers=a).status_code == 403
    assert client.post("/api/admin/announcements/1/archive", headers=a).status_code == 403
    assert client.post("/api/admin/announcements", json={"title": "x", "body": "y", "channels": ["inbox"], "send_key": "k-0000002"}, headers=a).status_code == 403
    assert client.post("/api/admin/announcements/1/retry", headers=a).status_code == 403
    assert client.get("/api/admin/announcements").status_code == 401


def test_inbox_announcement_reaches_users_not_admins_and_can_be_read(client, outbox):
    boss, a, b = admin_and_people(client, outbox)
    r = send(client, boss, "k-inbox-0001")
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    item = [n for n in inbox(client, a) if n["link"] == f"#announcements/{aid}"]
    assert len(item) == 1 and item[0]["title"] == "Playoff Groups are live" and not item[0]["read"]
    assert not [n for n in inbox(client, boss) if n.get("link") == f"#announcements/{aid}"]   # admins left out
    reader = client.get(f"/api/announcements/{aid}", headers=a).json()
    assert reader["body"].startswith("Start a Group") and reader["published_at"]
    assert [n for n in inbox(client, a) if n["link"] == f"#announcements/{aid}"][0]["read"]    # opening it marks it read
    hist = client.get("/api/admin/announcements", headers=boss).json()["announcements"][0]
    assert hist["results"]["inbox"] == {"sent": 2} and hist["channels"] == ["inbox"] and hist["published_at"]


def test_duplicate_sends_and_retries_dont_repeat(client, outbox):
    boss, a, _b = admin_and_people(client, outbox)
    first = send(client, boss, "k-dupe-0001").json()
    assert send(client, boss, "k-dupe-0001").json()["id"] == first["id"]        # the same Send twice: one announcement
    again = send(client, boss, "k-dupe-0002")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "duplicate"
    announcements.deliver(first["id"], retry=True)                                 # a retry: nobody gets it twice
    assert len([n for n in inbox(client, a) if n["link"] == f"#announcements/{first['id']}"]) == 1
    with db_module.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Notification).where(Notification.kind == "announcement")) == 2


def test_channels_respect_preferences_and_opt_outs(client, outbox):
    boss, a, b = admin_and_people(client, outbox)
    client.put("/api/settings/notifications", json={"prefs": {"announcements": {"email": True}}}, headers=a)   # Carlos opts in
    client.put("/api/settings/notifications", json={"prefs": {"announcements": {"inbox": False}}}, headers=b)  # Caleb: no Inbox copy
    outbox.clear()
    aid = send(client, boss, "k-pref-0001", channels=["inbox", "email"]).json()["id"]
    mails = [m for m in outbox if "Playoff Groups" in m.subject]
    assert [m.to for m in mails] == ["carlos@hoopsmail.com"]                        # email is opt-in: Caleb gets none
    assert "unsubscribe?u=" in mails[0].text
    assert not [n for n in inbox(client, b) if n["link"] == f"#announcements/{aid}"]
    res = client.get("/api/admin/announcements", headers=boss).json()["announcements"][0]["results"]
    assert res["email"] == {"sent": 1, "skipped": 1} and res["inbox"] == {"sent": 1, "skipped": 1}
    # The unsubscribe link works without signing in, and the next email doesn't go.
    link = mails[0].text.split("unsubscribe?u=")[1].split()[0]
    u, k = link.split("&k=")
    assert client.post("/api/email/unsubscribe", json={"u": u, "k": k}).json() == {"ok": True}
    assert client.post("/api/email/unsubscribe", json={"u": u, "k": "wrong-key-123"}).status_code == 404
    outbox.clear()
    send(client, boss, "k-pref-0002", title="Second", channels=["email"])
    assert not [m for m in outbox if "Second" in m.subject]


def test_unconfigured_channels_are_refused_not_faked(client, outbox):
    boss, _a, _b = admin_and_people(client, outbox)
    for ch in ("sms", "push"):
        r = send(client, boss, f"k-off-{ch}-01", channels=["inbox", ch])
        assert r.status_code == 422 and r.json()["detail"]["code"] == "channel_unavailable", r.text
    status = client.get("/api/admin/announcements", headers=boss).json()["channels"]
    assert status["sms"]["available"] is False and "TWILIO" in status["sms"]["note"]
    assert status["push"]["available"] is False and "VAPID" in status["push"]["note"]
    assert client.get("/api/admin/announcements", headers=boss).json()["announcements"] == []   # nothing stored


def test_provider_failure_is_shown_and_retry_only_resends_failures(client, outbox, monkeypatch):
    boss, a, b = admin_and_people(client, outbox)
    for h in (a, b):
        client.put("/api/settings/notifications", json={"prefs": {"announcements": {"email": True}}}, headers=h)
    calls = []
    def flaky(message):
        calls.append(message.to)
        return message.to != "caleb@hoopsmail.com" or len([c for c in calls if c == message.to]) > 1
    monkeypatch.setattr(announcements.email_service, "send_email", flaky)
    aid = send(client, boss, "k-fail-0001", channels=["inbox", "email"]).json()["id"]
    res = client.get("/api/admin/announcements", headers=boss).json()["announcements"][0]["results"]
    assert res["email"] == {"sent": 1, "failed": 1} and res["inbox"] == {"sent": 2}
    client.post(f"/api/admin/announcements/{aid}/retry", headers=boss)
    res = client.get("/api/admin/announcements", headers=boss).json()["announcements"][0]["results"]
    assert res["email"] == {"sent": 2} and calls.count("carlos@hoopsmail.com") == 1        # the success wasn't resent
    assert len([n for n in inbox(client, a) if n["link"] == f"#announcements/{aid}"]) == 1


def test_individual_users_and_archive(client, outbox):
    boss, a, b = admin_and_people(client, outbox)
    r = send(client, boss, "k-users-0001", audience="users", usernames=["@Caleb", "nobody"])
    assert r.status_code == 422 and "@nobody" in r.json()["detail"]
    aid = send(client, boss, "k-users-0002", audience="users", usernames=["Caleb"]).json()["id"]
    assert not [n for n in inbox(client, a) if n["link"] == f"#announcements/{aid}"]
    assert [n for n in inbox(client, b) if n["link"] == f"#announcements/{aid}"]
    assert client.get(f"/api/announcements/{aid}", headers=a).status_code == 404            # not theirs to read
    client.post(f"/api/admin/announcements/{aid}/archive", headers=boss)
    assert not [n for n in inbox(client, b) if n["link"] == f"#announcements/{aid}"]
    assert client.get(f"/api/announcements/{aid}", headers=b).status_code == 404


# =========================================================
# Push
# =========================================================

SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/device-one", "keys": {"p256dh": "B" * 87, "auth": "A" * 22}}


def push_on(monkeypatch):
    pub, priv = push.generate_keys()
    monkeypatch.setenv("VAPID_PUBLIC_KEY", pub)
    monkeypatch.setenv("VAPID_PRIVATE_KEY", priv)
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:admin@hoopsmail.com")


def test_push_missing_configuration(client, outbox):
    a = member(client, outbox, "Carlos")
    assert client.get("/api/push/config").json() == {"available": False, "public_key": None, "note": push.status()["note"]}
    assert client.post("/api/push/subscriptions", json=SUB, headers=a).status_code == 503


def test_push_subscriptions_devices_delivery_and_expiry(client, outbox, monkeypatch):
    push_on(monkeypatch)
    boss, a, b = admin_and_people(client, outbox)
    assert client.get("/api/push/config").json()["public_key"]
    assert client.post("/api/push/subscriptions", json=SUB, headers=a).status_code == 201
    second = {**SUB, "endpoint": "https://web.push.apple.com/device-two"}
    client.post("/api/push/subscriptions", json={**second, "device": "iPhone · Home Screen app"}, headers=a)
    assert len(client.get("/api/push/subscriptions", headers=a).json()["devices"]) == 2           # multiple devices
    assert client.get("/api/push/subscriptions", headers=b).json()["devices"] == []               # not someone else's
    sent = []
    def fake(sub, data):
        sent.append((sub["endpoint"], json.loads(data)))
        return push.PushResult(False, gone=True) if "apple" in sub["endpoint"] else push.PushResult(True)
    push.set_sender(fake)
    aid = send(client, boss, "k-push-0001", channels=["push"]).json()["id"]
    assert [e for e, _ in sent] == [SUB["endpoint"], second["endpoint"]]
    msg = sent[0][1]
    assert msg["title"] == "Playoff Groups are live" and msg["url"] == f"./#announcements/{aid}" and msg["tag"] == f"announcement-{aid}"
    with db_module.SessionLocal() as db:                                                         # the expired device is removed
        assert db.scalars(select(PushSubscription.endpoint)).all() == [SUB["endpoint"]]
    res = client.get("/api/admin/announcements", headers=boss).json()["announcements"][0]["results"]["push"]
    assert res == {"sent": 1, "skipped": 1}                                                     # Caleb has no device
    sent.clear()
    announcements.deliver(aid, retry=True)
    assert sent == []                                                                            # no duplicate push


def test_turning_push_off_keeps_the_inbox(client, outbox, monkeypatch):
    push_on(monkeypatch)
    boss, a, _b = admin_and_people(client, outbox)
    client.post("/api/push/subscriptions", json=SUB, headers=a)
    client.post("/api/push/unsubscribe", json={"endpoint": SUB["endpoint"]}, headers=a)
    client.put("/api/settings/notifications", json={"prefs": {"announcements": {"push": False}}}, headers=a)
    push.set_sender(lambda sub, data: pytest.fail("pushed to a device that turned push off"))
    aid = send(client, boss, "k-push-0002", channels=["inbox", "push"]).json()["id"]
    assert [n for n in inbox(client, a) if n["link"] == f"#announcements/{aid}"]


def test_same_browser_moves_to_the_account_that_turned_push_on(client, outbox, monkeypatch):
    push_on(monkeypatch)
    _boss, a, b = admin_and_people(client, outbox)
    client.post("/api/push/subscriptions", json=SUB, headers=a)
    client.post("/api/push/subscriptions", json=SUB, headers=b)
    assert client.get("/api/push/subscriptions", headers=a).json()["devices"] == []
    assert len(client.get("/api/push/subscriptions", headers=b).json()["devices"]) == 1


# =========================================================
# Text messages
# =========================================================

def test_sms_needs_a_confirmed_opt_in_and_stop_works(client, outbox, monkeypatch):
    boss, a, b = admin_and_people(client, outbox)
    assert client.post("/api/sms/start", json={"phone": "9015550123", "agree": True}, headers=a).status_code == 503   # not set up
    texts = []
    sms_provider.set_sender(lambda to, body: (texts.append((to, body)), sms_provider.SmsResult(True, "SM1"))[1])
    assert client.post("/api/sms/start", json={"phone": "9015550123", "agree": False}, headers=a).status_code == 422
    assert client.post("/api/sms/start", json={"phone": "12345", "agree": True}, headers=a).status_code == 422
    r = client.post("/api/sms/start", json={"phone": "(901) 555-0123", "agree": True}, headers=a)
    assert r.status_code == 200 and r.json()["status"] == "pending" and r.json()["phone"].endswith("0123")
    code = texts[-1][1].split("code is ")[1][:6]
    assert texts[-1][0] == "+19015550123"
    assert client.post("/api/sms/confirm", json={"code": "000000" if code != "000000" else "111111"}, headers=a).status_code == 400
    assert client.post("/api/sms/confirm", json={"code": code}, headers=a).json()["status"] == "active"
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC_test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+19015550000")
    texts.clear()
    send(client, boss, "k-sms-0001", channels=["sms"])
    assert [t[0] for t in texts] == ["+19015550123"] and "Reply STOP" in texts[0][1]           # Caleb never opted in
    # STOP from the phone (Twilio's signed webhook) opts out; unsigned requests are refused.
    params = {"From": "+19015550123", "Body": "Stop"}
    url = "http://testserver/api/sms/inbound"
    sig = __import__("base64").b64encode(__import__("hmac").new(b"test-token", (url + "BodyStopFrom+19015550123").encode(), "sha1").digest()).decode()
    assert client.post("/api/sms/inbound", data=params).status_code == 403
    assert client.post("/api/sms/inbound", data=params, headers={"X-Twilio-Signature": sig}).status_code == 200
    with db_module.SessionLocal() as db:
        assert db.scalar(select(SmsConsent.status)) == "opted_out"
    texts.clear()
    send(client, boss, "k-sms-0002", title="Another", channels=["sms"])
    assert texts == []


def test_sms_stop_in_settings_and_provider_opt_out(client, outbox, monkeypatch):
    boss, a, _b = admin_and_people(client, outbox)
    texts = []
    sms_provider.set_sender(lambda to, body: (texts.append(body), sms_provider.SmsResult(True))[1])
    client.post("/api/sms/start", json={"phone": "9015550123", "agree": True}, headers=a)
    client.post("/api/sms/confirm", json={"code": texts[-1].split("code is ")[1][:6]}, headers=a)
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC_test"); monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t"); monkeypatch.setenv("TWILIO_FROM_NUMBER", "+19015550000")
    sms_provider.set_sender(lambda to, body: sms_provider.SmsResult(False, error="Twilio 400 (21610)", opted_out=True))
    send(client, boss, "k-sms-0003", channels=["sms"])
    res = client.get("/api/admin/announcements", headers=boss).json()["announcements"][0]["results"]["sms"]
    assert res == {"skipped": 2}                                       # Carlos: carrier-level STOP; Caleb: never opted in
    with db_module.SessionLocal() as db:
        details = set(db.scalars(select(AnnouncementDelivery.detail).where(AnnouncementDelivery.channel == "sms")).all())
    assert details == {"Opted out by text (STOP)", "No text message opt-in"}
    assert client.get("/api/sms", headers=a).json()["status"] == "opted_out"
