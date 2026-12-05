"""
Outgoing email.

The provider is chosen by EMAIL_PROVIDER:
- "console" (default): prints the email to the server log (development)
- "brevo": sends through Brevo's HTTP API (needs BREVO_API_KEY and EMAIL_FROM)

To add another service later, write a class with a send(message) method and
add it to get_email_provider(). Nothing else changes.
"""

import html
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests


@dataclass
class EmailMessage:
    to: str
    subject: str
    text: str
    html: str


class ConsoleEmailProvider:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)
        print(f"[email] to={message.to} subject={message.subject}\n{message.text}\n")


class BrevoEmailProvider:
    url = "https://api.brevo.com/v3/smtp/email"

    def __init__(self, api_key, sender_email, sender_name):
        self.api_key = api_key
        self.sender_email = sender_email
        self.sender_name = sender_name

    def send(self, message):
        response = requests.post(
            self.url,
            headers={
                "api-key": self.api_key,
                "accept": "application/json",
                "content-type": "application/json",
            },
            json={
                "sender": {"name": self.sender_name, "email": self.sender_email},
                "to": [{"email": message.to}],
                "subject": message.subject,
                "htmlContent": message.html,
                "textContent": message.text,
            },
            timeout=15,
        )
        response.raise_for_status()


_provider = None


def get_email_provider():
    global _provider

    if _provider is not None:
        return _provider

    choice = os.getenv("EMAIL_PROVIDER", "").strip().lower()

    if not choice:
        choice = "brevo" if os.getenv("BREVO_API_KEY") else "console"

    if choice == "brevo":
        api_key = os.getenv("BREVO_API_KEY", "").strip()
        sender = os.getenv("EMAIL_FROM", "").strip()

        if not api_key or not sender:
            raise RuntimeError("EMAIL_PROVIDER=brevo needs BREVO_API_KEY and EMAIL_FROM.")

        _provider = BrevoEmailProvider(api_key, sender, os.getenv("EMAIL_FROM_NAME", "Bluff"))
    else:
        _provider = ConsoleEmailProvider()

    return _provider


def set_email_provider(provider):
    """Used by tests."""
    global _provider
    _provider = provider


def send_email(message):
    """Send an email. Failures are logged, never raised to the caller."""
    try:
        get_email_provider().send(message)
        return True
    except Exception as error:  # noqa: BLE001
        print(f"Bluff: email to {message.to} failed: {error}")
        return False


def frontend_url():
    return os.getenv("FRONTEND_URL", "http://127.0.0.1:5500").rstrip("/")


# Sites allowed to appear in email links. Anything else falls back to FRONTEND_URL,
# so a sign-up request can't make Bluff email a link to someone else's site.
TRUSTED_ORIGINS = {
    "https://bluff-e0dp.onrender.com",
    "https://bluffsportsapp.com",
    "https://www.bluffsportsapp.com",
}
LOCAL_ORIGIN = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d{1,5})?$")


def _origin(url):
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def link_base(app_url=None):
    """
    The page links should open: the page the person signed up from (for
    example http://127.0.0.1:5500/frontend/) when it's a trusted Bluff
    address, otherwise FRONTEND_URL.
    """

    if app_url:
        try:
            parts = urlsplit(str(app_url).strip())
        except ValueError:
            parts = None
        if parts and parts.scheme in ("http", "https") and parts.netloc and not parts.username:
            origin = f"{parts.scheme}://{parts.netloc}".lower()
            trusted = (
                origin in TRUSTED_ORIGINS
                or origin == _origin(frontend_url())
                or LOCAL_ORIGIN.match(origin)
            )
            path = parts.path or "/"
            if trusted and re.fullmatch(r"[A-Za-z0-9_\-./]*", path) and ".." not in path:
                return f"{origin}{path}".rstrip("/") if not path.endswith(".html") else f"{origin}{path}"
    return frontend_url()


def _link(base, fragment):
    joiner = "#" if base.endswith(".html") else "/#"
    return f"{base}{joiner}{fragment}"


def _wrap(title, paragraphs, button_label=None, button_url=None):
    body = "".join(f'<p style="margin:0 0 14px;color:#cfcfcf">{p}</p>' for p in paragraphs)
    button = ""
    if button_label and button_url:
        button = (
            f'<p style="margin:22px 0"><a href="{html.escape(button_url)}" '
            'style="background:#ffb21a;color:#000;padding:12px 20px;border-radius:6px;'
            f'font-weight:700;text-decoration:none">{html.escape(button_label)}</a></p>'
            f'<p style="margin:0;color:#8a8a8a;font-size:12px">Or open this link: {html.escape(button_url)}</p>'
        )
    return (
        '<div style="background:#000;padding:32px;font-family:Arial,sans-serif">'
        '<div style="max-width:480px;margin:0 auto;background:#0e0e0e;border:1px solid #2a2a2a;'
        'border-radius:10px;padding:28px">'
        f'<h1 style="margin:0 0 16px;color:#fff;font-size:22px">{html.escape(title)}</h1>'
        f"{body}{button}</div></div>"
    )


def verification_email(to, username, token, hours_left, app_url=None):
    link = _link(link_base(app_url), f"verify:{token}")
    name = html.escape(username)
    return EmailMessage(
        to=to,
        subject="Verify your Bluff account",
        text=(
            f"Hi {username},\n\nVerify your email to finish setting up your Bluff account:\n{link}\n\n"
            f"This link works once and expires in {hours_left} hours. Unverified accounts are deleted "
            "72 hours after sign-up.\n\nIf you didn't create this account, ignore this email."
        ),
        html=_wrap(
            "Verify your email",
            [
                f"Hi {name}, confirm this is your email to unlock Groups and drafts on Bluff.",
                f"This link works once and expires in {hours_left} hours. Unverified accounts are deleted 72 hours after sign-up.",
            ],
            "Verify email",
            link,
        ),
    )


def deletion_reminder_email(to, username, hours_left):
    link = f"{frontend_url()}/#account"
    return EmailMessage(
        to=to,
        subject=f"Your Bluff account will be deleted in {hours_left} hours",
        text=(
            f"Hi {username},\n\nYour Bluff account isn't verified yet. It will be deleted in about "
            f"{hours_left} hours unless you verify your email.\n\nOpen your account to resend the link: {link}"
        ),
        html=_wrap(
            "Your account isn't verified yet",
            [
                f"Hi {html.escape(username)}, your Bluff account will be deleted in about {hours_left} hours unless you verify your email.",
                "Open your account page to resend the verification link.",
            ],
            "Open my account",
            link,
        ),
    )


def account_deleted_email(to, username):
    return EmailMessage(
        to=to,
        subject="Your unverified Bluff account was deleted",
        text=(
            f"Hi {username},\n\nYour Bluff account was never verified, so it has been deleted "
            "72 hours after sign-up. You're welcome to create a new account any time."
        ),
        html=_wrap(
            "Your account was deleted",
            [
                f"Hi {html.escape(username)}, your Bluff account was never verified, so it has been deleted 72 hours after sign-up.",
                "You're welcome to create a new account any time.",
            ],
        ),
    )