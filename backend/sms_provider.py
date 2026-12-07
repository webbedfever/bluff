"""
Text messages from the server (announcements and the opt-in code), through Twilio.
Off until TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_MESSAGING_SERVICE_SID
(or TWILIO_FROM_NUMBER) are set. Twilio is paid per message: nothing here sends
anything until those are configured on purpose.

Referral invites do NOT use this: they open the person's own Messages app.

STOP/HELP: a Twilio Messaging Service handles STOP itself (and refuses later sends
to that number with error 21610). Its incoming-message webhook should point at
/api/sms/inbound so Bluff records the opt-out too.
"""

import base64
import hashlib
import hmac
import os

import requests

API = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
OPTED_OUT_ERRORS = {21610}          # "Attempt to send to unsubscribed recipient"


class SmsResult:
    def __init__(self, ok, provider_id=None, error=None, opted_out=False):
        self.ok, self.provider_id, self.error, self.opted_out = ok, provider_id, error, opted_out


def _env(name):
    return os.getenv(name, "").strip()


def configured():
    return bool(_env("TWILIO_ACCOUNT_SID") and _env("TWILIO_AUTH_TOKEN")
                and (_env("TWILIO_MESSAGING_SERVICE_SID") or _env("TWILIO_FROM_NUMBER")))


def status():
    return {"available": configured(), "provider": "twilio" if configured() else None,
            "note": None if configured() else "Text messages aren't set up on the server (TWILIO_* settings are empty)."}


_sender = None          # tests replace this with a fake; never a real send in tests


def set_sender(fn):
    global _sender
    _sender = fn


def send(to, body):
    """Send one text. Returns SmsResult; ok means Twilio accepted it (not that the phone received it)."""
    if _sender is not None:
        return _sender(to, body)
    if not configured():
        return SmsResult(False, error="not configured")
    sid = _env("TWILIO_ACCOUNT_SID")
    data = {"To": to, "Body": body}
    if _env("TWILIO_MESSAGING_SERVICE_SID"):
        data["MessagingServiceSid"] = _env("TWILIO_MESSAGING_SERVICE_SID")
    else:
        data["From"] = _env("TWILIO_FROM_NUMBER")
    try:
        response = requests.post(API.format(sid=sid), data=data, auth=(sid, _env("TWILIO_AUTH_TOKEN")), timeout=15)
    except requests.RequestException as error:
        return SmsResult(False, error=f"network: {type(error).__name__}")
    payload = {}
    try:
        payload = response.json()
    except ValueError:
        pass
    if response.status_code in (200, 201):
        return SmsResult(True, provider_id=payload.get("sid"))
    code = payload.get("code")
    return SmsResult(False, error=f"Twilio {response.status_code}{f' ({code})' if code else ''}", opted_out=code in OPTED_OUT_ERRORS)


def valid_signature(url, params, signature):
    """Twilio's X-Twilio-Signature: HMAC-SHA1 of the URL plus the sorted POST fields, keyed with the auth token."""
    token = _env("TWILIO_AUTH_TOKEN")
    if not token or not signature:
        return False
    payload = url + "".join(f"{k}{v}" for k, v in sorted(params.items()))
    digest = base64.b64encode(hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(digest, signature)
