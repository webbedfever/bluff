"""
Resource usage for the admin Analytics "Resources" tab: what Bluff uses of each service, and how close
it is to each plan's limit.

Three kinds of numbers, never mixed up (the page labels every figure with its source):
  provider  - reported by the service itself: Neon's and Render's APIs (if a read-only API key is set),
              Brevo's account endpoint (the existing key), and quota headers services send back.
  postgres  - measured by the database itself (its size).
  bluff     - counted by Bluff: requests it served, calls it made to each service, database queries
              (people vs background), estimated database wake-ups and active time, server memory/CPU.
              These start when this code was deployed; there's no history before that.

Cost of the monitoring itself: counting is in memory (a dict update per request or outgoing call).
Saving is one small row per hour, written only while the database is awake anyway (or every 6 hours),
so it never wakes Neon by itself more than 4 times a day. Provider APIs are read at most hourly.
"""

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests
from sqlalchemy import delete, select

import db_quiet
from models import ResourceUsage, utcnow

PROC = uuid.uuid4().hex[:8]          # this server process; parts from each process are added up
STARTED = time.time()
SAVE_GAP = 300                       # at most one save every 5 minutes, even while awake
SAVE_MAX_WAIT = 6 * 3600
KEEP_HOURLY_DAYS = 35
PROVIDER_POLL = 3600

_lock = threading.Lock()
_hours = {}            # "YYYY-MM-DDTHH" -> bucket (this process)
_dirty = set()
_rate = {}             # provider -> {"at": epoch, "headers": {...}} (quota headers, as the service sent them)
_state = {"saved": 0.0, "first_unsaved": 0.0, "rolled": "", "cpu": None, "polled": 0.0}
_cache = {}            # provider fetches: name -> (epoch, result)

# Hosts -> the service they belong to.
HOSTS = [
    (r"(^|\.)espn\.com$|(^|\.)espncdn\.com$", "espn"),
    (r"^api\.prop-line\.com$", "propline"),
    (r"api-sports\.io$", "api_sports"),
    (r"(^|\.)brevo\.com$", "brevo"),
    (r"^(api|upload)\.(x|twitter)\.com$", "x"),
    (r"cognitiveservices\.azure\.com$", "azure"),
    (r"^api\.openai\.com$", "openai"),
    (r"^api\.anthropic\.com$", "anthropic"),
    (r"(^|\.)stripe\.com$", "stripe"),
    (r"fcm\.googleapis\.com$|push\.apple\.com$|push\.services\.mozilla\.com$|notify\.windows\.com$", "push"),
    (r"(^|\.)twilio\.com$", "twilio"),
    (r"(^|\.)neon\.tech$", "neon_api"),
    (r"^api\.render\.com$", "render_api"),
]
QUOTA_HEADER = re.compile(r"ratelimit|rate-limit|requests-remaining|requests-used|requests-limit|quota|x-app-limit|x-user-limit", re.I)


def service_for(host):
    host = (host or "").lower()
    for pattern, name in HOSTS:
        if re.search(pattern, host):
            return name
    return "other"


def _bucket(ts=None):
    key = time.strftime("%Y-%m-%dT%H", time.gmtime(ts or time.time()))
    b = _hours.get(key)
    if b is None:
        b = _hours[key] = {"in": {"n": 0, "err": 0, "ms": 0.0, "slow": 0, "paths": {}}, "out": {},
                           "proc": {"rss_max_mb": 0.0, "cpu_s": 0.0, "startups": 0}, "provider": {}}
    _dirty.add(key)
    if not _state["first_unsaved"]:
        _state["first_unsaved"] = time.time()
    return b


# ---------- Outgoing calls (every requests call goes through Session.request) ----------

_original_request = requests.Session.request


def _counted_request(self, method, url, *args, **kwargs):
    started = time.time()
    status, size = None, 0
    try:
        response = _original_request(self, method, url, *args, **kwargs)
    except Exception:
        _note_out(url, None, 0, time.time() - started)
        raise
    status = response.status_code
    try:
        length = response.headers.get("Content-Length")
        size = int(length) if length else (0 if kwargs.get("stream") else len(response.content or b""))
    except Exception:  # noqa: BLE001
        size = 0
    _note_out(url, status, size, time.time() - started, response.headers)
    return response


