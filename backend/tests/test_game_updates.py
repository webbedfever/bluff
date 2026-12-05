"""
Game update emails: subscriptions, detection from cached game states, and
exactly-once delivery. No ESPN calls: games are plain dicts.
"""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
import game_data
import game_updates
from accounts import router as accounts_router
from models import GameSubscription, GameUpdateDelivery, GameUpdateEvent, utcnow
from rate_limit import limiter
from tests.conftest import auth, register
from tests.test_groups import user

GID = "401888001"


def iso_z(dt):
    return dt.strftime("%Y-%m-%dT%H:%MZ")


class Game:
    def __init__(self):
        self.state = {
            "id": GID, "scheduled_start": iso_z(utcnow() - timedelta(minutes=30)),
            "status_state": "scheduled", "period": 0, "time": "", "postponed": False,
            "home_team": "Memphis Grizzlies", "home_abbreviation": "MEM",
            "visitor_team": "Los Angeles Lakers", "visitor_abbreviation": "LAL",
            "home_team_score": 0, "visitor_team_score": 0,
            "home_linescores": [], "visitor_linescores": [],
        }

    def set(self, **values):
        self.state.update(values)
        return [dict(self.state)]


@pytest.fixture()
def game():
    g = Game()
    game_data.configure(games=lambda: [dict(g.state)], props=lambda: [], summary=lambda _gid: None)
    game_updates.reset_memory()
    yield g
    game_data.configure(games=lambda: [], props=lambda: [], summary=lambda _gid: None)
    game_updates.reset_memory()


@pytest.fixture()
def app(db_url, outbox, monkeypatch, game):
    monkeypatch.setenv("FRONTEND_URL", "https://bluff-e0dp.onrender.com")
    db_module.init_db(db_url)
    limiter.reset()
    test_app = FastAPI()
    test_app.include_router(accounts_router)
    test_app.include_router(game_updates.router)
    yield test_app
    db_module.get_engine().dispose()


@pytest.fixture()
def client(app):
    return TestClient(app)


def run(games):
    return game_updates.process(games, db_module.SessionLocal)


def updates(outbox):
    return [m for m in outbox if m.subject.startswith("Bluff · ")]


def test_subscribe_toggle_and_rules(client, outbox, game):
    me = user(client, outbox, "Carlos")
    assert client.put(f"/api/games/{GID}/updates", json={"on": True}, headers=me).json()["on"] is True
    assert client.put(f"/api/games/{GID}/updates", json={"on": True}, headers=me).status_code == 200   # idempotent
    assert client.get("/api/game-updates", headers=me).json()["games"] == [GID]
    assert client.put(f"/api/games/{GID}/updates", json={"on": False}, headers=me).json()["on"] is False
    assert client.get("/api/game-updates", headers=me).json()["games"] == []
    assert client.put("/api/games/nope/updates", json={"on": True}, headers=me).status_code == 404
    token, _ = register(client, email="new@hoopsmail.com", username="Newbie")
    assert client.put(f"/api/games/{GID}/updates", json={"on": True}, headers=auth(token)).status_code == 403
    assert client.put(f"/api/games/{GID}/updates", json={"on": True}).status_code == 401
    game.set(status_state="final")
    assert client.put(f"/api/games/{GID}/updates", json={"on": True}, headers=me).status_code == 409


def test_each_moment_is_emailed_once_however_often_the_cache_refreshes(client, outbox, game):
    me = user(client, outbox, "Carlos")
    other = user(TestClient(client.app), outbox, "Caleb")
    for h in (me, other):
        client.put(f"/api/games/{GID}/updates", json={"on": True}, headers=h)

    timeline = [
        dict(status_state="in_progress", period=1, time="7:12", home_team_score=14, visitor_team_score=12,
             home_linescores=[14], visitor_linescores=[12]),
        dict(time="End of Period", home_team_score=28, visitor_team_score=24, home_linescores=[28], visitor_linescores=[24]),
        dict(period=2, time="11:40", home_team_score=30, visitor_team_score=24, home_linescores=[28, 2], visitor_linescores=[24, 0]),
        dict(time="Halftime", home_team_score=55, visitor_team_score=57, home_linescores=[28, 27], visitor_linescores=[24, 33]),
        dict(period=3, time="End of Period", home_team_score=80, visitor_team_score=80, home_linescores=[28, 27, 25], visitor_linescores=[24, 33, 23]),
        dict(period=4, time="End of Period", home_team_score=101, visitor_team_score=101, home_linescores=[28, 27, 25, 21], visitor_linescores=[24, 33, 23, 21]),
        dict(period=5, time="4:51", home_team_score=103, visitor_team_score=101, home_linescores=[28, 27, 25, 21, 2], visitor_linescores=[24, 33, 23, 21, 0]),
        dict(status_state="final", period=5, time="0.0", home_team_score=110, visitor_team_score=106),
    ]
    for step in timeline:
        games = game.set(**step)
        for _ in range(4):          # the cache refreshes many times per state
            run(games)

    subjects = [m.subject for m in updates(outbox) if m.to == "carlos@hoopsmail.com"]
    assert subjects == [
        "Bluff · End of the 1st: LAL 24, MEM 28",
        "Bluff · Halftime: LAL 57, MEM 55",
        "Bluff · End of the 3rd: LAL 80, MEM 80",
        "Bluff · Overtime: LAL 101, MEM 101",
        "Bluff · Final: LAL 106, MEM 110",
    ]
    assert len(updates(outbox)) == 10   # two people, five moments each
    final = [m for m in updates(outbox) if "Final" in m.subject][0]
    assert "Grizzlies beat the Lakers 110–106" in final.text and "#scores/" + GID in final.text
    with db_module.SessionLocal() as s:
        assert s.scalar(select(GameSubscription.id)) is None   # unfollowed after the final


