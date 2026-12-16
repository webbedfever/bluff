"""
Web Push for Bluff (installed app on iPhone/Android, and desktop browsers that support it).
Off until VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY and VAPID_SUBJECT are set. Web Push itself
is free (the browser makers run the push services).

Make a key pair once (keep the private key secret, set both in Render):
    python push.py
"""

import base64
import json
import os

PAYLOAD_LIMIT = 3000


class PushResult:
    def __init__(self, ok, gone=False, error=None):
        self.ok, self.gone, self.error = ok, gone, error


def _env(name):
    return os.getenv(name, "").strip()


def public_key():
    return _env("VAPID_PUBLIC_KEY")


def configured():
    return bool(_env("VAPID_PUBLIC_KEY") and _env("VAPID_PRIVATE_KEY") and _env("VAPID_SUBJECT"))


def status():
    return {"available": configured(), "public_key": public_key() if configured() else None,
            "note": None if configured() else "Push isn't set up on the server (VAPID_* settings are empty)."}


_sender = None          # tests replace this; never a real push in tests


def set_sender(fn):
    global _sender
    _sender = fn


def send(subscription, message):
    """subscription: {"endpoint", "keys": {"p256dh", "auth"}}. message: dict (title, body, url, tag).
    gone=True means the push service says this subscription no longer exists: delete it."""
    data = json.dumps(message)[:PAYLOAD_LIMIT]
    if _sender is not None:
        return _sender(subscription, data)
    if not configured():
        return PushResult(False, error="not configured")
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        return PushResult(False, error="pywebpush is not installed")
    try:
        webpush(subscription_info=subscription, data=data, vapid_private_key=_env("VAPID_PRIVATE_KEY"),
                vapid_claims={"sub": _env("VAPID_SUBJECT")}, ttl=24 * 3600, timeout=15,
                headers={"Urgency": "high" if message.get("category") == "account" else "normal"})
        return PushResult(True)
    except WebPushException as error:
        code = getattr(getattr(error, "response", None), "status_code", None)
        return PushResult(False, gone=code in (404, 410), error=f"push service {code or 'error'}")
    except Exception as error:  # noqa: BLE001 - a bad subscription or network problem must not stop the batch
        return PushResult(False, error=type(error).__name__)


# ---------- Sending notifications to a person's devices (notify.py) ----------
#
# notify() queues a push on the database session; it's sent only after that session commits (a rolled-back
# notification never pushes), on a small worker pool so a slow push service never holds up a request or a
# background job. A device the push service says is gone (404/410: app deleted, permission revoked,
# subscription expired) is deleted, so it's never tried again.

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import event, func, select

SYNC = False                      # tests: send inline instead of on the pool
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="bluff-push")
stats = {"sent": 0, "failed": 0, "gone": 0}


def ready():
    return configured() or _sender is not None


def has_device(db, user_id):
    if not ready():
        return False
    from models import PushSubscription
    return bool(db.scalar(select(func.count()).select_from(PushSubscription).where(PushSubscription.user_id == user_id)))


def message(title, body, link, category, dedupe_key=None):
    """The payload the service worker shows: title and text as in the Inbox; tapping opens the link."""
    text = " ".join(str(body or "").split())
    url = f"./{link}" if link and str(link).startswith("#") else "./#notifications"
    tag = "bluff-" + hashlib.sha1(dedupe_key.encode()).hexdigest()[:16] if dedupe_key else None
    return {"title": str(title)[:120], "body": text[:180] + ("…" if len(text) > 180 else ""), "url": url,
            "tag": tag, "category": category}


def queue(db, user_id, payload):
    pending = db.info.setdefault("bluff_push", [])
    pending.append((user_id, payload))
    if not db.info.get("bluff_push_hooked"):
        db.info["bluff_push_hooked"] = True
        event.listen(db, "after_commit", _after_commit)
        event.listen(db, "after_rollback", lambda s: s.info.pop("bluff_push", None))


def _after_commit(session):
    items = session.info.pop("bluff_push", [])
    for user_id, payload in items:
        if SYNC:
            deliver(user_id, payload)
        else:
            _pool.submit(deliver, user_id, payload)


def deliver(user_id, payload, session_factory=None):
    """Send one notification to every device of one person. Returns (sent, devices)."""
    from models import PushSubscription, utcnow
    if session_factory is None:
        import db as db_module
        session_factory = db_module.SessionLocal
    sent = 0
    try:
        with session_factory() as db:
            subs = db.scalars(select(PushSubscription).where(PushSubscription.user_id == user_id)).all()
            for sub in subs:
                result = send({"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}, payload)
                if result.ok:
                    sent += 1
                    stats["sent"] += 1
                    sub.last_success_at = utcnow()
                elif result.gone:
                    stats["gone"] += 1
                    db.delete(sub)
                else:
                    stats["failed"] += 1
                    print(f"Bluff: push to a device of {user_id} failed: {result.error}")
            db.commit()
            return sent, len(subs)
    except Exception as error:  # noqa: BLE001  a push never breaks anything else
        print(f"Bluff: push delivery error: {error}")
        return sent, 0


def generate_keys():
    """A new VAPID key pair: (public key for the browser, private key for the server), both base64url."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    raw_public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    der_private = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
    return b64(raw_public), b64(der_private)


if __name__ == "__main__":
    pub, priv = generate_keys()
    print("VAPID_PUBLIC_KEY=" + pub)
    print("VAPID_PRIVATE_KEY=" + priv)
    print("VAPID_SUBJECT=mailto:you@example.com   # an address you read; push services may contact it")