def _note_out(url, status, size, seconds, headers=None):
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    service = service_for(host)
    with _lock:
        b = _bucket()
        o = b["out"].setdefault(service, {"n": 0, "err": 0, "bytes": 0, "ms": 0.0, "s429": 0})
        o["n"] += 1
        o["bytes"] += size
        o["ms"] += seconds * 1000
        if status is None or status >= 400:
            o["err"] += 1
        if status == 429:
            o["s429"] += 1
        if headers:
            quota = {k: v for k, v in headers.items() if QUOTA_HEADER.search(k)}
            if quota:
                _rate[service] = {"at": time.time(), "headers": dict(list(quota.items())[:8])}


def install():
    if requests.Session.request is not _counted_request:
        requests.Session.request = _counted_request


# ---------- Incoming requests (db_quiet.RequestMarker calls this) ----------

_ID = re.compile(r"^(\d+|[0-9a-f]{8,}|[A-Za-z0-9_-]{20,})$")


def path_group(path):
    parts = [p for p in (path or "/").split("/") if p][:3]
    return "/" + "/".join(":id" if _ID.match(p) else p for p in parts) if parts else "/"


def note_in(path, status, seconds):
    if time.time() - _state.get("sampled", 0) >= 10:      # memory/CPU at most every 10 s, from requests too
        _state["sampled"] = time.time()
        sample()
    with _lock:
        b = _bucket()["in"]
        b["n"] += 1
        b["ms"] += seconds * 1000
        if status is None or status >= 500:
            b["err"] += 1
        if seconds > 1.0:
            b["slow"] += 1
        group = path_group(path)
        if group in b["paths"] or len(b["paths"]) < 60:
            b["paths"][group] = b["paths"].get(group, 0) + 1


# ---------- The server process (memory, CPU, restarts) ----------

def rss_mb():
    try:
        with open("/proc/self/statm") as f:
            pages = int(f.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") / 1048576
    except (OSError, ValueError, IndexError):
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return peak / (1048576 if os.uname().sysname == "Darwin" else 1024)
        except Exception:  # noqa: BLE001
            return 0.0


def sample():
    """Called every few seconds by a background loop: memory high-water mark and CPU time per hour."""
    t = os.times()
    cpu = t.user + t.system
    with _lock:
        p = _bucket()["proc"]
        p["rss_max_mb"] = round(max(p["rss_max_mb"], rss_mb()), 1)
        if _state["cpu"] is not None:
            p["cpu_s"] = round(p["cpu_s"] + max(0.0, cpu - _state["cpu"]), 2)
        _state["cpu"] = cpu


def note_startup():
    with _lock:
        _bucket()["proc"]["startups"] += 1


# ---------- Saving (only while the database is awake anyway) ----------

def _part(hour):
    with _lock:
        mine = json.loads(json.dumps(_hours.get(hour) or {}))
    db = db_quiet.hours_snapshot().get(hour)
    if db:
        mine["db"] = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in db.items()}
    return mine


def save_due(session_factory, force=False):
    now = time.time()
    with _lock:
        waiting = bool(_dirty)
        first = _state["first_unsaved"]
    if not waiting or session_factory is None:
        return 0
    if not force:
        if now - _state["saved"] < SAVE_GAP:
            return 0
        if not (db_quiet.any_recent(60) or db_quiet.user_recent() or (first and now - first >= SAVE_MAX_WAIT)):
            return 0
    with _lock:
        hours = sorted(_dirty)
    current = time.strftime("%Y-%m-%dT%H", time.gmtime(now))
    try:
        with session_factory() as db:
            for hour in hours:
                period = "h:" + hour
                row = db.get(ResourceUsage, period)
                data = json.loads(row.data) if row and row.data else {}
                parts = data.setdefault("parts", {})
                parts[PROC] = _part(hour)
                text = json.dumps(data, separators=(",", ":"))
                if row is None:
                    db.add(ResourceUsage(period=period, data=text, updated_at=utcnow()))
                else:
                    row.data, row.updated_at = text, utcnow()
            db.commit()
            _roll_up(db, now)
    except Exception as error:  # noqa: BLE001  kept in memory; retried at the next save
        print(f"Bluff: couldn't save resource usage: {error}")
        return 0
    with _lock:
        for hour in hours:
            _dirty.discard(hour)
            if hour < current and hour in _hours and hour < time.strftime("%Y-%m-%dT%H", time.gmtime(now - 3 * 3600)):
                _hours.pop(hour, None)          # saved and older than 3 hours: memory no longer needed
        _state["saved"] = now
        _state["first_unsaved"] = time.time() if _dirty else 0.0
    db_quiet.drop_hours([h for h in db_quiet.hours_snapshot()
                         if h < time.strftime("%Y-%m-%dT%H", time.gmtime(now - 3 * 3600)) and h not in _hours])
    return len(hours)


