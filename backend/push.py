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
                vapid_claims={"sub": _env("VAPID_SUBJECT")}, ttl=24 * 3600, timeout=15)
        return PushResult(True)
    except WebPushException as error:
        code = getattr(getattr(error, "response", None), "status_code", None)
        return PushResult(False, gone=code in (404, 410), error=f"push service {code or 'error'}")
    except Exception as error:  # noqa: BLE001 - a bad subscription or network problem must not stop the batch
        return PushResult(False, error=type(error).__name__)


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
