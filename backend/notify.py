"""
One place that creates notifications.

Two separate things live in Bluff:
- the Inbox (Notification rows): what someone received; and
- notification settings (UserSetting.notify_prefs): which categories they
  want, and on which channels.

Every notification goes through notify(). It checks the person's settings for
that category: the Inbox copy is kept unless they turned the category off
(friend requests and group invitations always reach the Inbox, because they
need an answer), and an email goes out only if they turned email on for it.
Push and SMS exist only for Announcements (announcements.py sends them); for
every other category they stay off, and the settings say so. SMS also needs a
verified phone opt-in (SmsConsent) and push a subscribed device; turning a
switch on is never consent by itself.

Push (every category): sent only to devices where the person turned push on in
Bluff, which is when the browser or phone asked them for permission. Each
category has its own Push switch; a category whose Inbox copy they turned off
starts with push off too. Pushes go out after the notification is saved
(push.py), and announcements keep their own delivery (announcements.py).
"""

import html
import json
import threading

from sqlalchemy import select

import email_service
import push
from models import Notification, User, UserSetting, utcnow

# category: (label, group, default inbox, default email, can turn inbox off)
CATEGORIES = {
    "friend_requests": ("Friend requests", "People", True, False, False),
    "group_invites": ("Group invitations", "People", True, False, False),
    "slip_outcomes": ("Completed slip outcomes", "Predictions", True, False, True),
    "game_start": ("Game start times", "Followed teams and players", True, False, True),
    "quarter_scores": ("Quarter scores", "Followed teams and players", True, False, True),
    "final_scores": ("Final scores", "Followed teams and players", True, False, True),
    "impressive_statlines": ("Impressive statlines", "Followed teams and players", True, False, True),
    "final_statlines": ("Final statlines", "Followed teams and players", True, False, True),
    "injuries": ("Injury status changes", "Followed teams and players", True, False, True),
    "player_news": ("Player news", "Followed teams and players", True, False, True),
    "team_news": ("Team news", "Followed teams and players", True, False, True),
    "account": ("Account and security", "Account", True, True, False),
    "referrals": ("Referral rewards", "Account", True, False, True),
    "newsletters": ("Promotions and newsletters", "Account", False, False, True),
    # Email, texts and push for announcements are opt-in: off until the person turns them on.
    "announcements": ("Announcements from Bluff", "Bluff", True, False, True),
}
# Text messages: announcements only. Push: every category.
PUSH_SMS_CATEGORIES = ("announcements",)
SMS_CATEGORIES = PUSH_SMS_CATEGORIES
PUSH_CATEGORIES = tuple(CATEGORIES)
# Push starts off for these until the person turns it on (marketing; announcements turn on with the device).
PUSH_OPT_IN = ("newsletters", "announcements")
CHANNELS = {
    "inbox": {"label": "Inbox", "available": True},
    "email": {"label": "Email", "available": True},
    "push": {"label": "Push", "available": True, "note": "On devices where you turned push on"},
    "sms": {"label": "Text", "available": True, "note": "Announcements only"},
}
# Alerts people can turn on for one followed team or player.
TEAM_ALERTS = ("game_start", "quarter_scores", "final_scores", "team_news")
PLAYER_ALERTS = ("game_start", "impressive_statlines", "final_statlines", "injuries", "player_news")


def load_prefs(db, user_id):
    row = db.get(UserSetting, user_id)
    raw = {}
    if row is not None and row.notify_prefs:
        try:
            raw = json.loads(row.notify_prefs) or {}
        except ValueError:
            raw = {}
    prefs = {}
    for key, (_label, _group, inbox, email, can_off) in CATEGORIES.items():
        saved = raw.get(key) or {}
        inbox_on = True if not can_off else bool(saved.get("inbox", inbox))
        push_default = False if key in PUSH_OPT_IN else inbox_on
        prefs[key] = {
            "inbox": inbox_on,
            "email": bool(saved.get("email", email)),
            "push": bool(saved.get("push", push_default)),
            "sms": key in SMS_CATEGORIES and bool(saved.get("sms", False)),
        }
    return prefs


def prefs_payload(db, user_id):
    row = db.get(UserSetting, user_id)
    return {
        "categories": [{"key": k, "label": v[0], "group": v[1], "inbox_locked": not v[4],
                        "channels": ["inbox", "email", "push"] + (["sms"] if k in SMS_CATEGORIES else [])}
                       for k, v in CATEGORIES.items()],
        "channels": [{"key": k, **v} for k, v in CHANNELS.items()],
        "prefs": load_prefs(db, user_id),
        "block_requests": bool(row.block_requests) if row else False,
    }