def _roll_up(db, now):
    """Hourly rows older than 35 days become one row per day (once a day)."""
    today = time.strftime("%Y-%m-%d", time.gmtime(now))
    if _state["rolled"] == today:
        return
    cutoff = "h:" + time.strftime("%Y-%m-%dT%H", time.gmtime(now - KEEP_HOURLY_DAYS * 86400))
    old = db.scalars(select(ResourceUsage).where(ResourceUsage.period.like("h:%"), ResourceUsage.period < cutoff)).all()
    days = {}
    for row in old:
        days.setdefault(row.period[2:12], []).append(total(json.loads(row.data or "{}")))
    for day, buckets in days.items():
        period = "d:" + day
        row = db.get(ResourceUsage, period)
        existing = [json.loads(row.data)] if row else []
        merged = merge(existing + buckets)
        if row is None:
            db.add(ResourceUsage(period=period, data=json.dumps(merged, separators=(",", ":"))))
        else:
            row.data = json.dumps(merged, separators=(",", ":"))
    if old:
        db.execute(delete(ResourceUsage).where(ResourceUsage.period.in_([r.period for r in old])))
    db.commit()
    _state["rolled"] = today


# ---------- Reading back ----------

def merge(buckets):
    """Add buckets up (numbers add; rss_max_mb takes the max; provider snapshots keep the latest)."""
    out = {}

    def add(dst, src):
        for k, v in (src or {}).items():
            if isinstance(v, dict):
                if k == "provider":
                    dst.setdefault(k, {}).update(v)
                else:
                    add(dst.setdefault(k, {}), v)
            elif isinstance(v, (int, float)):
                if k == "rss_max_mb":
                    dst[k] = max(dst.get(k, 0), v)
                else:
                    dst[k] = dst.get(k, 0) + v
    for b in buckets:
        add(out, b)
    return out


def total(row_data):
    parts = (row_data or {}).get("parts")
    return merge(parts.values()) if isinstance(parts, dict) else (row_data or {})


def _flat(bucket):
    bucket = bucket or {}
    inn, db, proc, out = bucket.get("in") or {}, bucket.get("db") or {}, bucket.get("proc") or {}, bucket.get("out") or {}
    return {
        "requests": inn.get("n", 0), "errors": inn.get("err", 0), "slow": inn.get("slow", 0),
        "avg_ms": round(inn.get("ms", 0) / inn["n"], 1) if inn.get("n") else None,
        "db_queries_people": db.get("request", 0), "db_queries_background": db.get("background", 0),
        "db_wakes": db.get("wakes", 0), "db_active_min": round(db.get("active_s", 0) / 60, 1),
        "rss_max_mb": proc.get("rss_max_mb") or None, "cpu_s": round(proc.get("cpu_s", 0), 1),
        "startups": proc.get("startups", 0),
        "out": {k: {"n": v.get("n", 0), "err": v.get("err", 0), "bytes": v.get("bytes", 0), "s429": v.get("s429", 0)}
                for k, v in out.items()},
    }


