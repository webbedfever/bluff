"""NBA 2K Matchups: the permanent unlock through the Promo code box, enforced on the server."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import db as db_module
import matchmaking
import matchups
import promos
from accounts import router as accounts_router
from models import PromoCode, UserEntitlement
from rate_limit import limiter
from tests.conftest import auth, register, token_from_email

CODE = "QXZT-4821"            # the tests' own code; the real one is only in the server settings


@pytest.fixture()
def client(db_url, outbox, monkeypatch):
    monkeypatch.setenv("MATCHUPS_UNLOCK_CODE", CODE)
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    db_module.init_db(db_url)
    limiter.reset()
    app = FastAPI()
    for r in (accounts_router, promos.router, matchups.router):
        app.include_router(r)
    yield TestClient(app)
    db_module.get_engine().dispose()


def member(client, outbox, name, email=None):
    email = email or f"{name.lower()}@hoopsmail.com"
    r = client.post("/api/auth/register", json={"email": email, "username": name, "password": "Hoops-2026!"})
    assert r.status_code == 201, r.text
    msg = [m for m in outbox if m.to == email and "Verify" in m.subject][-1]
    assert client.post("/api/auth/verify", json={"token": token_from_email(msg)}).status_code == 200
    return auth(r.json()["token"])


def redeem(client, h, code):
    return client.post("/api/promos/redeem", json={"code": code}, headers=h)


def test_locked_accounts_are_refused_by_the_server(client, outbox):
    h = member(client, outbox, "Carlos")
    assert client.get("/api/matchups/teams", headers=h).status_code == 403
    assert client.post("/api/matchups/roll", json={}, headers=h).status_code == 403
    assert client.get("/api/matchups/teams").status_code == 401
    assert client.get("/api/auth/me", headers=h).json()["features"] == []


def test_unlock_code_unlocks_for_good_on_every_session(client, outbox):
    h = member(client, outbox, "Carlos")
    r = redeem(client, h, CODE.lower())                                   # any case, like promo codes
    assert r.status_code == 200 and "unlocked" in r.json()["message"] and r.json()["feature"] == "2k_matchups"
    assert client.get("/api/auth/me", headers=h).json()["features"] == ["2k_matchups"]
    # Log out, log back in (a new session, another device): still unlocked, no code needed.
    client.post("/api/auth/logout", headers=h)
    h2 = auth(client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"}).json()["token"])
    assert client.get("/api/auth/me", headers=h2).json()["features"] == ["2k_matchups"]
    assert client.get("/api/matchups/teams", headers=h2).status_code == 200
    again = redeem(client, h2, CODE)
    assert again.status_code == 200 and "already unlocked" in again.json()["message"]
    with db_module.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(UserEntitlement)) == 1


def test_the_unlock_is_per_account(client, outbox):
    a, b = member(client, outbox, "Carlos"), member(client, outbox, "Caleb")
    redeem(client, a, CODE)
    assert client.get("/api/matchups/teams", headers=a).status_code == 200
    assert client.get("/api/matchups/teams", headers=b).status_code == 403


def test_normal_promo_codes_still_work_and_wrong_codes_unlock_nothing(client, outbox):
    boss = member(client, outbox, "Admin", "admin@hoopsmail.com")
    h = member(client, outbox, "Carlos")
    r = client.post("/api/admin/promos", json={"code": "XMAS-2026", "reward_kind": "credits", "reward_value": 250}, headers=boss)
    assert r.status_code == 201
    before = client.get("/api/auth/me", headers=h).json()["balance"]
    assert redeem(client, h, "XMAS-2026").json()["balance"] == before + 250
    assert redeem(client, h, "QXZT-4822").status_code == 400                       # one digit off: nothing
    assert client.get("/api/auth/me", headers=h).json()["features"] == []
    # Admins can't make a promo code that collides with the unlock code.
    assert client.post("/api/admin/promos", json={"code": CODE, "reward_kind": "credits", "reward_value": 5}, headers=boss).status_code == 409


def test_without_the_server_setting_nothing_unlocks(client, outbox, monkeypatch):
    monkeypatch.delenv("MATCHUPS_UNLOCK_CODE")
    h = member(client, outbox, "Carlos")
    assert redeem(client, h, CODE).status_code == 400
    assert client.get("/api/matchups/teams", headers=h).status_code == 403


def test_the_code_is_not_in_any_response(client, outbox):
    h = member(client, outbox, "Carlos")
    redeem(client, h, CODE)
    for path in ("/api/auth/me", "/api/matchups/teams", "/api/promos/mine"):
        assert CODE not in client.get(path, headers=h).text


def test_teams_keep_their_ids_and_tiers(client, outbox):
    h = member(client, outbox, "Carlos")
    redeem(client, h, CODE)
    teams = client.get("/api/matchups/teams", headers=h).json()["teams"]
    assert len(teams) == 30 and sorted(t["id"] for t in teams) == list(range(1, 31))
    by_id = {t["id"]: t for t in teams}
    for name, data in matchmaking.teams.items():
        assert by_id[data["id"]]["tier"] == data["tier"]
    assert by_id[6]["name"] == "Portland Trail Blazers" and by_id[6]["slug"] == "portland-trail-blazers"
    assert all(t["color"].startswith("#") for t in teams)


def test_roll_follows_the_tier_rule(client, outbox):
    h = member(client, outbox, "Carlos")
    redeem(client, h, CODE)
    for _ in range(40):
        a, b = client.post("/api/matchups/roll", json={"balanced": True}, headers=h).json()["teams"]
        assert a["id"] != b["id"] and a["tier"] == b["tier"]
    seen_mixed = False
    for _ in range(60):
        a, b = client.post("/api/matchups/roll", json={"balanced": False}, headers=h).json()["teams"]
        assert a["id"] != b["id"]
        seen_mixed |= a["tier"] != b["tier"]
    assert seen_mixed
