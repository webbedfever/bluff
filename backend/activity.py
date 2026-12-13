"""Bluff — account activity, for the admin Analytics page.

What is recorded, and how often (kept light on purpose):

  * a successful sign-in or sign-up: users.last_login_at and users.login_count (one write per sign-in)
  * the presence heartbeat the site already sends once a minute while a page is open and visible
    (POST /api/presence), which now also:
      - keeps user_profiles.last_seen_at (as before, at most one write per 20 seconds),
      - stamps the signed-in device's auth_sessions.last_seen_at (at most once a minute),
      - adds a minute to user_activity_days for today (at most once a minute).
    Nothing is written per click, per page or per API call.

"Online now" = a heartbeat in the last 150 seconds (the same rule Friends uses). A closed or hidden tab
stops heartbeats, so someone who just left counts as online for at most 2.5 more minutes.

History: registration dates and presence (last_seen_at, since the Friends feature) were already
recorded. Logins, per-device activity and minutes per day are recorded from the moment this code ran
(app_markers "activity_tracking_since"); nothing before that is reconstructed or guessed.
"""

from datetime import datetime, timedelta

from sqlalchemy import select

from models import AppMarker, AuthSession, UserActivityDay, UserProfile, utcnow

ONLINE_SECONDS = 150            # same as Friends' online dot (social.ONLINE_SECONDS)
PROFILE_WRITE_SECONDS = 20
SESSION_WRITE_SECONDS = 60
MINUTE_SECONDS = 55             # one counted minute per heartbeat, even with two tabs open
TRACKING_KEY = "activity_tracking_since"


def tracking_since(db, create=False):
    row = db.get(AppMarker, TRACKING_KEY)
    if row is None and create:
        row = AppMarker(key=TRACKING_KEY, at=utcnow())
        db.add(row)
    return row.at if row else None


def ensure_tracking_marker(db):
    """Called at startup: remember when the new activity fields started being recorded."""
    if tracking_since(db) is None:
        tracking_since(db, create=True)
        db.commit()


def record_login(db, user, now=None):
    """A successful sign-in (or the sign-in that comes with signing up). One write. It counts toward
    "last activity" in Analytics, but not toward "online": only the heartbeat of an open page says that,
    so Friends' online dots behave exactly as before. The caller commits."""
    now = now or utcnow()
    user.last_login_at = now
    user.login_count = (user.login_count or 0) + 1


def last_activity(seen, login):
    """The later of the last heartbeat and the last recorded sign-in."""
    if seen is None or (login is not None and login > seen):
        return login
    return seen


def record_heartbeat(db, user, token_hash=None, now=None):
    """One presence heartbeat. Writes only what is due; returns True if anything changed."""
    now = now or utcnow()
    changed = False

    profile = db.get(UserProfile, user.id)
    if profile is None:
        profile = UserProfile(user_id=user.id)
        db.add(profile)
    if profile.last_seen_at is None or (now - profile.last_seen_at).total_seconds() > PROFILE_WRITE_SECONDS:
        profile.last_seen_at = now
        changed = True

    if token_hash:
        session = db.get(AuthSession, token_hash)
        if session is not None and session.user_id == user.id and (
                session.last_seen_at is None or (now - session.last_seen_at).total_seconds() >= SESSION_WRITE_SECONDS):
            session.last_seen_at = now
            changed = True

    day = now.strftime("%Y-%m-%d")
    row = db.get(UserActivityDay, (user.id, day))
    if row is None:
        db.add(UserActivityDay(user_id=user.id, day=day, minutes=1, first_seen_at=now, last_seen_at=now))
        changed = True
    elif (now - row.last_seen_at).total_seconds() >= MINUTE_SECONDS:
        row.minutes = (row.minutes or 0) + 1
        row.last_seen_at = now
        changed = True
    return changed


def status_for(last_activity, now=None, last_heartbeat=None):
    """online (heartbeat in the last 150 s) | active (activity in the last 24 h) | recent (last 7 days) |
    inactive (older, or nothing recorded). A sign-in alone never makes someone "online"."""
    now = now or utcnow()
    if last_heartbeat is not None and (now - last_heartbeat).total_seconds() <= ONLINE_SECONDS:
        return "online"
    if last_activity is None:
        return "inactive"
    age = (now - last_activity).total_seconds()
    if age <= 86400:
        return "active"
    if age <= 7 * 86400:
        return "recent"
    return "inactive"


def windows(now=None):
    now = now or utcnow()
    return {
        "online": now - timedelta(seconds=ONLINE_SECONDS),
        "day": now - timedelta(days=1),
        "week": now - timedelta(days=7),
        "month": now - timedelta(days=30),
    }
