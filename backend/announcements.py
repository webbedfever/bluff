"""
Admin announcements, and the per-person pieces they need: push subscriptions,
text message opt-in, and email unsubscribe.

An announcement is stored first, then delivered in the background (after the admin's
request returns). Each (announcement, person, channel) has one AnnouncementDelivery row,
unique in the database, and a row is claimed atomically before anything is sent, so a
retry or a second run never sends the same thing twice; a retry only touches rows that
failed (or got stuck mid-send). Nothing is reported as sent unless the provider accepted it.

Who gets what:
- everyone: verified accounts only, admins left out unless included on purpose;
- inbox: unless they turned Inbox announcements off;
- email: only if they turned email announcements on (off by default) and email is set up;
- text: only with an active, code-confirmed phone opt-in and text announcements on;
- push: only with announcements push on and at least one subscribed device.
"""

import hashlib
import html
import json
import re
import secrets
from datetime import timedelta
from urllib.parse import parse_qsl

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import email_service
import notify as notify_module
import push
import sms_provider
from accounts import StrictModel, admin_emails, admin_user, current_user, verified_user
from db import SessionLocal, get_db
from models import (Announcement, AnnouncementDelivery, Notification, PushSubscription, SmsConsent, User, UserSetting,
                    utcnow)
from rate_limit import enforce

router = APIRouter(prefix="/api", tags=["announcements"])
CHANNELS = ("inbox", "email", "sms", "push")
STUCK = timedelta(minutes=15)                 # a "sending" row older than this (server restarted mid-send) can be retried
DUPLICATE_WINDOW = timedelta(minutes=30)
SMS_CONSENT_TEXT = ("I agree to get Bluff announcements by text message at this number. Message frequency varies "
                    "(usually a few a month). Message and data rates may apply. Reply STOP to cancel, HELP for help. "
                    "Consent isn't required to use Bluff.")
STOP_WORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "REVOKE", "OPTOUT"}


# =========================================================
# Channels: what's set up on the server
# =========================================================

def email_status():
    provider = email_service.get_email_provider()
    if isinstance(provider, email_service.ConsoleEmailProvider):
        import os
        if os.getenv("EMAIL_PROVIDER", "").strip().lower() == "console":
            return {"available": True, "provider": "console", "note": "Local testing: emails are printed in the server log, not sent."}
        return {"available": False, "provider": None, "note": "Email isn't set up on the server (BREVO_API_KEY and EMAIL_FROM are empty)."}
    return {"available": True, "provider": type(provider).__name__.replace("EmailProvider", "").lower() or "email", "note": None}


def channel_status():
    return {"inbox": {"available": True, "provider": "bluff", "note": None}, "email": email_status(),
            "sms": sms_provider.status(), "push": {k: v for k, v in push.status().items() if k != "public_key"}}


# =========================================================
# Audience
# =========================================================

def recipients(db, audience, user_ids, include_admins):
    query = select(User).where(User.email_verified_at.is_not(None))
    if audience == "users":
        query = query.where(User.id.in_(user_ids or ["-"]))
    users = db.scalars(query.order_by(User.created_at)).all()
    if audience == "all" and not include_admins:
        admins = admin_emails()
        users = [u for u in users if u.email not in admins]
    return users


def wants(db, user, channel):
    """(will it be sent, why not) for one person on one channel, from their settings and consent."""
    prefs = notify_module.load_prefs(db, user.id)["announcements"]
    if channel == "inbox":
        return (True, None) if prefs["inbox"] else (False, "Turned off Inbox announcements")
    if channel == "email":
        return (True, None) if prefs["email"] else (False, "Email announcements off (opt-in)")
    if channel == "sms":
        consent = db.get(SmsConsent, user.id)
        if consent is None or consent.status != "active":
            return False, "No text message opt-in"
        return (True, None) if prefs["sms"] else (False, "Text announcements off")
    if channel == "push":
        if not prefs["push"]:
            return False, "Push announcements off"
        has = db.scalar(select(func.count()).select_from(PushSubscription).where(PushSubscription.user_id == user.id))
        return (True, None) if has else (False, "No device with push turned on")
    return False, "Unknown channel"


