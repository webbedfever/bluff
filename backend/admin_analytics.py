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

import os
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


# =========================================================
# Resources: what Bluff uses of each service (admins only)
# =========================================================
#
# Plan limits come from each provider's pricing page (checked Dec 12, 2026) and the plan Bluff is on,
# which can be overridden with NEON_PLAN / RENDER_PLAN when it changes. They're labeled "plan" on the
# page; provider-reported usage is labeled with the provider's name; Bluff's own counts say "Bluff".

GB = 1024 ** 3
PLANS = {
    "neon": {
        "free": {"label": "Neon Free", "price": 0, "transfer_bytes": 5 * GB, "compute_cu_hours": 100, "storage_bytes": 1 * GB},
        "launch": {"label": "Neon Launch", "price": None, "transfer_bytes": 500 * GB, "compute_cu_hours": None, "storage_bytes": None},
    },
    "render": {
        "free": {"label": "Render Free web service", "price": 0, "ram_mb": 512, "instance_hours": 750, "bandwidth_gb": 5},
        "starter": {"label": "Render 0.5 CPU / 512 MB ($7)", "price": 7, "ram_mb": 512, "instance_hours": None, "bandwidth_gb": 5},
        "standard": {"label": "Render 1 CPU / 2 GB ($25)", "price": 25, "ram_mb": 2048, "instance_hours": None, "bandwidth_gb": 5},
    },
}
SERVICES = [
    # id, name, what Bluff uses it for, env vars that switch it on (names only), plan text, daily/monthly limit
    {"id": "espn", "name": "ESPN", "role": "Scores, box scores, rosters, stats, news (public endpoints)",
     "env": [], "plan": "Public, unofficial endpoints. No published quota or price.", "limit": None},
    {"id": "propline", "name": "PropLine", "role": "Odds, player props, lineups, player game logs",
     "env": ["PROPLINE_API_KEY"], "plan": "Free: 1,000 requests a day (Hobby $9/mo: 5,000/day; Pro $19/mo: 25,000/day)",
     "limit": {"per": "day", "n": 1000}},
    {"id": "brevo", "name": "Brevo (email)", "role": "Verification, password and alert emails",
     "env": ["BREVO_API_KEY"], "plan": "Free: 300 emails a day (Starter from $9/mo)", "limit": {"per": "day", "n": 300}},
    {"id": "x", "name": "X API", "role": "Sportsroom posts (text only)",
     "env": ["X_CLIENT_ID", "X_API_KEY"], "plan": "Pay per use: $0.015 per post ($0.20 if it has a link)", "limit": None},
    {"id": "azure", "name": "Azure AI Content Safety", "role": "Profile picture moderation",
     "env": ["AZURE_CONTENT_SAFETY_ENDPOINT"], "plan": "Free (F0): 5,000 images a month", "limit": {"per": "month", "n": 5000}},
    {"id": "anthropic", "name": "Anthropic", "role": "Sportsroom writer (optional)", "env": ["ANTHROPIC_API_KEY"],
     "plan": "Pay per token", "limit": None},
    {"id": "openai", "name": "OpenAI", "role": "Sportsroom writer / moderation (optional)", "env": ["OPENAI_API_KEY"],
     "plan": "Pay per token", "limit": None},
    {"id": "api_sports", "name": "API-Sports NBA", "role": "Admin provider check only", "env": ["API_SPORTS_KEY"],
     "plan": "Free: 100 requests a day", "limit": {"per": "day", "n": 100}},
    {"id": "push", "name": "Web push (Apple/Google/Mozilla)", "role": "Push notifications", "env": ["VAPID_PUBLIC_KEY"],
     "plan": "Free", "limit": None},
    {"id": "stripe", "name": "Stripe", "role": "Bluff Premium (test mode only)", "env": ["STRIPE_SECRET_KEY"],
     "plan": "No fee until real payments", "limit": None},
    {"id": "twilio", "name": "Twilio", "role": "SMS (switched off in the app)", "env": ["TWILIO_ACCOUNT_SID"],
     "plan": "Pay per message", "limit": None},
]


def _plan(kind):
    name = (os.getenv(f"{kind.upper()}_PLAN") or "free").strip().lower()
    return name, PLANS[kind].get(name) or PLANS[kind]["free"]


def _sum_out(series, service, field="n"):
    return sum(((row.get("out") or {}).get(service) or {}).get(field, 0) for row in series)


