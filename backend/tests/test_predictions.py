"""
Solo predictions: placing slips, the server-side checks, and settlement.
Uses the same fake games and lines as test_groups (no ESPN or PropLine calls).
"""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
import game_data
import settlement
from accounts import router as accounts_router
from groups import router as groups_router
from models import CreditTransaction, SoloBet, utcnow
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
    return client.post("/api/predictions", json={"bets": list(bets)}, headers=headers)


def test_place_a_slip_takes_wagers_through_the_ledger(client, outbox):
    me = user(client, outbox, "Carlos")
    start = balance(client, me)
    r = place(client, me,
              bet(kind="prop", player_id="wemby", market="player_rebounds", side="over", wager=100, expected_line=10.5, expected_odds=-115),
              bet(kind="prop", player_id="wemby", market="player_rebounds", side="under", wager=60),
              bet(kind="moneyline", team_abbr="SAS", wager=50))
    assert r.status_code == 201, r.text
    data = r.json()
    assert len(data["placed"]) == 3 and data["total_wager"] == 210
    assert balance(client, me) == start - 210 == data["balance"]
    with db_module.SessionLocal() as s:
        wagers = s.scalars(select(CreditTransaction).where(CreditTransaction.kind == "wager")).all()
        assert sorted(t.amount for t in wagers) == [-100, -60, -50]
    listing = client.get("/api/predictions", headers=me).json()
    assert listing["summary"]["open_count"] == 3 and listing["summary"]["open_wager"] == 210
    history = client.get("/api/bets", headers=me).json()
    assert {b["source"] for b in history} == {"solo"} and len(history) == 3


def test_no_draft_order_and_unlimited_independent_bets(client, outbox):
    me = user(client, outbox, "Carlos")
    for body in (
        bet(kind="prop", player_id="wemby", market="player_points", side="over", wager=50),
        bet(kind="prop", player_id="fox", market="player_assists", side="under", wager=50),
        bet(kind="prop", player_id="sabonis", market="player_rebounds", side="over", wager=50),
        bet(kind="moneyline", team_abbr="SAC", wager=50),
        bet(kind="moneyline", team_abbr="SAS", wager=50),
    ):
        assert place(client, me, body).status_code == 201
    # Another person can bet the same outcome: solo bets don't take outcomes away from anyone.
    other = user(TestClient(client.app), outbox, "Caleb")
    assert place(client, other, bet(kind="moneyline", team_abbr="SAC")).status_code == 201


def test_duplicates_are_refused_and_nothing_is_placed(client, outbox):
    me = user(client, outbox, "Carlos")
    start = balance(client, me)
    same = bet(kind="moneyline", team_abbr="SAS")
    r = place(client, me, same, same)
    assert r.status_code == 409 and r.json()["detail"]["errors"][0]["code"] == "duplicate"
    assert balance(client, me) == start
    assert place(client, me, same).status_code == 201
    again = place(client, me, same, bet(kind="moneyline", team_abbr="SAC"))
    assert again.status_code == 409
    assert again.json()["detail"]["errors"] == [{"index": 0, "code": "duplicate", "message": "You already have this prediction. Pick a different outcome."}]
    assert balance(client, me) == start - 100   # the SAC bet wasn't placed either


def test_server_checks_wager_balance_odds_and_eligibility(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    assert place(client, me, bet(kind="moneyline", team_abbr="SAS", wager=49)).status_code == 409
    assert place(client, me, bet(kind="moneyline", team_abbr="SAS", wager=10001)).status_code == 409
    too_much = place(client, me, bet(kind="moneyline", team_abbr="SAS", wager=200), bet(kind="moneyline", team_abbr="SAC", wager=200))
    assert too_much.status_code == 400 and "needs 400" in too_much.json()["detail"]

    moved = place(client, me, bet(kind="prop", player_id="wemby", market="player_points", side="over", expected_line=24.5, expected_odds=120))
    err = moved.json()["detail"]["errors"][0]
    assert moved.status_code == 409 and err["code"] == "odds_changed" and err["odds"] == 110

    nobody = place(client, me, bet(kind="prop", player_id="ghost", market="player_points", side="over"))
    assert nobody.status_code == 409
    wrong_team = place(client, me, bet(kind="moneyline", team_abbr="LAL"))
    assert wrong_team.status_code == 409
    other_game = place(client, me, bet(espn_game_id="999", kind="moneyline", team_abbr="SAS"))
    assert other_game.json()["detail"]["errors"][0]["code"] == "closed"
    sneaky = client.post("/api/predictions", json={"bets": [bet(kind="moneyline", team_abbr="SAS", odds=5000)]}, headers=me)
    assert sneaky.status_code == 422   # unknown fields (like a made-up price) are rejected

    fake.start = utcnow() + timedelta(hours=6)      # before the window opens
    early = place(client, me, bet(kind="moneyline", team_abbr="SAS"))
    assert "open 4 hours before" in early.json()["detail"]["errors"][0]["message"]
    fake.start = utcnow() - timedelta(minutes=10)   # game underway
    late = place(client, me, bet(kind="moneyline", team_abbr="SAS"))
    assert "started" in late.json()["detail"]["errors"][0]["message"]


def test_unverified_accounts_cannot_place_predictions(client):
    token, _ = register(client)
    assert place(client, auth(token), bet(kind="moneyline", team_abbr="SAS")).status_code == 403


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
    assert settlement.settle_due(db_module.SessionLocal) == 5
    assert settlement.settle_due(db_module.SessionLocal) == 0
    expected = (50 + 43) + 0 + 50 + 50 + (50 + 5)
    assert balance(client, me) == before + expected
    statuses = sorted(b["status"] for b in client.get("/api/predictions", headers=me).json()["settled"])
    assert statuses == ["lost", "push", "void", "won", "won"]
    notes = client.get("/api/notifications", headers=me).json()
    items = notes["notifications"] if isinstance(notes, dict) else notes
    assert sum(1 for n in items if n["kind"] == "predictions_settled") == 1