def reach(db, users, channels):
    """How many people each channel would reach (the editor's preview)."""
    out = {}
    for ch in channels:
        out[ch] = sum(1 for u in users if wants(db, u, ch)[0])
    return out


# =========================================================
# Delivery
# =========================================================

def _push_message(a):
    body = re.sub(r"\s+", " ", a.body).strip()
    return {"title": a.title, "body": body[:140] + ("…" if len(body) > 140 else ""),
            "url": f"./#announcements/{a.id}", "tag": f"announcement-{a.id}"}


def _sms_text(a):
    flat = re.sub(r"\s+", " ", a.body).strip()
    text = f"Bluff: {a.title}\n{flat}"
    text = text[:300] + ("…" if len(text) > 300 else "")
    return text + (f"\n{a.link}" if a.link else "") + "\nReply STOP to opt out."


def unsubscribe_link(db, user):
    row = db.get(UserSetting, user.id)
    if row is None:
        row = UserSetting(user_id=user.id)
        db.add(row)
    if not row.unsubscribe_key:
        row.unsubscribe_key = secrets.token_urlsafe(18)
        db.flush()
    return email_service._link(email_service.frontend_url(), f"unsubscribe?u={user.id}&k={row.unsubscribe_key}")


def _email(db, a, user):
    url = a.link or email_service._link(email_service.frontend_url(), f"announcements/{a.id}")
    unsub = unsubscribe_link(db, user)
    paragraphs = [html.escape(p).replace("\n", "<br>") for p in re.split(r"\n\s*\n", a.body.strip()) if p.strip()]
    footer = (f'You get Bluff announcement emails because you turned them on in Settings. '
              f'<a href="{html.escape(unsub)}" style="color:#8a8a8a">Unsubscribe</a>.')
    return email_service.EmailMessage(
        to=user.email, subject=f"Bluff: {a.title}",
        text=f"{a.title}\n\n{a.body}\n\n{url}\n\nUnsubscribe from announcement emails: {unsub}",
        html=email_service._wrap(a.title, paragraphs + [f'<span style="font-size:12px;color:#8a8a8a">{footer}</span>'],
                                 "Open in Bluff" if not a.link else "Learn more", url))


