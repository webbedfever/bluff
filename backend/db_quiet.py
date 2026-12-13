"""
Let the database sleep when Bluff has nothing to do.

Neon (Bluff's Postgres) suspends its compute after 5 minutes without a query, and the Free plan has
100 CU-hours a month. Background loops that asked the database something every 1-30 seconds kept it
awake around the clock (about 6 CU-hours a day), even at 5 a.m. with no one on the site and no games.

This module answers two questions for the background loops, from memory only (it never queries):
  * Has a person's request used the database in the last few minutes? Then the database is awake anyway
    and background work can run at its normal pace for free.
  * Is anything happening that needs the database now? (a live game, a game that just ended, an active
    draft, new news...) The loops check that themselves; see main.py.
Otherwise a loop waits for its hourly catch-up, and all loops share the same hour, so the database
wakes about once an hour for a few minutes instead of never sleeping.

It also counts queries per hour by origin (people vs background) for the admin Resources page. Those
counts live in memory and are saved only while the database is already awake (see resource_usage.py).
"""

import contextvars
import threading
import time

IDLE_SECONDS = 300          # Neon suspends after 5 minutes without a query
USER_RECENT_SECONDS = 240   # a person's request touched the database within this window: it's awake
CATCH_UP_SECONDS = 3600     # quiet loops still run once an hour

_in_request = contextvars.ContextVar("bluff_in_request", default=False)
_lock = threading.Lock()
_state = {"user_db": 0.0, "any_db": 0.0, "wakes": 0, "started": time.time()}
_hours = {}                 # "YYYY-MM-DDTHH" (UTC) -> {"request": n, "background": n, "wakes": n, "active_s": s}


def _hour_key(ts):
    return time.strftime("%Y-%m-%dT%H", time.gmtime(ts))


def on_query():
    """Called before every SQL statement (db.py hooks it into the engine)."""

    now = time.time()
    origin = "request" if _in_request.get() else "background"
    with _lock:
        previous = _state["any_db"]
        bucket = _hours.setdefault(_hour_key(now), {"request": 0, "background": 0, "wakes": 0, "active_s": 0.0})
        bucket[origin] += 1
        if previous and now - previous <= IDLE_SECONDS:
            bucket["active_s"] += now - previous            # still awake: count the time since the last query
        else:
            bucket["wakes"] += 1                             # more than 5 minutes idle: Neon had (probably) suspended
            _state["wakes"] += 1
        _state["any_db"] = now
        if origin == "request":
            _state["user_db"] = now
        if len(_hours) > 72:                                 # memory: keep three days; older hours are saved or dropped
            for key in sorted(_hours)[:-72]:
                _hours.pop(key, None)


def user_recent(within=USER_RECENT_SECONDS):
    return time.time() - _state["user_db"] < within


def any_recent(within=60):
    return time.time() - _state["any_db"] < within


def last_query_at():
    return _state["any_db"] or None


def hours_snapshot():
    with _lock:
        return {k: dict(v) for k, v in _hours.items()}


def drop_hours(keys):
    with _lock:
        for key in keys:
            _hours.pop(key, None)


class Gate:
    """Decides when a background loop may use the database.

    due(reason) is True when the loop should run now: there's a reason (live game, active draft...),
    or a person used the database recently, or the hourly catch-up is due. min_gap keeps the loop's
    normal pace even when it may run."""

    def __init__(self, name, min_gap, catch_up=CATCH_UP_SECONDS):
        self.name, self.min_gap, self.catch_up = name, min_gap, catch_up
        self.last = 0.0
        self.skipped = 0
        self.runs = 0

    def due(self, reason=False, now=None):
        now = now or time.time()
        if now - self.last < self.min_gap:
            return False
        if reason or user_recent() or now - self.last >= self.catch_up:
            return True
        # Ride along with a database that's awake anyway (another loop's catch-up, a person's request).
        if any_recent(60) and now - self.last >= self.catch_up / 2:
            return True
        self.skipped += 1
        return False

    def ran(self, now=None):
        self.last = now or time.time()
        self.runs += 1


GATES = {}


def gate(name, min_gap, catch_up=CATCH_UP_SECONDS):
    if name not in GATES:
        GATES[name] = Gate(name, min_gap, catch_up)
    return GATES[name]


class RequestMarker:
    """Pure ASGI middleware: marks database use inside HTTP/WebSocket requests as a person's."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        token = _in_request.set(True)
        started, seen = time.time(), {"status": None}

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                seen["status"] = message.get("status")
            await send(message)

        try:
            return await self.app(scope, receive, send_wrapper)
        finally:
            _in_request.reset(token)
            if scope.get("type") == "http":
                try:
                    import resource_usage
                    resource_usage.note_in(scope.get("path"), seen["status"], time.time() - started)
                except Exception:  # noqa: BLE001  counting never breaks a request
                    pass


# ---------- Game timing, from the in-memory scoreboard (no queries) ----------

_final_seen = {}            # espn game id -> epoch first seen final in this process


def game_signals(games, recent_final_seconds=20 * 60, now=None):
    """(live, just_final): a game is in progress; a game went final in the last 20 minutes."""

    now = now or time.time()
    live = just_final = False
    for game in games or []:
        state = str(game.get("status_state") or "")
        if state == "in_progress":
            live = True
        elif state == "final":
            gid = str(game.get("id"))
            first = _final_seen.setdefault(gid, now)
            if now - first < recent_final_seconds:
                just_final = True
    if len(_final_seen) > 400:
        for gid in sorted(_final_seen, key=_final_seen.get)[:-200]:
            _final_seen.pop(gid, None)
    return live, just_final


def reset():
    """For tests."""
    with _lock:
        _state.update(user_db=0.0, any_db=0.0, wakes=0)
        _hours.clear()
    GATES.clear()
    _final_seen.clear()