def history(db, now=None):
    """Hourly (48 h), daily (31 days) and monthly series, from saved rows plus what's still in memory."""
    now = now or time.time()
    rows = {r.period: json.loads(r.data or "{}") for r in db.scalars(select(ResourceUsage)).all()}
    hourly_src = {p[2:]: total(d) for p, d in rows.items() if p.startswith("h:")}
    for hour in list(_hours):                    # this process's unsaved part, added to what's saved
        saved_parts = (rows.get("h:" + hour) or {}).get("parts") or {}
        others = [v for k, v in saved_parts.items() if k != PROC]
        hourly_src[hour] = merge(others + [_part(hour)])
    daily_src = {}
    for hour, bucket in hourly_src.items():
        daily_src.setdefault(hour[:10], []).append(bucket)
    daily_src = {d: merge(bs) for d, bs in daily_src.items()}
    for p, d in rows.items():
        if p.startswith("d:"):
            daily_src[p[2:]] = merge([daily_src.get(p[2:], {}), d])
    monthly_src = {}
    for day, bucket in daily_src.items():
        monthly_src.setdefault(day[:7], []).append(bucket)

    def hours_back(n):
        out = []
        for i in range(n - 1, -1, -1):
            key = time.strftime("%Y-%m-%dT%H", time.gmtime(now - i * 3600))
            out.append({"t": key + ":00Z", **_flat(hourly_src.get(key)), "recorded": key in hourly_src})
        return out

    def days_back(n):
        out = []
        for i in range(n - 1, -1, -1):
            key = time.strftime("%Y-%m-%d", time.gmtime(now - i * 86400))
            out.append({"t": key, **_flat(daily_src.get(key)), "recorded": key in daily_src})
        return out

    months = [{"t": m, **_flat(merge(bs)), "recorded": True} for m, bs in sorted(monthly_src.items())][-12:]
    first = min(hourly_src) if hourly_src else None
    return {"hourly": hours_back(48), "daily": days_back(31), "monthly": months,
            "recorded_since": (first + ":00Z") if first else None,
            "provider_snapshots": _provider_snapshots(hourly_src)}


def _provider_snapshots(hourly_src):
    """Provider-reported numbers saved each time they were read (history starts going forward)."""
    out = {}
    for hour in sorted(hourly_src):
        for name, snap in ((hourly_src[hour] or {}).get("provider") or {}).items():
            out.setdefault(name, []).append({"t": hour + ":00Z", **snap})
    return {k: v[-24 * 31:] for k, v in out.items()}


def record_provider(name, snapshot):
    with _lock:
        _bucket()["provider"][name] = snapshot


def rate_headers():
    with _lock:
        return {k: {"at": datetime.fromtimestamp(v["at"], timezone.utc).isoformat().replace("+00:00", "Z"),
                    "headers": v["headers"]} for k, v in _rate.items()}


def process_now():
    return {"uptime_s": int(time.time() - STARTED), "rss_mb": round(rss_mb(), 1), "pid_part": PROC,
            "started_at": datetime.fromtimestamp(STARTED, timezone.utc).isoformat().replace("+00:00", "Z")}


def reset():
    """For tests."""
    with _lock:
        _hours.clear()
        _dirty.clear()
        _rate.clear()
        _cache.clear()
        _state.update(saved=0.0, first_unsaved=0.0, rolled="", cpu=None, polled=0.0)


# ---------- Provider APIs (read-only keys; optional) ----------

def _cached(name, seconds, fetch):
    hit = _cache.get(name)
    if hit and time.time() - hit[0] < seconds:
        return hit[1]
    try:
        result = fetch()
    except Exception as error:  # noqa: BLE001
        result = {"ok": False, "error": str(error)[:200]}
    _cache[name] = (time.time(), result)
    return result


def neon_project():
    """Neon's own numbers for the current billing period (GET /projects/{id}). Needs NEON_API_KEY and
    NEON_PROJECT_ID; a read-only key is enough."""
    key, project = os.getenv("NEON_API_KEY", "").strip(), os.getenv("NEON_PROJECT_ID", "").strip()
    if not key or not project:
        return {"ok": False, "configured": False}

    def fetch():
        r = requests.get(f"https://console.neon.tech/api/v2/projects/{project}",
                         headers={"Authorization": f"Bearer {key}", "Accept": "application/json"}, timeout=10)
        r.raise_for_status()
        p = r.json().get("project") or {}
        snap = {
            "ok": True, "configured": True,
            "data_transfer_bytes": p.get("data_transfer_bytes"),
            "compute_time_seconds": p.get("compute_time_seconds"),
            "active_time_seconds": p.get("active_time_seconds"),
            "written_data_bytes": p.get("written_data_bytes"),
            "storage_bytes": p.get("synthetic_storage_size"),
            "period_start": p.get("consumption_period_start"),
            "period_end": p.get("consumption_period_end"),
            "plan": p.get("plan") or (p.get("settings") or {}).get("plan"),
        }
        record_provider("neon", {k: v for k, v in snap.items() if k not in ("ok", "configured")})
        return snap
    return _cached("neon", 600, fetch)


