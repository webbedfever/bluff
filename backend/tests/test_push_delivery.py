"""Push notifications for every category: preferences respected, sent only after the notification is saved,
dead devices cleaned up, rotated subscriptions followed, and a real encrypted Web Push round trip to a local
stand-in push service (no real push service is ever contacted)."""
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from sqlalchemy import select

import db as db_module
import notify as notify_module
import push
from models import Notification, PushSubscription
from tests.test_referrals_announcements import SUB, app, client, member, push_on  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def inline():
    push.SYNC = True
    yield
    push.SYNC = False
    push.set_sender(None)


@pytest.fixture
def sent(monkeypatch):
    push_on(monkeypatch)
    out = []

    def fake(sub, data):
        out.append((sub["endpoint"], json.loads(data)))
        if "gone" in sub["endpoint"]:
            return push.PushResult(False, gone=True)
        if "flaky" in sub["endpoint"]:
            return push.PushResult(False, error="push service 500")
        return push.PushResult(True)
    push.set_sender(fake)
    return out


def people(client, outbox):  # noqa: F811
    return member(client, outbox, "Carlos"), member(client, outbox, "Caleb")


def friend_request(client, frm, to="Carlos"):  # noqa: F811
    r = client.post("/api/friends/requests", json={"username": to}, headers=frm)
    assert r.status_code in (200, 201), r.text


def test_every_category_can_push_with_the_inbox_title_and_a_link(client, outbox, sent):  # noqa: F811
    a, b = people(client, outbox)
    assert client.post("/api/push/subscriptions", json=SUB, headers=a).status_code == 201
    friend_request(client, b)
    assert len(sent) == 1
    endpoint, msg = sent[0]
    item = [n for n in client.get("/api/inbox", headers=a).json()["items"] if n["category"] == "friend_requests"][0]
    assert endpoint == SUB["endpoint"] and msg["title"] == item["title"] and msg["category"] == "friend_requests"
    assert msg["url"] == "./" + item["link"] if item.get("link") else msg["url"] == "./#notifications"
    with db_module.SessionLocal() as db:
        assert db.scalar(select(PushSubscription.last_success_at)) is not None


def test_category_switch_off_stops_push_but_not_the_inbox(client, outbox, sent):  # noqa: F811
    a, b = people(client, outbox)
    client.post("/api/push/subscriptions", json=SUB, headers=a)
    client.put("/api/settings/notifications", json={"prefs": {"friend_requests": {"push": False}}}, headers=a)
    friend_request(client, b)
    assert sent == []
    assert any(n["category"] == "friend_requests" for n in client.get("/api/inbox", headers=a).json()["items"])


def test_no_device_or_push_not_set_up_means_no_push(client, outbox, sent, monkeypatch):  # noqa: F811
    a, b = people(client, outbox)
    friend_request(client, b)                          # Carlos never turned push on
    assert sent == []
    client.post("/api/push/subscriptions", json=SUB, headers=b)
    push.set_sender(None)
    monkeypatch.delenv("VAPID_PRIVATE_KEY")            # server not configured: nothing is attempted
    with db_module.SessionLocal() as db:
        assert push.has_device(db, "anyone") is False


def test_push_only_category_reaches_the_device_without_an_inbox_copy(client, outbox, sent):  # noqa: F811
    a, _b = people(client, outbox)
    client.post("/api/push/subscriptions", json=SUB, headers=a)
    client.put("/api/settings/notifications", json={"prefs": {"slip_outcomes": {"inbox": False, "push": True}}}, headers=a)
    uid = client.get("/api/auth/me", headers=a).json()
    uid = (uid.get("user") or uid)["id"]
    with db_module.SessionLocal() as db:
        assert notify_module.notify(db, uid, "slip_outcomes", "Your slip won", "+120 credits", link="#slips") is None
        db.commit()
    assert [m["title"] for _, m in sent] == ["Your slip won"] and sent[0][1]["url"] == "./#slips"
    assert not [n for n in client.get("/api/inbox", headers=a).json()["items"] if n["title"] == "Your slip won"]


def test_nothing_is_pushed_for_a_notification_that_was_rolled_back(client, outbox, sent):  # noqa: F811
    a, _b = people(client, outbox)
    client.post("/api/push/subscriptions", json=SUB, headers=a)
    uid = client.get("/api/auth/me", headers=a).json()
    uid = (uid.get("user") or uid)["id"]
    with db_module.SessionLocal() as db:
        notify_module.notify(db, uid, "account", "Never saved", "x")
        db.rollback()
        db.commit()
    assert sent == []


