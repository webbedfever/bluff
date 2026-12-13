"""Admin Analytics: admins only (404 for everyone else), real activity only, light writes."""
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import activity
import admin_analytics
import db as db_module
from accounts import router as accounts_router
from models import AuthSession, User, UserActivityDay, UserProfile, utcnow
from rate_limit import limiter
from social import router as social_router
from tests.conftest import auth, token_from_email

PATHS = ["/api/admin/analytics/summary", "/api/admin/analytics/users"]


@pytest.fixture()
def client(db_url, outbox, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        activity.ensure_tracking_marker(db)
    limiter.reset()
    app = FastAPI()
    app.include_router(accounts_router)
    app.include_router(social_router)
    app.include_router(admin_analytics.router)
    yield TestClient(app)
    db_module.get_engine().dispose()


def member(client, outbox, name, email, verify=True):
    r = client.post("/api/auth/register", json={"email": email, "username": name, "password": "Hoops-2026!"})
    assert r.status_code == 201, r.text
    if verify:
        msg = [m for m in outbox if m.to == email and "Verify" in m.subject][-1]
        assert client.post("/api/auth/verify", json={"token": token_from_email(msg)}).status_code == 200
    return auth(r.json()["token"])


def edit(fn):
    with db_module.SessionLocal() as db:
        fn(db)
        db.commit()


def uid(username):
    with db_module.SessionLocal() as db:
        return db.scalar(select(User.id).where(User.username_key == username.lower()))


def test_only_admins_get_in(client, outbox):
    user = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    unverified_admin = member(client, outbox, "Boss", "admin@hoopsmail.com", verify=False)
    for path in PATHS:
        for headers in ({}, auth("nope"), user, unverified_admin):
            r = client.get(path, headers=headers)
            assert (r.status_code, r.json()) == (404, {"detail": "Not Found"}), path


def test_logins_are_recorded(client, outbox):
    member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    with db_module.SessionLocal() as db:
        u = db.scalar(select(User).where(User.username_key == "carlos"))
        assert u.login_count == 1 and u.last_login_at is not None            # signing up signs you in
        p = db.get(UserProfile, u.id)
        assert p is None or p.last_seen_at is None      # a sign-in isn't "online": only an open page's heartbeat is
    client.post("/api/auth/login", json={"email": "carlos", "password": "Hoops-2026!"})
    client.post("/api/auth/login", json={"email": "carlos", "password": "wrong-password-1"})
    with db_module.SessionLocal() as db:
        assert db.scalar(select(User.login_count).where(User.username_key == "carlos")) == 2   # failed ones don't count


def test_heartbeats_write_only_what_is_due(client, outbox):
    h = member(client, outbox, "Rook", "rook@hoopsmail.com", verify=False)     # unverified accounts count too
    for _ in range(5):
        assert client.post("/api/presence", headers=h).status_code == 204
    with db_module.SessionLocal() as db:
        u = uid("rook")
        day = db.scalar(select(UserActivityDay).where(UserActivityDay.user_id == u))
        assert day.minutes == 1                                               # 5 beats in a second = 1 minute
        assert db.get(UserProfile, u).last_seen_at is not None
        assert db.scalar(select(AuthSession.last_seen_at).where(AuthSession.user_id == u)) is not None
        # A minute later: one more counted minute.
        day.last_seen_at -= timedelta(seconds=61)
        db.get(UserProfile, u).last_seen_at -= timedelta(seconds=61)
        db.commit()
    client.post("/api/presence", headers=h)
    with db_module.SessionLocal() as db:
        assert db.scalar(select(UserActivityDay.minutes).where(UserActivityDay.user_id == uid("rook"))) == 2
    assert client.post("/api/presence").status_code == 401


def test_totals_and_statuses_follow_real_activity(client, outbox):
    admin = member(client, outbox, "Boss", "admin@hoopsmail.com")
    member(client, outbox, "Online", "on@hoopsmail.com")
    member(client, outbox, "Today", "today@hoopsmail.com")
    member(client, outbox, "Week", "week@hoopsmail.com")
    member(client, outbox, "Old", "old@hoopsmail.com")
    member(client, outbox, "Never", "never@hoopsmail.com", verify=False)
    now = utcnow()

    def setup(db):
        for name, ago in (("online", timedelta(seconds=30)), ("today", timedelta(hours=5)), ("week", timedelta(days=3)),
                          ("old", timedelta(days=40)), ("boss", timedelta(days=10))):
            u = db.scalar(select(User).where(User.username_key == name))
            db.merge(UserProfile(user_id=u.id, last_seen_at=now - ago))
            u.last_login_at = now - ago - timedelta(minutes=1)
        old = db.scalar(select(User).where(User.username_key == "old"))
        old.created_at = now - timedelta(days=60)
        old.last_login_at = None                                     # signed up before logins were recorded
        never = db.scalar(select(User).where(User.username_key == "never"))   # signed up before any of this was recorded
        never.last_login_at = None
        p = db.get(UserProfile, never.id)
        if p is not None:
            p.last_seen_at = None
    edit(setup)

    s = client.get("/api/admin/analytics/summary", headers=admin).json()
    assert s["accounts"] == {"registered": 6, "verified": 5, "unverified": 1, "new_24h": 5, "new_7d": 5, "new_30d": 5}
    assert s["activity"] == {"online_now": 1, "active_24h": 2, "active_7d": 3, "active_30d": 4,
                             "inactive_7d": 3, "never_recorded": 1}
    assert s["tracking_since"] and s["sessions"]["signed_in_devices"] == 6
    assert len(s["time"]["daily"]) == 14

    def page(**params):
        return client.get("/api/admin/analytics/users", params=params, headers=admin).json()

    rows = page()["users"]
    assert [r["username"] for r in rows][:5] == ["Online", "Today", "Week", "Boss", "Old"]     # latest activity first
    assert rows[-1]["username"] == "Never" and rows[-1]["last_activity_at"] is None and rows[-1]["status"] == "inactive"
    by = {r["username"]: r for r in rows}
    assert [by[n]["status"] for n in ("Online", "Today", "Week", "Old")] == ["online", "active", "recent", "inactive"]
    # "Old" has no recorded login: the one shown comes from its still-valid signed-in device, and says so.
    assert by["Old"]["last_login_source"] == "device" and by["Online"]["last_login_source"] == "recorded"

    assert {r["username"] for r in page(status="active")["users"]} == {"Online", "Today"}
    assert {r["username"] for r in page(status="recent")["users"]} == {"Week"}
    assert {r["username"] for r in page(status="inactive")["users"]} == {"Old", "Boss", "Never"}
    assert {r["username"] for r in page(status="online")["users"]} == {"Online"}
    assert [r["username"] for r in page(q="TODAY@")["users"]] == ["Today"]                     # email search
    assert page(q="%")["total"] == 0                                                            # wildcards are literal
    assert [r["username"] for r in page(sort="registered", dir="asc")["users"]][0] == "Old"
    p = page(per_page=5, page=2)
    assert (p["total"], p["pages"], len(p["users"])) == (6, 2, 1)


def test_status_rule():
    now = utcnow()
    assert activity.status_for(None, now) == "inactive"
    assert activity.status_for(now - timedelta(seconds=149), now, last_heartbeat=now - timedelta(seconds=149)) == "online"
    assert activity.status_for(now - timedelta(seconds=10), now) == "active"           # a sign-in alone: not "online"
    assert activity.last_activity(now - timedelta(days=3), now - timedelta(hours=1)) == now - timedelta(hours=1)
    assert activity.status_for(now - timedelta(minutes=5), now) == "active"
    assert activity.status_for(now - timedelta(days=2), now) == "recent"
    assert activity.status_for(now - timedelta(days=8), now) == "inactive"