def test_missed_moments_are_recorded_but_not_sent_late(client, outbox, game):
    me = user(client, outbox, "Carlos")
    client.put(f"/api/games/{GID}/updates", json={"on": True}, headers=me)
    # The server wakes up in the 3rd with 4:00 left: Q1 and halftime have long passed.
    run(game.set(status_state="in_progress", period=3, time="4:00", home_team_score=70, visitor_team_score=66,
                 home_linescores=[28, 27, 15], visitor_linescores=[24, 33, 9]))
    assert updates(outbox) == []
    with db_module.SessionLocal() as s:
        keys = {(e.event_key, e.deliver) for e in s.scalars(select(GameUpdateEvent)).all()}
    assert keys == {("end_q1", False), ("end_q2", False)}
    run(game.set(time="End of Period"))
    assert [m.subject for m in updates(outbox)] == ["Bluff · End of the 3rd: LAL 66, MEM 70"]


def test_unfollowed_games_and_unverified_people_get_nothing(client, outbox, game):
    me = user(client, outbox, "Carlos")
    client.put(f"/api/games/{GID}/updates", json={"on": True}, headers=me)
    client.put(f"/api/games/{GID}/updates", json={"on": False}, headers=me)
    run(game.set(status_state="in_progress", period=1, time="End of Period", home_linescores=[20], visitor_linescores=[18]))
    assert updates(outbox) == []
    with db_module.SessionLocal() as s:
        assert s.scalar(select(GameUpdateEvent.id)) is None   # nobody follows it: nothing recorded


def test_a_failed_send_is_retried_then_given_up(client, outbox, game, monkeypatch):
    me = user(client, outbox, "Carlos")
    client.put(f"/api/games/{GID}/updates", json={"on": True}, headers=me)
    calls = []

    def broken(_user, _event):
        calls.append(1)
        raise game_updates.ChannelError("down")

    monkeypatch.setattr(game_updates.CHANNELS["email"], "send", broken)
    games = game.set(status_state="in_progress", period=1, time="End of Period", home_linescores=[20], visitor_linescores=[18])
    for _ in range(6):
        run(games)
    assert len(calls) == game_updates.MAX_ATTEMPTS
    with db_module.SessionLocal() as s:
        assert s.scalar(select(GameUpdateDelivery.status)) == "failed"


def test_detection_rules():
    base = {"id": GID, "status_state": "in_progress", "home_team_score": 50, "visitor_team_score": 48,
            "home_linescores": [25, 25], "visitor_linescores": [20, 28]}
    keys = lambda **g: [(k, d) for k, _h, _a, d in game_updates.events_for({**base, **g})]
    assert keys(period=1, time="5:00") == []
    assert keys(period=2, time="Halftime") == [("end_q1", False), ("end_q2", True)]
    assert keys(period=3, time="10:30") == [("end_q1", False), ("end_q2", True), ("end_q3", False)][:2]
    assert keys(period=5, time="5:00")[-1] == ("ot1_start", True)
    assert keys(period=6, time="4:59")[-2:] == [("ot1_start", False), ("ot2_start", True)]
    stale = {**base, "status_state": "final", "scheduled_start": iso_z(utcnow() - timedelta(hours=20))}
    assert [(k, d) for k, _h, _a, d in game_updates.events_for(stale)] == [("final", False)]