def test_announcements_keep_their_own_delivery(client, outbox, sent):  # noqa: F811
    a, _b = people(client, outbox)
    client.post("/api/push/subscriptions", json=SUB, headers=a)      # also turns announcement push on
    uid = client.get("/api/auth/me", headers=a).json()
    uid = (uid.get("user") or uid)["id"]
    with db_module.SessionLocal() as db:
        notify_module.notify(db, uid, "announcements", "Hi", "x")
        db.commit()
    assert sent == []                                                  # announcements.py sends these (no doubles)


def test_dead_devices_are_removed_and_failing_ones_kept(client, outbox, sent):  # noqa: F811
    a, b = people(client, outbox)
    for ep in ("https://web.push.apple.com/gone-device", "https://fcm.googleapis.com/fcm/send/flaky-device", SUB["endpoint"]):
        client.post("/api/push/subscriptions", json={**SUB, "endpoint": ep}, headers=a)
    friend_request(client, b)
    assert len(sent) == 3
    with db_module.SessionLocal() as db:
        left = sorted(db.scalars(select(PushSubscription.endpoint)).all())
    assert left == ["https://fcm.googleapis.com/fcm/send/device-one", "https://fcm.googleapis.com/fcm/send/flaky-device"]


def test_a_rotated_subscription_follows_the_device(client, outbox, sent):  # noqa: F811
    a, b = people(client, outbox)
    client.post("/api/push/subscriptions", json=SUB, headers=a)
    new = {"old_endpoint": SUB["endpoint"], "endpoint": "https://fcm.googleapis.com/fcm/send/device-one-v2", "keys": {"p256dh": "C" * 87, "auth": "D" * 22}}
    assert client.post("/api/push/resubscribe", json=new).status_code == 200            # no sign-in: the service worker can't
    assert client.post("/api/push/resubscribe", json={**new, "old_endpoint": "https://fcm.googleapis.com/fcm/send/unknown"}).status_code == 404
    assert client.post("/api/push/resubscribe", json={**new, "endpoint": "http://insecure.example/x"}).status_code == 422
    friend_request(client, b)
    assert [e for e, _ in sent] == ["https://fcm.googleapis.com/fcm/send/device-one-v2"]
    devices = client.get("/api/push/subscriptions", headers=a).json()["devices"]
    assert len(devices) == 1


def test_unsubscribing_stops_delivery(client, outbox, sent):  # noqa: F811
    a, b = people(client, outbox)
    client.post("/api/push/subscriptions", json=SUB, headers=a)
    client.post("/api/push/unsubscribe", json={"endpoint": SUB["endpoint"]}, headers=a)
    friend_request(client, b)
    assert sent == []


# ---------- A real encrypted push, end to end, to a local stand-in push service ----------

class _PushService(BaseHTTPRequestHandler):
    got = []

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _PushService.got.append((dict(self.headers), body))
        self.send_response(201)
        self.end_headers()

    def log_message(self, *a):
        pass


def test_real_web_push_encryption_and_vapid(monkeypatch):
    """pywebpush encrypts with the device's keys and signs with Bluff's VAPID key; the stand-in push service
    receives it and the 'device' decrypts it. Proves the payload and headers a real phone would get."""
    http_ece = pytest.importorskip("http_ece")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    push_on(monkeypatch)
    device_key = ec.generate_private_key(ec.SECP256R1())
    auth_secret = b"0123456789abcdef"
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
    p256dh = b64(device_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
    server = HTTPServer(("127.0.0.1", 0), _PushService)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/push/device"
        msg = push.message("Lakers vs Suns starts now", "Tip-off at Crypto.com Arena", "#games/401", "game_start", "game:401:start:u1")
        result = push.send({"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": b64(auth_secret)}}, msg)
        assert result.ok, result.error
        headers, body = _PushService.got[-1]
        h = {k.lower(): v for k, v in headers.items()}
        assert h["content-encoding"] == "aes128gcm" and h["ttl"] == str(24 * 3600) and h["urgency"] == "normal"
        assert h["authorization"].startswith("vapid t=") and f"k={push.public_key()}" in h["authorization"]
        token = h["authorization"].split("t=")[1].split(",")[0]
        claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
        assert claims["aud"] == f"http://127.0.0.1:{server.server_port}" and claims["sub"] == "mailto:admin@hoopsmail.com"
        plain = http_ece.decrypt(body, private_key=device_key, auth_secret=auth_secret, version="aes128gcm")
        got = json.loads(plain)
        assert got == {**msg} and got["url"] == "./#games/401" and got["tag"].startswith("bluff-")
    finally:
        server.shutdown()
