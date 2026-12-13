"""Letting Neon sleep, and measuring it: query origins, background gates, the draft clock, the NBA cache
(compressed, read on demand, saved in batches), resource usage history and the admin Resources page."""
import json
import time
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select

import admin_analytics
import db as db_module
import db_quiet
import groups
import nba_data
import resource_usage
from accounts import router as accounts_router
from models import Draft, Group, NbaCacheEntry, ResourceUsage, utcnow
from rate_limit import limiter
from tests.conftest import auth, token_from_email


@pytest.fixture(autouse=True)
def clean():
    db_quiet.reset()
    resource_usage.reset()
    nba_data.reset()
    yield
    nba_data._session_factory = None
    db_quiet.reset()
    resource_usage.reset()


@pytest.fixture
def engine(db_url):
    db_module.init_db(db_url)
    yield db_module.get_engine()
    db_module.get_engine().dispose()


@pytest.fixture
def statements(engine):
    seen = []

    def grab(_conn, _cursor, statement, *_a):
        seen.append(" ".join(statement.split()).lower())
    event.listen(engine, "before_cursor_execute", grab)
    yield seen
    event.remove(engine, "before_cursor_execute", grab)


# ---------- Who used the database ----------

def test_queries_are_counted_by_origin(engine, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    app = FastAPI()
    app.add_middleware(db_quiet.RequestMarker)
    app.include_router(accounts_router)
    with db_module.SessionLocal() as db:          # background (no request)
        db.execute(select(NbaCacheEntry)).all()
    assert not db_quiet.user_recent()
    TestClient(app).post("/api/auth/login", json={"email": "nobody", "password": "x"})
    hour = list(db_quiet.hours_snapshot().values())[-1]
    assert hour["background"] >= 1 and hour["request"] >= 1 and db_quiet.user_recent()
    assert sum(b["in"]["n"] for b in resource_usage._hours.values()) == 1     # the request itself was counted


def test_wakes_and_awake_time_are_estimated_from_gaps(monkeypatch):
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(db_quiet.time, "time", lambda: clock["t"])
    db_quiet.on_query()                    # first query: a wake
    clock["t"] += 60
    db_quiet.on_query()                    # 1 minute later: still awake
    clock["t"] += 400
    db_quiet.on_query()                    # after 6+ quiet minutes Neon had suspended: another wake
    hour = list(db_quiet.hours_snapshot().values())
    assert sum(h["wakes"] for h in hour) == 2 and round(sum(h["active_s"] for h in hour)) == 60


def test_gate_runs_with_a_reason_people_or_the_hourly_catch_up(monkeypatch):
    clock = {"t": 50_000.0}
    monkeypatch.setattr(db_quiet.time, "time", lambda: clock["t"])
    g = db_quiet.Gate("x", min_gap=30, catch_up=3600)
    assert g.due()                         # never ran: the catch-up is due at once
    g.ran()
    clock["t"] += 40
    assert not g.due()                     # quiet: skip
    assert g.due(reason=True)              # a live game, an active draft...
    g.ran()
    clock["t"] += 10
    assert not g.due(reason=True)          # but never faster than its pace
    db_quiet._state["user_db"] = clock["t"]
    clock["t"] += 31
    assert g.due()                         # people are using the site: the database is awake anyway
    g.ran()
    db_quiet._state["user_db"] = 0
    clock["t"] += 3599
    assert not g.due()
    clock["t"] += 2
    assert g.due()                         # hourly catch-up


def test_game_signals():
    live, just = db_quiet.game_signals([{"id": "1", "status_state": "in_progress"}])
    assert live and not just
    assert db_quiet.game_signals([{"id": "2", "status_state": "final"}]) == (False, True)
    db_quiet._final_seen["2"] -= 21 * 60
    assert db_quiet.game_signals([{"id": "2", "status_state": "final"}, {"id": "3", "status_state": "pre"}]) == (False, False)


# ---------- The draft clock only asks when a draft could be due ----------

def test_draft_clock_sleeps_without_drafts_and_wakes_for_one(engine, statements, monkeypatch):
    groups._clock.update(next=0.0, checked=0.0, watch_until=0.0)
    groups.advance_due_drafts(db_module.SessionLocal, gated=True)
    assert groups._clock["next"] == float("inf")
    statements.clear()
    for _ in range(5):
        assert groups.advance_due_drafts(db_module.SessionLocal, gated=True) == []
    assert statements == []                                  # nothing active: no queries at all
    # A draft starts (as the start endpoint does): the clock looks again right away.
    from models import User
    with db_module.SessionLocal() as db:
        user = User(email="d@hoopsmail.com", username="D", username_key="d", password_hash="x")
        db.add(user)
        db.flush()
        group = Group(name="Hoopers", code="ABCD-1234", owner_id=user.id)
        db.add(group)
        db.flush()
        now = utcnow()
        db.add(Draft(group_id=group.id, espn_game_id="401", home_abbr="LAL", away_abbr="PHX", home_name="L", away_name="P",
                     game_start=now + timedelta(hours=2), rounds=1, order_json="[]", current_pick=1,
                     turn_deadline=now + timedelta(seconds=60), status="active", started_by=user.id))
        groups.wake_draft_clock()          # the start endpoint wakes the clock before its commit
        db.commit()
    groups.advance_due_drafts(db_module.SessionLocal, gated=True)
    assert groups._clock["next"] <= time.time() + 1.5        # just woken: keeps looking for 10 s
    groups._clock.update(watch_until=0, next=0)                # ten seconds later...
    groups.advance_due_drafts(db_module.SessionLocal, gated=True)
    assert 50 < groups._clock["next"] - time.time() <= 61     # then sleeps until the turn's deadline
    statements.clear()
    groups.advance_due_drafts(db_module.SessionLocal, gated=True)
    assert statements == []


def test_draft_clock_ungated_is_unchanged(engine):
    groups._clock.update(next=float("inf"))
    assert groups.advance_due_drafts(db_module.SessionLocal) == []   # tests and callers without the gate still query


# ---------- The NBA cache: compressed, read on demand, saved in batches ----------

def test_cache_is_compressed_saved_in_batches_and_never_read_before_writing(engine, statements):
    nba_data.configure(session_factory=db_module.SessionLocal)
    nba_data.put("teams", [{"abbr": "LAL"}] * 50)
    nba_data.put("league:2025", {"players": {str(i): {"pts": i} for i in range(300)}})
    nba_data.put("game:401", {"plays": ["Jump ball"] * 200})
    assert statements == []                                   # nothing written yet
    assert nba_data.flush(force=True) == 3
    assert not any(s.startswith("select") and "nba_cache.data" in s for s in statements)   # no read-back
    with db_module.SessionLocal() as db:
        rows = {r.key: r.data for r in db.scalars(select(NbaCacheEntry))}
    assert all(v.startswith("z1:") for v in rows.values())
    raw = len(json.dumps({"players": {str(i): {"pts": i} for i in range(300)}}, separators=(",", ":")))
    assert len(rows["league:2025"]) < raw / 2
    # Updating an existing row: an UPDATE, still no read.
    statements.clear()
    nba_data.put("teams", [{"abbr": "BOS"}])
    nba_data.flush(force=True)
    assert any(s.startswith("update nba_cache") for s in statements) and not any("nba_cache.data" in s and s.startswith("select") for s in statements)


def test_start_reads_small_rows_and_big_ones_only_when_needed(engine, statements):
    nba_data.configure(session_factory=db_module.SessionLocal)
    for key in ("teams", "news", "league:2024", "league:2025", "game:401", "gamelog:1:2025"):
        nba_data.put(key, {"k": key, "pad": "x" * 2000})
    nba_data.flush(force=True)
    nba_data.reset()
    statements.clear()
    assert nba_data.load_from_db(db_module.SessionLocal) == 6
    st = nba_data.persistence_stats()
    assert st["in_memory"] == 2 and st["on_demand"] == 4
    assert nba_data.has("league:2024") and nba_data.age("league:2024") is not None   # known, not read
    statements.clear()
    assert nba_data.get("league:2024")["k"] == "league:2024"                          # read now, one row
    assert len([s for s in statements if s.startswith("select")]) == 1
    statements.clear()
    nba_data.get("league:2024")
    assert statements == []                                                           # then from memory


def test_old_plain_rows_are_read_and_saved_back_compressed(engine):
    with db_module.SessionLocal() as db:
        db.add(NbaCacheEntry(key="teams", data=json.dumps([{"abbr": "MEM"}]), fetched_at=utcnow()))
        db.add(NbaCacheEntry(key="league:2020", data=json.dumps({"old": True}), fetched_at=utcnow()))
        db.commit()
    nba_data.load_from_db(db_module.SessionLocal)
    assert nba_data.teams() == [{"abbr": "MEM"}] and nba_data.get("league:2020") == {"old": True}
    nba_data.flush(force=True)
    with db_module.SessionLocal() as db:
        assert all(r.data.startswith("z1:") for r in db.scalars(select(NbaCacheEntry)))


def test_saves_wait_for_an_awake_database(engine, monkeypatch):
    nba_data.configure(session_factory=db_module.SessionLocal)
    db_quiet.reset()
    nba_data.put("teams", [1])
    monkeypatch.setattr(db_quiet, "any_recent", lambda within=60: False)
    monkeypatch.setattr(db_quiet, "user_recent", lambda within=240: False)
    assert nba_data.flush() == 0                              # asleep and only one waiting: wait
    monkeypatch.setattr(db_quiet, "user_recent", lambda within=240: True)
    assert nba_data.flush() == 1                              # awake anyway: save now


def test_prune_deletes_at_the_next_save(engine):
    nba_data.configure(session_factory=db_module.SessionLocal)
    for i in range(4):
        nba_data.put(f"game:{i}", {"i": i}, at=1000 + i)
    nba_data.flush(force=True)
    nba_data.prune("game:", 2)
    assert not nba_data.has("game:0") and nba_data.has("game:3")
    nba_data.flush(force=True)
    with db_module.SessionLocal() as db:
        assert sorted(r.key for r in db.scalars(select(NbaCacheEntry))) == ["game:2", "game:3"]


# ---------- Resource usage ----------

def test_outgoing_calls_are_counted_by_service_with_quota_headers():
    resource_usage._note_out("https://site.api.espn.com/apis/x", 200, 1200, 0.1)
    resource_usage._note_out("https://api.prop-line.com/v1/odds", 200, 900, 0.2, {"X-Requests-Remaining": "988", "Content-Type": "json"})
    resource_usage._note_out("https://api.prop-line.com/v1/odds", 429, 0, 0.2)
    out = list(resource_usage._hours.values())[-1]["out"]
    assert out["espn"]["n"] == 1 and out["propline"] == {"n": 2, "err": 1, "bytes": 900, "ms": pytest.approx(400), "s429": 1}
    assert resource_usage.rate_headers()["propline"]["headers"] == {"X-Requests-Remaining": "988"}


def test_requests_library_calls_go_through_the_counter(monkeypatch):
    import requests
    assert requests.Session.request is resource_usage._counted_request


def test_usage_is_saved_only_while_awake_and_parts_add_up(engine, monkeypatch):
    resource_usage.note_in("/api/games", 200, 0.05)
    monkeypatch.setattr(db_quiet, "any_recent", lambda within=60: False)
    monkeypatch.setattr(db_quiet, "user_recent", lambda within=240: False)
    assert resource_usage.save_due(db_module.SessionLocal) == 0
    monkeypatch.setattr(db_quiet, "user_recent", lambda within=240: True)
    assert resource_usage.save_due(db_module.SessionLocal) == 1
    # Another server process (a restart in the same hour) adds its own part.
    hour = sorted(resource_usage._hours)[-1]
    with db_module.SessionLocal() as db:
        row = db.get(ResourceUsage, "h:" + hour)
        data = json.loads(row.data)
        data["parts"]["other"] = {"in": {"n": 5, "err": 0, "ms": 10, "slow": 0, "paths": {}}}
        row.data = json.dumps(data)
        db.commit()
        hist = resource_usage.history(db)
    assert hist["hourly"][-1]["requests"] == 6 and hist["hourly"][-1]["recorded"]
    assert hist["hourly"][0]["recorded"] is False                    # 47 hours ago: before tracking, not zero


def test_old_hours_roll_up_into_days(engine):
    with db_module.SessionLocal() as db:
        old = time.time() - 40 * 86400
        for h in range(3):
            key = time.strftime("%Y-%m-%dT%H", time.gmtime(old + h * 3600))
            db.add(ResourceUsage(period="h:" + key, data=json.dumps({"parts": {"p": {"in": {"n": 2}}}})))
        db.commit()
        resource_usage._roll_up(db, time.time())
        periods = [r.period for r in db.scalars(select(ResourceUsage))]
        assert all(p.startswith("d:") for p in periods) and len(periods) in (1, 2)
        assert sum(json.loads(r.data)["in"]["n"] for r in db.scalars(select(ResourceUsage))) == 6


# ---------- The admin Resources page ----------

@pytest.fixture
def client(db_url, outbox, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    for name in ("NEON_API_KEY", "NEON_PROJECT_ID", "RENDER_API_KEY", "RENDER_SERVICE_ID", "BREVO_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    db_module.init_db(db_url)
    limiter.reset()
    app = FastAPI()
    app.add_middleware(db_quiet.RequestMarker)
    app.include_router(accounts_router)
    app.include_router(admin_analytics.router)
    yield TestClient(app)
    db_module.get_engine().dispose()


def member(client, outbox, name, email):
    r = client.post("/api/auth/register", json={"email": email, "username": name, "password": "Hoops-2026!"})
    msg = [m for m in outbox if m.to == email and "Verify" in m.subject][-1]
    client.post("/api/auth/verify", json={"token": token_from_email(msg)})
    return auth(r.json()["token"])


def test_resources_are_admin_only(client, outbox):
    user = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    for headers in ({}, auth("nope"), user):
        r = client.get("/api/admin/analytics/resources", headers=headers)
        assert (r.status_code, r.json()) == (404, {"detail": "Not Found"})


def test_resources_show_sources_limits_and_never_call_unconfigured_providers(client, outbox, monkeypatch):
    calls = []
    monkeypatch.setattr(resource_usage, "_original_request", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("no web calls")))
    boss = member(client, outbox, "Boss", "admin@hoopsmail.com")
    resource_usage._note_out("https://site.api.espn.com/x", 200, 10, 0.01)
    d = client.get("/api/admin/analytics/resources", headers=boss).json()
    assert calls == []
    assert d["neon"]["plan"] == "Neon Free" and d["neon"]["configured"] is False
    size = d["neon"]["meters"][0]
    assert size["label"] == "Database size" and size["limit"] == 1024 ** 3 and size["used"] > 0
    assert size["remaining"] == size["limit"] - size["used"] and size["source"] in ("SQLite (local)", "Postgres")
    assert d["render"]["meters"][0]["limit"] == 512 and d["render"]["meters"][0]["source"] == "Bluff"
    espn = next(s for s in d["services"] if s["id"] == "espn")
    propline = next(s for s in d["services"] if s["id"] == "propline")
    assert espn["calls_today"] == 1 and espn["configured"] is True
    assert propline["meter"]["limit"] == 1000 and propline["meter"]["source"] == "Bluff"
    assert len(d["series"]["hourly"]) == 48 and len(d["series"]["daily"]) == 31
    assert d["series"]["hourly"][-1]["recorded"] and d["series"]["hourly"][-1]["out"]["espn"]["n"] == 1


def test_neon_api_figures_are_labeled_as_neons(client, outbox, monkeypatch):
    monkeypatch.setenv("NEON_API_KEY", "test-key")
    monkeypatch.setenv("NEON_PROJECT_ID", "snowy-pond-1")

    class R:
        status_code = 200
        headers = {}
        content = b"{}"

        def raise_for_status(self):
            pass

        def json(self):
            return {"project": {"data_transfer_bytes": 4_650_000_000, "compute_time_seconds": 150_000,
                                "synthetic_storage_size": 48_000_000, "consumption_period_start": "2026-12-05T00:00:00Z"}}
    monkeypatch.setattr(resource_usage.requests, "get", lambda *a, **k: R())
    boss = member(client, outbox, "Boss", "admin@hoopsmail.com")
    d = client.get("/api/admin/analytics/resources", headers=boss).json()
    transfer = next(m for m in d["neon"]["meters"] if m["label"].startswith("Network transfer"))
    assert transfer["source"] == "Neon API" and transfer["pct"] == pytest.approx(86.6, abs=0.1)
    compute = next(m for m in d["neon"]["meters"] if m["label"].startswith("Compute"))
    assert compute["used"] == pytest.approx(41.67, abs=0.01) and compute["limit"] == 100
