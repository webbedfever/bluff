"""Bluff — admin Analytics: who has an account, who is actually using Bluff, and when.

Admins only, enforced here (accounts.admin_or_404: everyone else gets 404, as if nothing were here).

  GET /api/admin/analytics/summary   totals: accounts, online now, active, new, signed-in devices, minutes
  GET /api/admin/analytics/users     one page of accounts: search, status filter, sort, pagination

Where each number comes from (see activity.py for how it's recorded):
  registered / verified / new ........ users.created_at, users.email_verified_at (complete history)
  online ............................. user_profiles.last_seen_at: the presence heartbeat of an open page (150 s)
  last activity / active / recent .... the later of that heartbeat and the last recorded sign-in
                                       while a page is visible. Verified accounts have sent it since the
                                       Friends feature; unverified ones only since activity tracking began.
  last login ......................... users.last_login_at, recorded from activity tracking's start. Before
                                       that, only a still-valid signed-in device (kept 30 days) shows one,
                                       and it's labeled as coming from that device.
  devices / minutes .................. auth_sessions (+ last_seen_at) and user_activity_days, from the start.
"""

from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

import activity
from accounts import admin_or_404, iso
from db import get_db
from models import AuthSession, User, UserActivityDay, UserProfile, utcnow

router = APIRouter(prefix="/api/admin/analytics", include_in_schema=False)
NO_STORE = {"Cache-Control": "private, no-store"}

STATUSES = ("all", "online", "active", "recent", "inactive")
SORTS = ("activity", "registered", "login", "name")


def _count(db, *where):
    q = select(func.count()).select_from(User).outerjoin(UserProfile, UserProfile.user_id == User.id)
    for w in where:
        q = q.where(w)
    return db.scalar(q) or 0


def _last_activity():
    """SQL for the later of the last heartbeat and the last recorded sign-in (works on SQLite and Postgres)."""
    seen, login = UserProfile.last_seen_at, User.last_login_at
    return case((or_(seen.is_(None), login > seen), login), else_=seen)


def _status_filter(status, w):
    seen = _last_activity()
    if status == "online":
        return UserProfile.last_seen_at >= w["online"]
    if status == "active":          # last 24 hours (online people included)
        return seen >= w["day"]
    if status == "recent":          # 1 to 7 days ago
        return and_(seen < w["day"], seen >= w["week"])
    if status == "inactive":        # nothing in 7 days, or nothing recorded at all
        return or_(seen.is_(None), seen < w["week"])
    return None


@router.get("/summary")
def summary(response: Response, _admin: User = Depends(admin_or_404), db: Session = Depends(get_db)):
    response.headers.update(NO_STORE)
    now = utcnow()
    w = activity.windows(now)
    seen = _last_activity()
    total = _count(db)
    live_sessions = select(AuthSession).where(AuthSession.expires_at > now).subquery()
    since = activity.tracking_since(db)
    today = now.strftime("%Y-%m-%d")
    week_ago = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    days = db.execute(
        select(UserActivityDay.day, func.count(), func.coalesce(func.sum(UserActivityDay.minutes), 0))
        .where(UserActivityDay.day >= (now - timedelta(days=13)).strftime("%Y-%m-%d"))
        .group_by(UserActivityDay.day).order_by(UserActivityDay.day)
    ).all()
    by_day = {d: (n, m) for d, n, m in days}
    daily = []
    for i in range(13, -1, -1):
        d = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        tracked = since is not None and d >= since.strftime("%Y-%m-%d")
        n, m = by_day.get(d, (0, 0))
        daily.append({"day": d, "users": n if tracked else None, "minutes": int(m) if tracked else None})
    week_users = db.scalar(select(func.count(func.distinct(UserActivityDay.user_id))).where(UserActivityDay.day >= week_ago)) or 0
    return {
        "generated_at": iso(now),
        "tracking_since": iso(since),
        "accounts": {
            "registered": total,
            "verified": _count(db, User.email_verified_at.is_not(None)),
            "unverified": _count(db, User.email_verified_at.is_(None)),
            "new_24h": _count(db, User.created_at >= w["day"]),
            "new_7d": _count(db, User.created_at >= w["week"]),
            "new_30d": _count(db, User.created_at >= w["month"]),
        },
        "activity": {
            "online_now": _count(db, UserProfile.last_seen_at >= w["online"]),
            "active_24h": _count(db, seen >= w["day"]),
            "active_7d": _count(db, seen >= w["week"]),
            "active_30d": _count(db, seen >= w["month"]),
            "inactive_7d": _count(db, or_(seen.is_(None), seen < w["week"])),
            "never_recorded": _count(db, seen.is_(None)),
        },
        "sessions": {
            "signed_in_devices": db.scalar(select(func.count()).select_from(live_sessions)) or 0,
            "accounts_signed_in": db.scalar(select(func.count(func.distinct(live_sessions.c.user_id)))) or 0,
            "logins_recorded": _count(db, User.last_login_at.is_not(None)),
        },
        "time": {
            "minutes_today": int(db.scalar(select(func.coalesce(func.sum(UserActivityDay.minutes), 0)).where(UserActivityDay.day == today)) or 0),
            "minutes_7d": int(db.scalar(select(func.coalesce(func.sum(UserActivityDay.minutes), 0)).where(UserActivityDay.day >= week_ago)) or 0),
            "users_7d": week_users,
            "daily": daily,
        },
        "definitions": {
            "online": f"Bluff heard from them in the last {activity.ONLINE_SECONDS // 60}.5 minutes (a page open and visible).",
            "active": "Last activity (an open page or a sign-in) in the past 24 hours.",
            "recent": "Last activity 1 to 7 days ago.",
            "inactive": "No activity in 7 days, or none recorded yet.",
        },
    }