def _send_one(db, a, user, channel):
    """Returns (status, detail). Never raises for a provider problem."""
    ok, why = wants(db, user, channel)
    if not ok:
        return "skipped", why
    if channel == "inbox":
        row = Notification(user_id=user.id, kind="announcement", category="announcements", title=a.title[:120],
                           body=a.body, link=f"#announcements/{a.id}", dedupe_key=f"announcement:{a.id}:{user.id}")
        try:
            with db.begin_nested():
                db.add(row)
        except IntegrityError:
            pass                                    # already in their Inbox
        return "sent", None
    if channel == "email":
        if not email_status()["available"]:
            return "failed", "Email isn't set up on the server"
        message = _email(db, a, user)
        return ("sent", None) if email_service.send_email(message) else ("failed", "The email provider refused it")
    if channel == "sms":
        if not sms_provider.configured() and sms_provider._sender is None:
            return "failed", "Text messages aren't set up on the server"
        consent = db.get(SmsConsent, user.id)
        result = sms_provider.send(consent.phone, _sms_text(a))
        if result.opted_out:
            consent.status, consent.opted_out_at = "opted_out", utcnow()
            notify_module.save_prefs(db, user.id, {"announcements": {"sms": False}})
            return "skipped", "Opted out by text (STOP)"
        return ("sent", None) if result.ok else ("failed", result.error or "Text provider error")
    if channel == "push":
        if not push.configured() and push._sender is None:
            return "failed", "Push isn't set up on the server"
        subs = db.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id)).all()
        sent, errors = 0, []
        for sub in subs:
            result = push.send({"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}, _push_message(a))
            if result.ok:
                sent += 1
                sub.last_success_at = utcnow()
            elif result.gone:
                db.delete(sub)                      # the browser or app was removed: stop trying it
            else:
                errors.append(result.error or "error")
        if sent:
            return "sent", f"{sent} device{'s' if sent != 1 else ''}"
        return ("failed", errors[0][:160]) if errors else ("skipped", "Push subscription expired")
    return "skipped", "Unknown channel"


def deliver(announcement_id, retry=False):
    """Create the missing delivery rows, then send every one that's due. Safe to run any number of times."""
    with SessionLocal() as db:
        a = db.get(Announcement, announcement_id)
        if a is None or a.archived_at is not None:
            return {}
        channels = [c for c in a.channels.split(",") if c in CHANNELS]
        users = recipients(db, a.audience, json.loads(a.user_ids_json or "[]"), a.include_admins)
        existing = {(uid, ch) for uid, ch in db.execute(select(AnnouncementDelivery.user_id, AnnouncementDelivery.channel)
                                                        .where(AnnouncementDelivery.announcement_id == a.id)).all()}
        for u in users:
            for ch in channels:
                if (u.id, ch) not in existing:
                    try:
                        with db.begin_nested():
                            db.add(AnnouncementDelivery(announcement_id=a.id, user_id=u.id, channel=ch))
                    except IntegrityError:
                        pass                        # another run made it first
        db.commit()
        due = ["pending"] + (["failed"] if retry else [])
        rows = db.scalars(select(AnnouncementDelivery).where(AnnouncementDelivery.announcement_id == a.id)
                          .order_by(AnnouncementDelivery.id)).all()
        for row in rows:
            stuck = retry and row.status == "sending" and row.updated_at < utcnow() - STUCK
            if row.status not in due and not stuck:
                continue
            claimed = db.execute(update(AnnouncementDelivery)
                                 .where(AnnouncementDelivery.id == row.id, AnnouncementDelivery.status == row.status)
                                 .values(status="sending", attempts=AnnouncementDelivery.attempts + 1, updated_at=utcnow())).rowcount
            db.commit()
            if claimed != 1:
                continue                            # someone else is sending this one
            user = db.get(User, row.user_id)
            try:
                status, detail = _send_one(db, a, user, row.channel) if user else ("skipped", "Account deleted")
            except Exception as error:  # noqa: BLE001 - one bad row must not stop the rest
                db.rollback()
                status, detail = "failed", type(error).__name__
            db.execute(update(AnnouncementDelivery).where(AnnouncementDelivery.id == row.id)
                       .values(status=status, detail=(detail or None) and detail[:160], updated_at=utcnow()))
            db.commit()
        return counts(db, a.id)


def counts(db, announcement_id):
    out = {}
    for ch, status, n in db.execute(select(AnnouncementDelivery.channel, AnnouncementDelivery.status, func.count())
                                    .where(AnnouncementDelivery.announcement_id == announcement_id)
                                    .group_by(AnnouncementDelivery.channel, AnnouncementDelivery.status)).all():
        out.setdefault(ch, {})[status] = n
    return out


# =========================================================
# Admin routes
# =========================================================

class AnnouncementBody(StrictModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=2000)
    link: str | None = Field(default=None, max_length=300)
    audience: str = Field(default="all", pattern="^(all|users)$")
    usernames: list[str] = Field(default_factory=list, max_length=200)
    include_admins: bool = False
    channels: list[str] = Field(min_length=1, max_length=4)
    send_key: str = Field(min_length=8, max_length=40)
    confirm_duplicate: bool = False


def _clean(body, db):
    title, text = body.title.strip(), body.body.strip()
    if not title or not text:
        raise HTTPException(status_code=422, detail="Add a title and a message.")
    channels = []
    for ch in body.channels:
        if ch not in CHANNELS:
            raise HTTPException(status_code=422, detail=f"Unknown channel: {ch}")
        if ch not in channels:
            channels.append(ch)
    link = (body.link or "").strip() or None
    if link and not re.match(r"^(https://|#)", link):
        raise HTTPException(status_code=422, detail="The link must start with https:// or # (a Bluff page like #stories).")
    user_ids = []
    if body.audience == "users":
        names = [n.strip().lstrip("@").lower() for n in body.usernames if n.strip()]
        if not names:
            raise HTTPException(status_code=422, detail="Add at least one username.")
        found = {u.username_key: u for u in db.scalars(select(User).where(User.username_key.in_(names))).all()}
        missing = [n for n in names if n not in found]
        if missing:
            raise HTTPException(status_code=422, detail=f"No account named: {', '.join('@' + n for n in missing)}")
        unverified = [f"@{u.username}" for u in found.values() if u.email_verified_at is None]
        if unverified:
            raise HTTPException(status_code=422, detail=f"Not verified yet (can't receive announcements): {', '.join(unverified)}")
        user_ids = [found[n].id for n in names]
    return title, text, link, channels, user_ids


def admin_payload(db, a):
    return {"id": a.id, "title": a.title, "body": a.body, "link": a.link, "audience": a.audience,
            "recipients": len(json.loads(a.user_ids_json or "[]")) if a.audience == "users" else None,
            "include_admins": a.include_admins, "channels": a.channels.split(","),
            "published_at": a.published_at.isoformat() + "Z" if a.published_at else None,
            "archived_at": a.archived_at.isoformat() + "Z" if a.archived_at else None,
            "results": counts(db, a.id)}


@router.get("/admin/announcements")
def list_announcements(archived: bool = False, _admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    query = select(Announcement)
    if not archived:
        query = query.where(Announcement.archived_at.is_(None))
    rows = db.scalars(query.order_by(Announcement.id.desc()).limit(100)).all()
    everyone = recipients(db, "all", [], False)
    return {"announcements": [admin_payload(db, a) for a in rows], "channels": channel_status(),
            "audience_all": len(everyone)}


@router.post("/admin/announcements/preview")
def preview(body: AnnouncementBody, _admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    title, text, link, channels, user_ids = _clean(body, db)
    users = recipients(db, body.audience, user_ids, body.include_admins)
    status = channel_status()
    return {"title": title, "body": text, "link": link, "channels": channels, "audience": len(users),
            "reach": reach(db, users, channels), "unavailable": {c: status[c]["note"] for c in channels if not status[c]["available"]},
            "push": _push_message(Announcement(id=0, title=title, body=text)), "sms": _sms_text(Announcement(title=title, body=text, link=link))}


@router.post("/admin/announcements", status_code=201)
def create(body: AnnouncementBody, background: BackgroundTasks, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    title, text, link, channels, user_ids = _clean(body, db)
    again = db.scalar(select(Announcement).where(Announcement.send_key == body.send_key))
    if again is not None:
        return admin_payload(db, again)            # the same Send, received twice: nothing new
    status = channel_status()
    off = [c for c in channels if not status[c]["available"]]
    if off:
        raise HTTPException(status_code=422, detail={"code": "channel_unavailable", "message":
                            " ".join(status[c]["note"] for c in off) + " Turn those channels off to send.", "channels": off})
    recent = db.scalar(select(Announcement).where(Announcement.title == title, Announcement.body == text,
                                                  Announcement.archived_at.is_(None),
                                                  Announcement.published_at >= utcnow() - DUPLICATE_WINDOW))
    if recent is not None and not body.confirm_duplicate:
        raise HTTPException(status_code=409, detail={"code": "duplicate", "message":
                            "You sent this same announcement less than 30 minutes ago. Send it again anyway?"})
    a = Announcement(title=title, body=text, link=link, audience=body.audience, user_ids_json=json.dumps(user_ids),
                     include_admins=body.include_admins, channels=",".join(channels), send_key=body.send_key,
                     created_by=admin.id, published_at=utcnow())
    db.add(a)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return admin_payload(db, db.scalar(select(Announcement).where(Announcement.send_key == body.send_key)))
    background.add_task(deliver, a.id)              # stored first; sending happens after this request returns
    return admin_payload(db, a)


@router.post("/admin/announcements/{announcement_id}/retry")
def retry(announcement_id: int, background: BackgroundTasks, _admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    a = db.get(Announcement, announcement_id)
    if a is None or a.archived_at is not None:
        raise HTTPException(status_code=404, detail="Announcement not found.")
    background.add_task(deliver, a.id, True)
    return admin_payload(db, a)


@router.post("/admin/announcements/{announcement_id}/archive")
def archive(announcement_id: int, _admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Hide it: off the admin list and out of everyone's Inbox. Emails, texts and pushes already sent can't be recalled."""
    a = db.get(Announcement, announcement_id)
    if a is None:
        raise HTTPException(status_code=404, detail="Announcement not found.")
    a.archived_at = a.archived_at or utcnow()
    db.execute(delete(Notification).where(Notification.dedupe_key.like(f"announcement:{a.id}:%")))
    db.commit()
    return admin_payload(db, a)


# =========================================================
# Reading an announcement (the Inbox link and push notifications open this)
# =========================================================

@router.get("/announcements/{announcement_id}")
def read_one(announcement_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = db.get(Announcement, announcement_id)
    from accounts import is_admin
    got = a is not None and db.scalar(select(AnnouncementDelivery.id).where(
        AnnouncementDelivery.announcement_id == a.id, AnnouncementDelivery.user_id == user.id))
    if a is None or a.archived_at is not None or not (got or is_admin(user)):
        raise HTTPException(status_code=404, detail="This announcement isn't available.")
    db.execute(update(Notification).where(Notification.dedupe_key == f"announcement:{a.id}:{user.id}",
                                          Notification.read_at.is_(None)).values(read_at=utcnow()))
    db.commit()
    return {"id": a.id, "title": a.title, "body": a.body, "link": a.link,
            "published_at": a.published_at.isoformat() + "Z" if a.published_at else None}


# =========================================================
# Push subscriptions (one per browser or installed app)
# =========================================================

class SubscriptionBody(StrictModel):
    endpoint: str = Field(min_length=10, max_length=600)
    keys: dict
    device: str | None = Field(default=None, max_length=60)


class EndpointBody(StrictModel):
    endpoint: str = Field(min_length=10, max_length=600)


@router.get("/push/config")
def push_config():
    return push.status()


@router.get("/push/subscriptions")
def my_devices(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id).order_by(PushSubscription.id)).all()
    return {"devices": [{"id": s.id, "device": s.device or "Browser", "endpoint_hash": hashlib.sha256(s.endpoint.encode()).hexdigest()[:16],
                         "added_at": s.created_at.isoformat() + "Z"} for s in rows], **push.status()}


@router.post("/push/subscriptions", status_code=201)
def subscribe(body: SubscriptionBody, request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    enforce(request, "push-subscribe", limit=20, window_seconds=3600, extra=user.id)
    if not push.configured():
        raise HTTPException(status_code=503, detail="Push isn't set up on Bluff's server yet.")
    if not body.endpoint.startswith("https://"):
        raise HTTPException(status_code=422, detail="Invalid push subscription.")
    p256dh, auth = str(body.keys.get("p256dh") or ""), str(body.keys.get("auth") or "")
    if not (20 <= len(p256dh) <= 200 and 8 <= len(auth) <= 60):
        raise HTTPException(status_code=422, detail="Invalid push subscription.")
    row = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if row is None:
        row = PushSubscription(endpoint=body.endpoint, user_id=user.id, p256dh=p256dh, auth=auth)
        db.add(row)
    # The same browser signed in to another account: the device now belongs to whoever turned push on.
    row.user_id, row.p256dh, row.auth, row.device = user.id, p256dh, auth, (body.device or "").strip()[:60] or None
    notify_module.save_prefs(db, user.id, {"announcements": {"push": True}})
    db.commit()
    return {"ok": True, "id": row.id}


class ResubscribeBody(StrictModel):
    old_endpoint: str = Field(min_length=10, max_length=600)
    endpoint: str = Field(min_length=10, max_length=600)
    keys: dict


@router.post("/push/resubscribe")
def resubscribe(body: ResubscribeBody, request: Request, db: Session = Depends(get_db)):
    """The browser replaced a push subscription (the service worker's pushsubscriptionchange). The service
    worker can't see the sign-in token, so the old subscription's address (a long secret URL only that
    browser and Bluff know) proves it's the same device. Unknown addresses change nothing."""
    enforce(request, "push-resubscribe", limit=20, window_seconds=3600)
    p256dh, auth_key = str(body.keys.get("p256dh") or ""), str(body.keys.get("auth") or "")
    if not body.endpoint.startswith("https://") or not (20 <= len(p256dh) <= 200 and 8 <= len(auth_key) <= 60):
        raise HTTPException(status_code=422, detail="Invalid push subscription.")
    row = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.old_endpoint))
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")
    taken = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if taken is not None and taken.id != row.id:
        db.delete(taken)
        db.flush()
    row.endpoint, row.p256dh, row.auth = body.endpoint, p256dh, auth_key
    db.commit()
    return {"ok": True}


@router.post("/push/unsubscribe")
def unsubscribe_device(body: EndpointBody, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    db.execute(delete(PushSubscription).where(PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == user.id))
    db.commit()
    return {"ok": True}


@router.post("/push/test")
def push_test(request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    """Sends a test notification to your own devices."""
    enforce(request, "push-test", limit=5, window_seconds=600, extra=user.id)
    if not push.configured() and push._sender is None:
        raise HTTPException(status_code=503, detail="Push isn't set up on Bluff's server yet.")
    subs = db.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id)).all()
    if not subs:
        raise HTTPException(status_code=409, detail="Turn on push on this device first.")
    sent = 0
    for sub in subs:
        result = push.send({"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
                           {"title": "Bluff test notification", "body": "Push notifications work on this device.",
                            "url": "./#settings", "tag": "bluff-test"})
        if result.ok:
            sent += 1
        elif result.gone:
            db.delete(sub)
    db.commit()
    return {"sent": sent, "devices": len(subs)}


# =========================================================
# Text message opt-in (double opt-in: the number must confirm a code)
# =========================================================

class PhoneBody(StrictModel):
    phone: str = Field(min_length=7, max_length=24)
    agree: bool


class CodeBody(StrictModel):
    code: str = Field(min_length=4, max_length=8)


def normalize_phone(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 10:
        digits = "1" + digits
    if len(digits) == 11 and digits.startswith("1") and digits[1] not in "01":
        return "+" + digits
    return None


def _mask(phone):
    return f"(•••) •••-{phone[-4:]}" if phone else None


def sms_payload(db, user):
    row = db.get(SmsConsent, user.id)
    return {**sms_provider.status(), "consent_text": SMS_CONSENT_TEXT,
            "status": row.status if row else "none", "phone": _mask(row.phone) if row else None}


@router.get("/sms")
def my_sms(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    return sms_payload(db, user)


@router.post("/sms/start")
def sms_start(body: PhoneBody, request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    enforce(request, "sms-start", limit=5, window_seconds=3600, extra=user.id)
    if not sms_provider.configured() and sms_provider._sender is None:
        raise HTTPException(status_code=503, detail="Text messages aren't available on Bluff yet.")
    if not body.agree:
        raise HTTPException(status_code=422, detail="Check the box to agree to receive texts.")
    phone = normalize_phone(body.phone)
    if phone is None:
        raise HTTPException(status_code=422, detail="Enter a US mobile number, like (901) 555-0123.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    row = db.get(SmsConsent, user.id) or SmsConsent(user_id=user.id, phone=phone, consent_text=SMS_CONSENT_TEXT)
    row.phone, row.status, row.consent_text = phone, "pending", SMS_CONSENT_TEXT
    row.code_hash = hashlib.sha256(f"{user.id}:{code}".encode()).hexdigest()
    row.code_expires_at, row.code_attempts, row.updated_at = utcnow() + timedelta(minutes=10), 0, utcnow()
    db.merge(row)
    result = sms_provider.send(phone, f"Your Bluff code is {code}. It confirms you want Bluff announcements by text. Reply STOP to opt out.")
    if not result.ok:
        db.rollback()
        raise HTTPException(status_code=502, detail="We couldn't text that number. Check it and try again.")
    db.commit()
    return sms_payload(db, user)


@router.post("/sms/confirm")
def sms_confirm(body: CodeBody, request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    enforce(request, "sms-confirm", limit=10, window_seconds=600, extra=user.id)
    row = db.get(SmsConsent, user.id)
    if row is None or row.status != "pending" or not row.code_hash or row.code_expires_at <= utcnow() or row.code_attempts >= 5:
        raise HTTPException(status_code=400, detail="That code expired. Send a new one.")
    row.code_attempts += 1
    if hashlib.sha256(f"{user.id}:{body.code.strip()}".encode()).hexdigest() != row.code_hash:
        db.commit()
        raise HTTPException(status_code=400, detail="That code isn't right.")
    row.status, row.consented_at, row.code_hash, row.opted_out_at, row.updated_at = "active", utcnow(), None, None, utcnow()
    notify_module.save_prefs(db, user.id, {"announcements": {"sms": True}})
    db.commit()
    return sms_payload(db, user)


@router.post("/sms/stop")
def sms_stop(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = db.get(SmsConsent, user.id)
    if row is not None:
        row.status, row.opted_out_at, row.code_hash, row.updated_at = "opted_out", utcnow(), None, utcnow()
    notify_module.save_prefs(db, user.id, {"announcements": {"sms": False}})
    db.commit()
    return sms_payload(db, user)


@router.post("/sms/inbound")
async def sms_inbound(request: Request, db: Session = Depends(get_db)):
    """Twilio's incoming-message webhook: records STOP (and friends) as an opt-out. Signed by Twilio."""
    raw = (await request.body()).decode("utf-8", "replace")
    params = dict(parse_qsl(raw, keep_blank_values=True))
    url = str(request.url)
    if request.headers.get("x-forwarded-proto") == "https" and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    if not sms_provider.valid_signature(url, params, request.headers.get("x-twilio-signature", "")):
        raise HTTPException(status_code=403, detail="Bad signature.")
    word = re.sub(r"[^A-Z]", "", str(params.get("Body", "")).upper())
    if word in STOP_WORDS or str(params.get("OptOutType", "")).upper() == "STOP":
        phone = normalize_phone(params.get("From"))
        for row in db.scalars(select(SmsConsent).where(SmsConsent.phone == phone)).all():
            row.status, row.opted_out_at, row.updated_at = "opted_out", utcnow(), utcnow()
            notify_module.save_prefs(db, row.user_id, {"announcements": {"sms": False}})
        db.commit()
    return Response(content="<Response></Response>", media_type="application/xml")


# =========================================================
# Email unsubscribe (the link in every announcement email; no sign-in needed)
# =========================================================

class UnsubscribeBody(StrictModel):
    u: str = Field(min_length=1, max_length=32)
    k: str = Field(min_length=8, max_length=40)


@router.post("/email/unsubscribe")
def email_unsubscribe(body: UnsubscribeBody, request: Request, db: Session = Depends(get_db)):
    enforce(request, "unsubscribe", limit=20, window_seconds=600)
    row = db.get(UserSetting, body.u)
    if row is None or not row.unsubscribe_key or not secrets.compare_digest(row.unsubscribe_key, body.k):
        raise HTTPException(status_code=404, detail="This unsubscribe link isn't valid.")
    notify_module.save_prefs(db, body.u, {"announcements": {"email": False}})
    db.commit()
    return {"ok": True}