@router.get("/resources")
def resources(response: Response, _admin: User = Depends(admin_or_404), db: Session = Depends(get_db)):
    import nba_data
    import resource_usage as ru

    response.headers.update(NO_STORE)
    now = utcnow()
    hist = ru.history(db)
    today, month = hist["daily"][-1:], [d for d in hist["daily"] if d["t"][:7] == now.strftime("%Y-%m")]

    size, size_source = ru.database_size(db)
    neon_plan_name, neon_plan = _plan("neon")
    neon = ru.neon_project()
    render_plan_name, render_plan = _plan("render")
    render = ru.render_metrics()
    brevo = ru.brevo_account()

    def meter(label, used, limit, unit, source, note=None):
        pct = round(100 * used / limit, 1) if (used is not None and limit) else None
        return {"label": label, "used": used, "limit": limit, "remaining": (limit - used) if (used is not None and limit) else None,
                "pct": pct, "unit": unit, "source": source, "note": note}

    neon_meters = []
    if neon.get("ok"):
        neon_meters = [
            meter("Network transfer (this billing period)", neon.get("data_transfer_bytes"), neon_plan["transfer_bytes"], "bytes", "Neon API"),
            meter("Compute (CU-hours, this period)", round((neon.get("compute_time_seconds") or 0) / 3600, 2), neon_plan["compute_cu_hours"], "CU-hours", "Neon API"),
            meter("Storage", neon.get("storage_bytes"), neon_plan["storage_bytes"], "bytes", "Neon API"),
        ]
    neon_meters.append(meter("Database size", size, neon_plan.get("storage_bytes"), "bytes",
                             "Postgres" if size_source == "postgres" else "SQLite (local)",
                             "pg_database_size(); Neon's storage figure is measured differently and can differ a little."))
    month_active_min = sum(d["db_active_min"] for d in month)
    month_wakes = sum(d["db_wakes"] for d in month)

    services = []
    for s in SERVICES:
        configured = all(bool(os.getenv(name, "").strip()) for name in s["env"]) if s["env"] else True
        entry = {**s, "configured": configured,
                 "calls_today": _sum_out(today, s["id"]), "calls_month": _sum_out(month, s["id"]),
                 "errors_month": _sum_out(month, s["id"], "err"), "rate_limited_month": _sum_out(month, s["id"], "s429"),
                 "bytes_month": _sum_out(month, s["id"], "bytes"),
                 "quota_headers": ru.rate_headers().get(s["id"])}
        if s["limit"]:
            used = entry["calls_today"] if s["limit"]["per"] == "day" else entry["calls_month"]
            entry["meter"] = meter(f"Requests this {s['limit']['per']}", used, s["limit"]["n"], "requests", "Bluff")
        if s["id"] == "brevo" and brevo.get("ok"):
            entry["provider"] = {"source": "Brevo API", "plans": brevo.get("plans")}
        services.append(entry)

    return {
        "generated_at": iso(now),
        "recorded_since": hist["recorded_since"],
        "neon": {
            "plan": neon_plan["label"], "plan_key": neon_plan_name,
            "connected": bool(neon.get("ok")), "configured": neon.get("configured", False),
            "error": None if neon.get("ok") or not neon.get("configured") else neon.get("error"),
            "period": {"start": neon.get("period_start"), "end": neon.get("period_end")} if neon.get("ok") else None,
            "meters": neon_meters,
            "tables": ru.table_sizes(db),
            "recorded": {"wakes_month": month_wakes, "active_hours_month": round(month_active_min / 60, 1),
                         "estimated_cu_hours_month_at_0_25": round(month_active_min / 60 * 0.25, 2)},
        },
        "render": {
            "plan": render_plan["label"], "plan_key": render_plan_name,
            "connected": bool(render.get("ok")), "configured": render.get("configured", False),
            "error": None if render.get("ok") or not render.get("configured") else render.get("error"),
            "provider": {k: render.get(k) for k in ("memory_max_mb", "cpu_avg", "requests_24h", "bandwidth_24h_mb")} if render.get("ok") else None,
            "meters": [meter("Memory now (this process)", ru.process_now()["rss_mb"], render_plan["ram_mb"], "MB", "Bluff",
                             "Measured inside the server; Render's own figure includes a little more.")],
            "process": ru.process_now(),
            "startups_today": sum(d["startups"] for d in today), "startups_month": sum(d["startups"] for d in month),
        },
        "services": services,
        "series": {k: hist[k] for k in ("hourly", "daily", "monthly")},
        "provider_history": hist["provider_snapshots"],
        "background": {"gates": {name: {"runs": g.runs, "skipped": g.skipped} for name, g in __import__("db_quiet").GATES.items()},
                       "nba_cache": nba_data.persistence_stats()},
    }
