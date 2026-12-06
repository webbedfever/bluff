"""
Predictions placed before slips existed still settle (placing new ones is in test_slips).
Uses the same fake games and lines as test_groups (no ESPN or PropLine calls).
"""

from datetime import timedelta

import credits
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
import game_data
import settlement
from accounts import router as accounts_router
from groups import router as groups_router
from models import GameFinal, SoloBet, utcnow
from predictions import router as predictions_router
from rate_limit import limiter
from tests.conftest import auth, register
from tests.test_groups import GAME_ID, FakeData, final_summary, user


@pytest.fixture()
def fake():
    data = FakeData()
    data.start = utcnow() + timedelta(hours=2)
    game_data.configure(games=data.games, props=data.props, summary=lambda _gid: data.summary)
    yield data
    game_data.configure(games=lambda: [], props=lambda: [], summary=lambda _gid: None)


@pytest.fixture()
def app(db_url, outbox, monkeypatch, fake):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    monkeypatch.setenv("FRONTEND_URL", "https://bluff-e0dp.onrender.com")
    db_module.init_db(db_url)
    limiter.reset()
    test_app = FastAPI()
    test_app.include_router(accounts_router)
    test_app.include_router(groups_router)
    test_app.include_router(predictions_router)
    yield test_app
    db_module.get_engine().dispose()


@pytest.fixture()
def client(app):
    return TestClient(app)


def bet(**values):
    body = {"espn_game_id": GAME_ID, "wager": 100}
    body.update(values)
    return body


def balance(client, headers):
    return client.get("/api/auth/me", headers=headers).json()["balance"]


def place(client, headers, *bets):
    """Predictions placed before slips existed (written straight to the old table)."""
    import groups
    from types import SimpleNamespace
    me = client.get("/api/auth/me", headers=headers).json()
    ctx = SimpleNamespace(espn_game_id=GAME_ID, home_abbr="SAS", away_abbr="SAC", home_name="Spurs", away_name="Kings")
    with db_module.SessionLocal() as s:
        for b in bets:
            body = SimpleNamespace(kind=b["kind"], player_id=b.get("player_id"), market=b.get("market"), side=b.get("side"),
                                   team_abbr=b.get("team_abbr"), expected_line=None, expected_odds=None)
            r = groups.resolve_pick(ctx, body)
            row = SoloBet(user_id=me["id"], kind=r["kind"], espn_game_id=GAME_ID, home_abbr="SAS", away_abbr="SAC",
                          home_name="Spurs", away_name="Kings", outcome_key=r["outcome_key"], player_id=r["player_id"],
                          player_name=r["player_name"], espn_athlete_id=r["espn_athlete_id"], team_abbr=r["team_abbr"],
                          market=r["market"], side=r["side"], line=r["line"], odds=r["odds"], wager=b["wager"],
                          status="pending", game_start=utcnow())
            s.add(row)
            s.flush()
            credits.apply_credit(s, me["id"], -b["wager"], "wager", "legacy", f"solo-wager:{row.id}")
        s.commit()
    return SimpleNamespace(status_code=201)


def test_settlement_pays_solo_bets_once_and_notifies(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    plan = [
        bet(kind="prop", player_id="wemby", market="player_rebounds", side="over", wager=50),     # 12 > 10.5 at -115: +43
        bet(kind="prop", player_id="wemby", market="player_points", side="over", wager=50),       # 20 < 24.5: lost
        bet(kind="prop", player_id="sabonis", market="player_rebounds", side="over", wager=50),   # 12 = 12.0: push
        bet(kind="prop", player_id="fox", market="player_assists", side="over", wager=50),        # DNP: void
        bet(kind="moneyline", team_abbr="SAS", wager=50),                                         # -1000: +5
    ]
    assert place(client, me, *plan).status_code == 201
    before = balance(client, me)
    fake.summary = final_summary(118, 104, {
        "5104157": ["34", "20", "12", "3", "1", "4"],
        "3155942": ["36", "18", "12", "9", "1", "0"],
        "4066259": [],
    })
    with db_module.SessionLocal() as s:
        s.query(SoloBet).update({SoloBet.game_start: utcnow() - timedelta(hours=3)})
        s.commit()
    assert settlement.settle_due(db_module.SessionLocal) == 0      # final just seen: waits 90 seconds
    with db_module.SessionLocal() as s:
        s.query(GameFinal).update({GameFinal.first_final_at: utcnow() - timedelta(seconds=95)})
        s.commit()
    assert settlement.settle_due(db_module.SessionLocal) == 5
    assert settlement.settle_due(db_module.SessionLocal) == 0
    expected = (50 + 43) + 0 + 50 + 50 + (50 + 5)
    assert balance(client, me) == before + expected
    statuses = sorted(b["status"] for b in client.get("/api/predictions", headers=me).json()["settled"])
    assert statuses == ["lost", "push", "void", "won", "won"]
    notes = client.get("/api/notifications", headers=me).json()
    items = notes["notifications"] if isinstance(notes, dict) else notes
    assert sum(1 for n in items if n["kind"] == "predictions_settled") == 1