@router.get("/users")
def users(
    q: str = Query(default="", max_length=60),
    status: str = Query(default="all"),
    sort: str = Query(default="activity"),
    dir: str = Query(default="desc"),
    page: int = Query(default=1, ge=1, le=10000),
    per_page: int = Query(default=25, ge=5, le=100),
    response: Response = None,
    _admin: User = Depends(admin_or_404),
    db: Session = Depends(get_db),
):
    if response is not None:
        response.headers.update(NO_STORE)
    status = status if status in STATUSES else "all"
    sort = sort if sort in SORTS else "activity"
    descending = dir != "asc"
    now = utcnow()
    w = activity.windows(now)
    week_ago = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    today = now.strftime("%Y-%m-%d")

    sessions = (select(AuthSession.user_id.label("uid"), func.count().label("devices"),
                       func.max(AuthSession.created_at).label("latest_started"), func.max(AuthSession.last_seen_at).label("latest_seen"))
                .where(AuthSession.expires_at > now).group_by(AuthSession.user_id).subquery())
    minutes = (select(UserActivityDay.user_id.label("uid"), func.sum(UserActivityDay.minutes).label("week"),
                      func.sum(case((UserActivityDay.day == today, UserActivityDay.minutes), else_=0)).label("today"))
               .where(UserActivityDay.day >= week_ago).group_by(UserActivityDay.user_id).subquery())

    base = (select(User, UserProfile.display_name, UserProfile.last_seen_at, sessions.c.devices, sessions.c.latest_started,
                   sessions.c.latest_seen, minutes.c.week, minutes.c.today)
            .outerjoin(UserProfile, UserProfile.user_id == User.id)
            .outerjoin(sessions, sessions.c.uid == User.id)
            .outerjoin(minutes, minutes.c.uid == User.id))
    where = []
    text = " ".join(q.split()).lower()
    if text:
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append(or_(User.username_key.like(like, escape="\\"), func.lower(User.email).like(like, escape="\\"),
                         func.lower(UserProfile.display_name).like(like, escape="\\")))
    cond = _status_filter(status, w)
    if cond is not None:
        where.append(cond)
    for c in where:
        base = base.where(c)

    count_q = select(func.count()).select_from(User).outerjoin(UserProfile, UserProfile.user_id == User.id)
    for c in where:
        count_q = count_q.where(c)
    total = db.scalar(count_q) or 0

    col = {"activity": _last_activity(), "registered": User.created_at, "login": User.last_login_at,
           "name": User.username_key}[sort]
    order = col.desc() if descending else col.asc()
    if sort in ("activity", "login"):
        order = order.nulls_last()
    rows = db.execute(base.order_by(order, User.created_at.desc()).offset((page - 1) * per_page).limit(per_page)).all()

    out = []
    for user, display, seen, devices, latest_started, latest_seen, week, today_min in rows:
        if user.last_login_at:
            login, login_source = user.last_login_at, "recorded"
        elif latest_started:
            login, login_source = latest_started, "device"       # from a still-valid signed-in device
        else:
            login, login_source = None, None
        out.append({
            "id": user.id,
            "username": user.username,
            "display_name": display,
            "email": user.email,
            "verified": user.email_verified_at is not None,
            "registered_at": iso(user.created_at),
            "last_login_at": iso(login),
            "last_login_source": login_source,
            "logins_recorded": user.login_count or 0,
            "last_activity_at": iso(activity.last_activity(seen, user.last_login_at)),
            "status": activity.status_for(activity.last_activity(seen, user.last_login_at), now, last_heartbeat=seen),
            "devices": int(devices or 0),
            "device_last_seen_at": iso(latest_seen),
            "minutes_today": int(today_min or 0),
            "minutes_7d": int(week or 0),
        })
    return {"total": total, "page": page, "per_page": per_page, "pages": max(1, -(-total // per_page)),
            "status": status, "sort": sort, "dir": "desc" if descending else "asc", "q": q, "users": out,
            "tracking_since": iso(activity.tracking_since(db))}