def save_prefs(db, user_id, changes):
    current = load_prefs(db, user_id)
    for category, channels in (changes or {}).items():
        if category not in CATEGORIES or not isinstance(channels, dict):
            continue
        for channel, value in channels.items():
            if channel == "inbox" and CATEGORIES[category][4]:
                current[category]["inbox"] = bool(value)
            elif channel == "email":
                current[category]["email"] = bool(value)
            elif channel == "push":
                current[category]["push"] = bool(value)
            elif channel == "sms" and category in SMS_CATEGORIES:
                current[category]["sms"] = bool(value)
    row = db.get(UserSetting, user_id)
    if row is None:
        row = UserSetting(user_id=user_id)
        db.add(row)
    row.notify_prefs = json.dumps({k: {c: v[c] for c in ("inbox", "email", "push", "sms") if c != "sms" or k in SMS_CATEGORIES}
                                   for k, v in current.items()})
    row.updated_at = utcnow()
    return current


def _send_email_later(to, title, body, link, category="", key=None):
    url = email_service._link(email_service.frontend_url(), link.lstrip("#")) if link else email_service.frontend_url()
    message = email_service.EmailMessage(
        to=to, subject=f"Bluff: {title}",
        text=f"{title}\n\n{body}\n\n{url}\n\nYou get these emails because you turned them on in Bluff's notification settings.",
        html=email_service._wrap(title, [html.escape(body), "You get these emails because you turned them on in Bluff's notification settings."],
                                 "Open Bluff", url),
    )
    def run():
        ok = email_service.send_email(message)   # logs the provider's error itself
        print(f"Bluff: {category or 'notification'} email {'sent' if ok else 'FAILED'}"
              f"{f' ({key})' if key else ''}")
    threading.Thread(target=run, daemon=True).start()


def notify(db, user_id, category, title, body="", *, link=None, actor_id=None, action_kind=None, action_id=None,
           dedupe_key=None, kind=None, image=None):
    """
    Add one notification for one person (the caller commits). Returns the
    Notification, or None if they turned the Inbox copy off or it already exists.

    image: what the notification shows instead of the generic icon:
    "team:LAL", "player:<espn athlete id>" or an https image URL (an article picture).

    The dedupe key is always stored, even when the Inbox copy is off (a hidden,
    already-dismissed row), so an email-only alert goes out once, never on every pass.
    """

    prefs = load_prefs(db, user_id).get(category) or {"inbox": True, "email": False}
    if dedupe_key and db.scalar(select(Notification.id).where(Notification.dedupe_key == dedupe_key)):
        return None
    wants_email = False
    if prefs["email"]:
        user = db.get(User, user_id)
        wants_email = user is not None and user.email_verified_at is not None
    wants_push = category != "announcements" and bool(prefs.get("push")) and push.has_device(db, user_id)
    if not prefs["inbox"] and not wants_email and not wants_push:
        return None
    now = utcnow()
    row = Notification(user_id=user_id, kind=kind or category, category=category, title=title[:120], body=body or "",
                       link=link, actor_id=actor_id, action_kind=action_kind, action_id=action_id,
                       action_status="pending" if action_kind else None, dedupe_key=dedupe_key,
                       image=(image or None) and str(image)[:300])
    if not prefs["inbox"]:
        row.read_at = now
        row.dismissed_at = now          # email-only: kept just to remember it was sent
    db.add(row)
    if wants_email or wants_push:
        if dedupe_key:
            db.flush()                  # a duplicate key fails here, before any email or push is sent
    if wants_email:
        _send_email_later(user.email, title, body, link, category, dedupe_key)
    if wants_push:
        push.queue(db, user_id, push.message(title, body, link, category, dedupe_key))   # sent once this commits
    return row if prefs["inbox"] else None


def resolve_action(db, action_kind, action_id, status):
    """Mark every notification about one request with its outcome (both the Inbox and the Friends tab read these)."""

    from sqlalchemy import update

    db.execute(
        update(Notification)
        .where(Notification.action_kind == action_kind, Notification.action_id == action_id)
        .values(action_status=status, read_at=utcnow())
    )
