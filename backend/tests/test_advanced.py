"""Advanced stats: admins only, enforced by the API (404 for everyone else), and real game analytics."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import advanced
import db as db_module
from accounts import router as accounts_router
from rate_limit import limiter
from tests.conftest import auth, token_from_email
from tests.test_nba_analytics import first_half

PATHS = ["/api/advanced/preview/client.js", "/api/advanced/preview/client.css", "/api/advanced/games/401909452"]


@pytest.fixture()
def client(db_url, outbox, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    monkeypatch.setattr(advanced.nba_data, "game_data_for", lambda gid: first_half() if gid == "401909452" else None)
    db_module.init_db(db_url)
    limiter.reset()
    app = FastAPI()
    app.include_router(accounts_router)
    app.include_router(advanced.router)
    yield TestClient(app)
    db_module.get_engine().dispose()


def member(client, outbox, name, email, verify=True):
    r = client.post("/api/auth/register", json={"email": email, "username": name, "password": "Hoops-2026!"})
    assert r.status_code == 201, r.text
    if verify:
        msg = [m for m in outbox if m.to == email and "Verify" in m.subject][-1]
        assert client.post("/api/auth/verify", json={"token": token_from_email(msg)}).status_code == 200
    return auth(r.json()["token"])


def test_everyone_but_admins_gets_404(client, outbox):
    user = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    unverified_admin = member(client, outbox, "Boss", "admin@hoopsmail.com", verify=False)
    for path in PATHS:
        for headers in ({}, auth("nope"), user, unverified_admin):
            r = client.get(path, headers=headers)
            assert (r.status_code, r.json()) == (404, {"detail": "Not Found"}), path


def test_admin_gets_the_preview_and_real_analytics(client, outbox):
    h = member(client, outbox, "Boss", "admin@hoopsmail.com")
    js = client.get("/api/advanced/preview/client.js", headers=h)
    assert js.status_code == 200 and "BluffAdvancedPreview" in js.text and "/api/advanced/players/" in js.text and "Sample data" not in js.text
    assert js.headers["cache-control"] == "private, no-store"
    assert client.get("/api/advanced/preview/client.css", headers=h).status_code == 200
    d = client.get("/api/advanced/games/401909452", headers=h).json()
    assert d["on_off"]["coverage"] == 1.0
    assert set(d) >= {"box_score_check", "on_off", "clutch", "lineups", "shots"}
    assert client.get("/api/advanced/games/123", headers=h).status_code == 409
    assert client.get("/api/advanced/games/abc", headers=h).status_code == 404