def render_metrics():
    """Render's own metrics for the API service (last 24 hours). Needs RENDER_API_KEY and RENDER_SERVICE_ID."""
    key, service = os.getenv("RENDER_API_KEY", "").strip(), os.getenv("RENDER_SERVICE_ID", "").strip()
    if not key or not service:
        return {"ok": False, "configured": False}

    def series(kind, extra=None):
        end = int(time.time())
        params = {"resource": service, "startTime": end - 86400, "endTime": end, "resolutionSeconds": 3600, **(extra or {})}
        r = requests.get(f"https://api.render.com/v1/metrics/{kind}", params=params,
                         headers={"Authorization": f"Bearer {key}", "Accept": "application/json"}, timeout=10)
        r.raise_for_status()
        values = []
        for s in r.json() or []:
            for point in s.get("values") or []:
                try:
                    values.append(float(point.get("value")))
                except (TypeError, ValueError):
                    pass
        return values

    def fetch():
        memory = series("memory")
        cpu = series("cpu")
        reqs = series("http-requests")
        bandwidth = series("bandwidth")
        snap = {"ok": True, "configured": True,
                "memory_max_mb": round(max(memory) / 1048576, 1) if memory else None,
                "cpu_avg": round(sum(cpu) / len(cpu), 3) if cpu else None,
                "requests_24h": int(sum(reqs)) if reqs else None,
                "bandwidth_24h_mb": round(sum(bandwidth), 1) if bandwidth else None}
        record_provider("render", {k: v for k, v in snap.items() if k not in ("ok", "configured")})
        return snap
    return _cached("render", 600, fetch)


def brevo_account():
    """Brevo's remaining send credits, from the email key Bluff already has (GET /v3/account)."""
    key = os.getenv("BREVO_API_KEY", "").strip()
    if not key:
        return {"ok": False, "configured": False}

    def fetch():
        r = requests.get("https://api.brevo.com/v3/account", headers={"api-key": key, "Accept": "application/json"}, timeout=10)
        r.raise_for_status()
        plans = r.json().get("plan") or []
        snap = {"ok": True, "configured": True,
                "plans": [{"type": p.get("type"), "credits": p.get("credits"), "credits_type": p.get("creditsType")} for p in plans]}
        record_provider("brevo", {"plans": snap["plans"]})
        return snap
    return _cached("brevo", 1800, fetch)


def poll_providers():
    """Hourly, from a background loop: provider numbers build a history going forward. These are web
    calls to the providers' APIs, not database queries."""
    if time.time() - _state["polled"] < PROVIDER_POLL:
        return
    _state["polled"] = time.time()
    for fetch in (neon_project, render_metrics, brevo_account):
        try:
            fetch()
        except Exception:  # noqa: BLE001
            pass


def database_size(db):
    """Bytes used by Bluff's database, as Postgres (or SQLite) reports it."""
    from sqlalchemy import text
    bind = db.get_bind()
    if bind.dialect.name == "postgresql":
        return int(db.execute(text("select pg_database_size(current_database())")).scalar() or 0), "postgres"
    size = db.execute(text("pragma page_count")).scalar() * db.execute(text("pragma page_size")).scalar()
    return int(size or 0), "sqlite"


def table_sizes(db, limit=8):
    from sqlalchemy import text
    if db.get_bind().dialect.name != "postgresql":
        return []
    rows = db.execute(text(
        "select relname, pg_total_relation_size(relid) from pg_catalog.pg_statio_user_tables "
        "order by 2 desc limit :n"), {"n": limit}).all()
    return [{"table": r[0], "bytes": int(r[1])} for r in rows]


install()
note_startup()
