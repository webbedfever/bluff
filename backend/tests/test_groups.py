"""
Groups, drafts, bets and settlement. All game data is fake (game_data is
pointed at fixed lists), so these tests never call PropLine or ESPN.
"""

import re
from collections import Counter
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update

import db as db_module
import game_data
import groups as groups_module
import settlement
from accounts import router as accounts_router
from groups import router as groups_router
from models import Draft, DraftPick, User, utcnow
from rate_limit import limiter
from tests.conftest import auth, register, verify

GAME_ID = "401999001"


def iso_z(dt):
    return dt.strftime("%Y-%m-%dT%H:%MZ")


def outcome(side, line, odds, oid):
    return {"sportsbook": "DraftKings", "sportsbook_key": "draftkings", "market": "",
            "side": side, "line": line, "odds": odds, "book_outcome_id": oid}


def player(pid, name, athlete, team, props):
    return {"player_id": pid, "player_name": name, "espn_athlete_id": athlete, "team_abbr": team,
            "position": "F", "role": "starter", "props": props}


class FakeData:
    def __init__(self):
        self.start = utcnow() + timedelta(hours=2)
        self.reset_lines()
        self.summary = None

    def reset_lines(self):
        self.players = [
            player("wemby", "Victor Wembanyama", "5104157", "SAS", {
                "player_rebounds": [outcome("Over", 10.5, -115, "r1o"), outcome("Under", 10.5, -105, "r1u")],
                "player_points": [outcome("Over", 24.5, 110, "p1o"), outcome("Under", 24.5, -130, "p1u")],
            }),
            player("fox", "De'Aaron Fox", "4066259", "SAS", {
                "player_assists": [outcome("Over", 6.5, 120, "a2o"), outcome("Under", 6.5, -150, "a2u")],
            }),
            player("sabonis", "Domantas Sabonis", "3155942", "SAC", {
                "player_rebounds": [outcome("Over", 12.0, -110, "r3o"), outcome("Under", 12.0, -110, "r3u")],
            }),
        ]
        self.moneyline = [
            {"team_abbr": "SAS", "team": "San Antonio Spurs", "odds": -1000, "sportsbook_key": "draftkings"},
            {"team_abbr": "SAC", "team": "Sacramento Kings", "odds": 650, "sportsbook_key": "draftkings"},
        ]

    def games(self):
        return [{
            "id": GAME_ID, "date": self.start.date().isoformat(), "scheduled_start": iso_z(self.start),
            "status_state": "scheduled", "postponed": False,
            "home_team": "San Antonio Spurs", "home_abbreviation": "SAS",
            "visitor_team": "Sacramento Kings", "visitor_abbreviation": "SAC",
        }]

    def props(self):
        return [{"espn_game_id": GAME_ID, "event_id": "evt", "players": self.players, "moneyline": self.moneyline}]


@pytest.fixture()
def fake():
    data = FakeData()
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
    yield test_app
    db_module.get_engine().dispose()


@pytest.fixture()
def client(app):
    return TestClient(app)


def user(client, outbox, name):
    token, _ = register(client, email=f"{name.lower()}@hoopsmail.com", username=name)
    verify(client, outbox, f"{name.lower()}@hoopsmail.com")
    return auth(token)


@pytest.fixture()
def trio(client, outbox):
    """Three verified players in one group, each on their own session."""
    a = user(client, outbox, "Carlos")
    b = user(TestClient(client.app), outbox, "Caleb")
    c = user(TestClient(client.app), outbox, "Duffy")
    created = client.post("/api/groups", json={"name": "NBA Friends"}, headers=a)
    assert created.status_code == 201, created.text
    group = created.json()
    for headers in (b, c):
        joined = client.post("/api/groups/join", json={"code": group["code"]}, headers=headers)
        assert joined.status_code == 200, joined.text
    return {"group": group, "a": a, "b": b, "c": c, "all": {"Carlos": a, "Caleb": b, "Duffy": c}}


def start(client, trio, rounds=2):
    response = client.post(f"/api/groups/{trio['group']['id']}/drafts",
                           json={"espn_game_id": GAME_ID, "rounds": rounds}, headers=trio["a"])
    assert response.status_code == 201, response.text
    return response.json()


def state(client, trio, who="a"):
    response = client.get(f"/api/groups/{trio['group']['id']}", headers=trio[who])
    assert response.status_code == 200, response.text
    return response.json()


def current_headers(client, trio):
    s = state(client, trio)
    name = next(m["username"] for m in s["members"] if m["user_id"] == s["draft"]["current_user_id"])
    return trio["all"][name], name


def pick(client, trio, headers, **body):
    body.setdefault("wager", 100)
    return client.post(f"/api/groups/{trio['group']['id']}/drafts/current/picks", json=body, headers=headers)


def balance(client, headers):
    return client.get("/api/auth/me", headers=headers).json()["balance"]


# =========================================================
# Groups and codes
# =========================================================

def test_group_codes_are_unique_hex_and_join_works(client, outbox):
    a = user(client, outbox, "Carlos")
    codes = set()
    for i in range(8):
        response = client.post("/api/groups", json={"name": f"Group {i}"}, headers=a)
        assert response.status_code == 201
        code = response.json()["code"]
        assert re.fullmatch(r"[0-9A-F]{4}-[0-9A-F]{4}", code)
        codes.add(code)
    assert len(codes) == 8

    b = user(TestClient(client.app), outbox, "Caleb")
    code = next(iter(codes))
    # Lowercase and missing dash are accepted.
    joined = client.post("/api/groups/join", json={"code": code.lower().replace("-", "")}, headers=b)
    assert joined.status_code == 200 and joined.json()["already_member"] is False
    again = client.post("/api/groups/join", json={"code": code}, headers=b)
    assert again.json()["already_member"] is True
    assert client.post("/api/groups/join", json={"code": "0000-0000"}, headers=b).status_code == 404

    listed = client.get("/api/groups", headers=b).json()
    assert [g["code"] for g in listed] == [code]
    assert {m["username"] for m in listed[0]["members"]} == {"Carlos", "Caleb"}


def test_unverified_users_cannot_use_groups(client, outbox):
    token, _ = register(client, email="new@hoopsmail.com", username="Newbie")
    response = client.post("/api/groups", json={"name": "Nope"}, headers=auth(token))
    assert response.status_code == 403
    assert client.get("/api/groups", headers=auth(token)).status_code == 403


def test_groups_hold_five_members_and_non_members_see_nothing(client, outbox):
    owner = user(client, outbox, "Owner")
    code = client.post("/api/groups", json={"name": "Full House"}, headers=owner).json()["code"]
    for name in ["Two", "Three", "Four", "Five"]:
        assert client.post("/api/groups/join", json={"code": code}, headers=user(client, outbox, name)).status_code == 200
    sixth = user(client, outbox, "Sixth")
    full = client.post("/api/groups/join", json={"code": code}, headers=sixth)
    assert full.status_code == 409 and "full" in full.json()["detail"]

    group_id = client.get("/api/groups", headers=owner).json()[0]["id"]
    assert client.get(f"/api/groups/{group_id}", headers=sixth).status_code == 404


def test_leaving_passes_leadership_on(client, trio):
    gid = trio["group"]["id"]
    assert client.post(f"/api/groups/{gid}/leave", headers=trio["a"]).status_code == 204
    s = state(client, trio, "b")
    assert len(s["members"]) == 2
    assert s["you"]["is_owner"] is True
    assert client.get(f"/api/groups/{gid}", headers=trio["a"]).status_code == 404


# =========================================================
# Starting a draft
# =========================================================

def test_only_the_leader_can_begin_a_draft(client, trio):
    gid = trio["group"]["id"]
    response = client.post(f"/api/groups/{gid}/drafts", json={"espn_game_id": GAME_ID, "rounds": 2}, headers=trio["b"])
    assert response.status_code == 403
    assert state(client, trio)["draft"] is None


def test_draft_needs_a_game_in_the_pick_window(client, trio, fake):
    gid = trio["group"]["id"]
    fake.start = utcnow() + timedelta(hours=6)
    response = client.post(f"/api/groups/{gid}/drafts", json={"espn_game_id": GAME_ID, "rounds": 2}, headers=trio["a"])
    assert response.status_code == 409
    for rounds in (0, 6):
        bad = client.post(f"/api/groups/{gid}/drafts", json={"espn_game_id": GAME_ID, "rounds": rounds}, headers=trio["a"])
        assert bad.status_code == 422


def test_draft_order_is_random_persisted_and_shared(client, trio):
    s = start(client, trio)
    order = [o["user_id"] for o in s["draft"]["order"]]
    assert sorted(order) == sorted(m["user_id"] for m in s["members"])
    # Everyone sees the same order and the same deadline, every time.
    for who in ("a", "b", "c"):
        again = state(client, trio, who)["draft"]
        assert [o["user_id"] for o in again["order"]] == order
        assert again["deadline"] == s["draft"]["deadline"]
    # A second draft can't start while one is running.
    second = client.post(f"/api/groups/{trio['group']['id']}/drafts",
                         json={"espn_game_id": GAME_ID, "rounds": 1}, headers=trio["a"])
    assert second.status_code == 409


def test_draft_order_gives_everyone_a_fair_chance(client, trio):
    gid = trio["group"]["id"]
    first = Counter()
    for _ in range(45):
        s = start(client, trio, rounds=1)
        first[s["draft"]["order"][0]["username"]] += 1
        assert client.post(f"/api/groups/{gid}/drafts/current/end", headers=trio["a"]).status_code == 200
    # Each of the three members picked first a reasonable share of the time.
    assert set(first) == {"Carlos", "Caleb", "Duffy"}
    assert min(first.values()) >= 5


# =========================================================
# Turns, the clock and duplicate picks
# =========================================================

def test_only_the_current_picker_can_pick_and_each_turn_is_used_once(client, trio):
    start(client, trio)
    headers, name = current_headers(client, trio)
    others = [h for n, h in trio["all"].items() if n != name]

    assert pick(client, trio, others[0], kind="prop", player_id="wemby", market="player_rebounds", side="over").status_code == 409
    first = pick(client, trio, headers, kind="prop", player_id="wemby", market="player_rebounds", side="over")
    assert first.status_code == 201, first.text
    # The same person can't use the next turn too (unless it's theirs), and turn 1 is gone.
    again = pick(client, trio, headers, kind="prop", player_id="fox", market="player_assists", side="over")
    assert again.status_code == 409
    s = state(client, trio)
    assert s["draft"]["current_pick"] == 2
    assert len([p for p in s["draft"]["picks"] if p["n"] == 1]) == 1


def test_expired_turn_is_skipped_without_penalty(client, trio, db_url):
    start(client, trio)
    headers, name = current_headers(client, trio)
    before = balance(client, headers)

    with db_module.SessionLocal() as db:
        db.execute(update(Draft).values(turn_deadline=utcnow() - timedelta(seconds=1)))
        db.commit()
    touched = groups_module.advance_due_drafts(db_module.SessionLocal)
    assert touched == [trio["group"]["id"]]

    s = state(client, trio)
    assert s["draft"]["current_pick"] == 2
    assert s["draft"]["picks"][0]["kind"] == "skip" and s["draft"]["picks"][0]["skip_reason"] == "expired"
    assert balance(client, headers) == before
    deadline_left = (groups_module.parse_start(s["draft"]["deadline"]) - utcnow()).total_seconds()
    assert 55 <= deadline_left <= 60


def test_passing_a_turn(client, trio):
    start(client, trio)
    headers, _ = current_headers(client, trio)
    response = client.post(f"/api/groups/{trio['group']['id']}/drafts/current/skip", headers=headers)
    assert response.status_code == 200
    assert response.json()["draft"]["picks"][0]["skip_reason"] == "passed"


def test_full_snake_draft_completes(client, trio):
    s = start(client, trio, rounds=2)
    order = [o["username"] for o in s["draft"]["order"]]
    assert s["draft"]["total_picks"] == 6
    seen = []
    for _ in range(6):
        headers, name = current_headers(client, trio)
        seen.append(name)
        assert client.post(f"/api/groups/{trio['group']['id']}/drafts/current/skip", headers=headers).status_code == 200
    assert seen == order + order[::-1]
    final = state(client, trio)["draft"]
    assert final["status"] == "completed" and final["ended_reason"] == "finished"


def test_draft_closes_at_tipoff(client, trio):
    start(client, trio)
    with db_module.SessionLocal() as db:
        db.execute(update(Draft).values(game_start=utcnow() - timedelta(minutes=5)))
        db.commit()
    groups_module.advance_due_drafts(db_module.SessionLocal)
    draft = state(client, trio)["draft"]
    assert draft["status"] == "completed" and draft["ended_reason"] == "game_started"


def test_picker_who_leaves_is_skipped(client, trio):
    start(client, trio)
    headers, name = current_headers(client, trio)
    assert client.post(f"/api/groups/{trio['group']['id']}/leave", headers=headers).status_code == 204
    other = next(h for n, h in trio["all"].items() if n != name)
    s = client.get(f"/api/groups/{trio['group']['id']}", headers=other).json()
    assert s["draft"]["picks"][0]["skip_reason"] == "left"
    assert s["draft"]["current_user_id"] != s["draft"]["picks"][0]["user_id"] or s["draft"]["current_pick"] > 1


# =========================================================
# Bets: exclusivity, wagers, odds
# =========================================================

def take_turns_until(client, trio, wanted_name):
    for _ in range(10):
        headers, name = current_headers(client, trio)
        if name == wanted_name:
            return headers
        client.post(f"/api/groups/{trio['group']['id']}/drafts/current/skip", headers=headers)
    raise AssertionError("never reached")


def test_exact_outcome_is_exclusive_but_opposite_side_is_open(client, trio):
    start(client, trio, rounds=2)
    first_headers, first_name = current_headers(client, trio)
    taken = pick(client, trio, first_headers, kind="prop", player_id="wemby", market="player_rebounds", side="over")
    assert taken.status_code == 201

    second_headers, _ = current_headers(client, trio)
    blocked = pick(client, trio, second_headers, kind="prop", player_id="wemby", market="player_rebounds", side="over")
    assert blocked.status_code == 409 and first_name in blocked.json()["detail"]
    opposite = pick(client, trio, second_headers, kind="prop", player_id="wemby", market="player_rebounds", side="under")
    assert opposite.status_code == 201, opposite.text

    claimed = {c["outcome_key"] for c in state(client, trio)["draft"]["claimed"]}
    assert claimed == {"prop:wemby:player_rebounds:over", "prop:wemby:player_rebounds:under"}


def test_moneyline_is_exclusive_per_team(client, trio):
    start(client, trio, rounds=2)
    h1, _ = current_headers(client, trio)
    assert pick(client, trio, h1, kind="moneyline", team_abbr="SAS").status_code == 201
    h2, _ = current_headers(client, trio)
    assert pick(client, trio, h2, kind="moneyline", team_abbr="SAS").status_code == 409
    assert pick(client, trio, h2, kind="moneyline", team_abbr="LAL").status_code == 422
    kings = pick(client, trio, h2, kind="moneyline", team_abbr="SAC")
    assert kings.status_code == 201
    mine = [p for p in kings.json()["draft"]["picks"] if p["kind"] == "moneyline"]
    assert {p["odds"] for p in mine} == {-1000, 650}


def test_wager_limits_and_balance(client, trio):
    start(client, trio)
    headers, _ = current_headers(client, trio)
    for wager in (49, 10_001, 0, -50):
        response = pick(client, trio, headers, kind="moneyline", team_abbr="SAS", wager=wager)
        assert response.status_code == 422, wager
    too_much = pick(client, trio, headers, kind="moneyline", team_abbr="SAS", wager=301)
    assert too_much.status_code == 400
    assert balance(client, headers) == 300
    ok = pick(client, trio, headers, kind="moneyline", team_abbr="SAS", wager=300)
    assert ok.status_code == 201
    assert balance(client, headers) == 0


def test_client_cannot_set_odds_or_extra_fields(client, trio, fake):
    start(client, trio)
    headers, _ = current_headers(client, trio)
    sneaky = pick(client, trio, headers, kind="prop", player_id="wemby", market="player_points", side="over", odds=5000)
    assert sneaky.status_code == 422
    moved = pick(client, trio, headers, kind="prop", player_id="wemby", market="player_points", side="over",
                 expected_line=24.5, expected_odds=150)
    assert moved.status_code == 409 and moved.json()["detail"]["odds"] == 110
    fine = pick(client, trio, headers, kind="prop", player_id="wemby", market="player_points", side="over",
                expected_line=24.5, expected_odds=110)
    assert fine.status_code == 201
    saved = fine.json()["draft"]["picks"][0]
    assert saved["odds"] == 110 and saved["line"] == "24.5"


def test_markets_without_lines_are_not_offered(client, trio, fake):
    start(client, trio)
    headers, _ = current_headers(client, trio)
    # No player has steals or blocks lines in this game.
    response = pick(client, trio, headers, kind="prop", player_id="wemby", market="player_steals", side="over")
    assert response.status_code == 409
    unknown = pick(client, trio, headers, kind="prop", player_id="wemby", market="player_turnovers", side="over")
    assert unknown.status_code == 422


def test_cannot_start_draft_without_any_lines(client, trio, fake):
    fake.players = []
    fake.moneyline = []
    response = client.post(f"/api/groups/{trio['group']['id']}/drafts",
                           json={"espn_game_id": GAME_ID, "rounds": 1}, headers=trio["a"])
    assert response.status_code == 409


# =========================================================
# Settlement
# =========================================================

@pytest.mark.parametrize("wager, odds, expected", [
    (100, 110, 210), (100, -110, 190), (100, -1000, 110), (100, 650, 750),
    (50, -115, 93), (75, 120, 165), (10_000, -105, 19_523), (50, 100, 100), (333, -333, 433),
])
def test_american_odds_payouts(wager, odds, expected):
    assert settlement.total_return(wager, odds) == expected


def test_invalid_odds_are_rejected():
    with pytest.raises(ValueError):
        settlement.profit_for(100, 50)


def aged_final():
    """Pretend the final box score was first seen two minutes ago (settlement waits 90 seconds)."""
    from models import GameFinal
    with db_module.SessionLocal() as db:
        db.query(GameFinal).update({GameFinal.first_final_at: utcnow() - timedelta(seconds=120)})
        db.commit()


def final_summary(home_score, away_score, stats):
    athletes = [{"athlete": {"id": aid, "displayName": aid}, "stats": values} for aid, values in stats.items()]
    return {
        "header": {"competitions": [{
            "status": {"type": {"name": "STATUS_FINAL", "state": "post", "completed": True}},
            "competitors": [
                {"homeAway": "home", "score": str(home_score), "team": {"abbreviation": "SA"}},
                {"homeAway": "away", "score": str(away_score), "team": {"abbreviation": "SAC"}},
            ],
        }]},
        "boxscore": {"players": [{
            "team": {"id": "24", "abbreviation": "SA", "displayName": "Spurs"},
            "statistics": [{"names": ["MIN", "PTS", "REB", "AST", "STL", "BLK"], "athletes": athletes}],
        }]},
    }


def test_settlement_pays_winners_once(client, trio, fake):
    start(client, trio, rounds=2)
    bets = {}
    plan = [
        dict(kind="prop", player_id="wemby", market="player_rebounds", side="over", wager=100),   # 12 reb: win -115
        dict(kind="prop", player_id="wemby", market="player_points", side="over", wager=100),     # 20 pts: loss
        dict(kind="prop", player_id="sabonis", market="player_rebounds", side="over", wager=100), # 12.0 line, 12: push
        dict(kind="prop", player_id="fox", market="player_assists", side="over", wager=100),      # DNP: void
        dict(kind="moneyline", team_abbr="SAS", wager=100),                                       # SAS wins -1000
        dict(kind="moneyline", team_abbr="SAC", wager=50),                                        # loss
    ]
    for body in plan:
        headers, name = current_headers(client, trio)
        response = pick(client, trio, headers, **body)
        assert response.status_code == 201, response.text
        bets.setdefault(name, []).append(body)

    balances = {name: balance(client, h) for name, h in trio["all"].items()}
    fake.summary = final_summary(118, 104, {
        "5104157": ["34", "20", "12", "3", "1", "4"],   # Wembanyama
        "3155942": ["36", "18", "12", "9", "1", "0"],   # Sabonis (box score team doesn't matter)
        "4066259": [],                                  # Fox: did not play
    })

    with db_module.SessionLocal() as db:
        db.execute(update(DraftPick).values(game_start=utcnow() - timedelta(hours=3)))
        db.commit()
    assert settlement.settle_due(db_module.SessionLocal) == 0   # the final has to be seen for 90 seconds first
    aged_final()
    assert settlement.settle_due(db_module.SessionLocal) == 6
    assert settlement.settle_due(db_module.SessionLocal) == 0   # nothing left; no double pay

    results = {}
    with db_module.SessionLocal() as db:
        for p in db.scalars(select(DraftPick).where(DraftPick.kind != "skip")):
            results[(p.kind, p.player_id or p.team_abbr, p.market)] = (p.status, p.payout)
    assert results[("prop", "wemby", "player_rebounds")] == ("won", 186)
    assert results[("prop", "wemby", "player_points")] == ("lost", 0)
    assert results[("prop", "sabonis", "player_rebounds")] == ("push", 100)
    assert results[("prop", "fox", "player_assists")] == ("void", 100)
    assert results[("moneyline", "SAS", "moneyline")] == ("won", 110)
    assert results[("moneyline", "SAC", "moneyline")] == ("lost", 0)

    total_paid = sum(payout for _, payout in results.values())
    after = {name: balance(client, h) for name, h in trio["all"].items()}
    assert sum(after.values()) - sum(balances.values()) == total_paid

    # Settlement is safe to run again directly on the same game.
    with db_module.SessionLocal() as db:
        assert settlement.settle_game(db, GAME_ID, fake.summary) == 0
    assert {name: balance(client, h) for name, h in trio["all"].items()} == after

    # Leaderboard reflects results; transaction history shows wagers, wins and refunds.
    s = state(client, trio)
    assert sum(m["wins"] for m in s["members"]) == 2
    assert sum(m["losses"] for m in s["members"]) == 2
    # Each person's own record on the Groups page (win %, net, per-draft trend), from settled picks only.
    records = [client.get("/api/groups", headers=h).json()[0]["my_record"] for h in trio["all"].values()]
    assert sum(r["wins"] for r in records if r) == 2 and sum(r["losses"] for r in records if r) == 2
    nets = {m["username"]: m["net"] for m in s["members"]}
    for name, h in trio["all"].items():
        record = client.get("/api/groups", headers=h).json()[0]["my_record"]
        assert record is None or (record["net"] == nets[name] and record["trend"][-1] == record["net"])
    kinds = Counter()
    for headers in trio["all"].values():
        for tx in client.get("/api/credits/transactions", headers=headers).json()["transactions"]:
            kinds[tx["kind"]] += 1
    assert kinds["wager"] == 6 and kinds["winnings"] == 2 and kinds["refund"] == 2 and kinds["initial"] == 3
    history = client.get("/api/bets", headers=trio["a"]).json()
    assert all(item["status"] in ("won", "lost", "push", "void") for item in history)


def test_postponed_game_refunds_everyone(client, trio, fake):
    start(client, trio)
    headers, _ = current_headers(client, trio)
    pick(client, trio, headers, kind="moneyline", team_abbr="SAS", wager=200)
    assert balance(client, headers) == 100
    with db_module.SessionLocal() as db:
        db.execute(update(DraftPick).values(game_start=utcnow() - timedelta(hours=3)))
        db.commit()
    fake.summary = {"header": {"competitions": [{"status": {"type": {"name": "STATUS_POSTPONED", "state": "post", "completed": False}}}]}}
    settlement.settle_due(db_module.SessionLocal)
    aged_final()
    assert settlement.settle_due(db_module.SessionLocal) == 1
    assert balance(client, headers) == 300


def test_unfinished_game_is_not_settled(client, trio, fake):
    start(client, trio)
    headers, _ = current_headers(client, trio)
    pick(client, trio, headers, kind="moneyline", team_abbr="SAS")
    with db_module.SessionLocal() as db:
        db.execute(update(DraftPick).values(game_start=utcnow() - timedelta(hours=3)))
        db.commit()
    fake.summary = {"header": {"competitions": [{"status": {"type": {"name": "STATUS_IN_PROGRESS", "state": "in", "completed": False}}}]}}
    assert settlement.settle_due(db_module.SessionLocal) == 0


# =========================================================
# Persistence and live updates
# =========================================================

def test_state_survives_a_server_restart(client, trio, db_url):
    start(client, trio)
    headers, _ = current_headers(client, trio)
    pick(client, trio, headers, kind="moneyline", team_abbr="SAS", wager=150)
    before = state(client, trio)

    db_module.get_engine().dispose()
    db_module.init_db(db_url)          # a fresh process connecting to the same database
    after = state(client, trio)
    assert after["draft"]["order"] == before["draft"]["order"]
    assert after["draft"]["picks"] == before["draft"]["picks"]
    assert after["draft"]["deadline"] == before["draft"]["deadline"]
    assert balance(client, headers) == 150


def test_websocket_announces_changes(client, trio):
    gid = trio["group"]["id"]
    token_b = trio["b"]["Authorization"].split()[1]
    with client.websocket_connect(f"/api/ws/groups/{gid}?token={token_b}") as socket:
        assert socket.receive_json()["type"] in ("hello", "changed")
        start(client, trio)
        seen = set()
        for _ in range(4):
            message = socket.receive_json()
            seen.add(message.get("reason"))
            if "draft_started" in seen:
                break
        assert "draft_started" in seen
        s = state(client, trio, "a")
        assert next(m for m in s["members"] if m["username"] == "Caleb")["online"] is True


def test_websocket_rejects_strangers(client, trio, outbox):
    stranger = user(client, outbox, "Stranger")
    token = stranger["Authorization"].split()[1]
    with pytest.raises(Exception):
        with client.websocket_connect(f"/api/ws/groups/{trio['group']['id']}?token={token}") as socket:
            socket.receive_json()


def test_simultaneous_submissions_make_one_pick_and_one_charge(client, trio):
    """Double-click or two tabs: only one pick lands for the turn, charged once."""
    from concurrent.futures import ThreadPoolExecutor

    start(client, trio)
    headers, _ = current_headers(client, trio)
    bodies = [
        dict(kind="moneyline", team_abbr="SAS", wager=100),
        dict(kind="prop", player_id="wemby", market="player_points", side="over", wager=100),
        dict(kind="prop", player_id="fox", market="player_assists", side="under", wager=100),
        dict(kind="moneyline", team_abbr="SAC", wager=100),
    ]

    def submit(body):
        return TestClient(client.app).post(
            f"/api/groups/{trio['group']['id']}/drafts/current/picks", json=body, headers=headers
        ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(submit, bodies))

    assert codes.count(201) == 1, codes
    assert all(code in (201, 409) for code in codes), codes
    assert balance(client, headers) == 200
    picks = state(client, trio)["draft"]["picks"]
    assert len([p for p in picks if p["n"] == 1]) == 1


# =========================================================
# Scheduling a draft
# =========================================================

def notifications(client, headers):
    data = client.get("/api/notifications", headers=headers).json()
    return data["notifications"] if isinstance(data, dict) else data


def test_leader_schedules_a_game_and_members_are_notified_once(client, trio, fake):
    gid = trio["group"]["id"]
    assert client.post(f"/api/groups/{gid}/schedule", json={"espn_game_id": GAME_ID}, headers=trio["b"]).status_code == 403

    scheduled = client.post(f"/api/groups/{gid}/schedule", json={"espn_game_id": GAME_ID}, headers=trio["a"])
    assert scheduled.status_code == 200, scheduled.text
    sched = scheduled.json()["schedule"]
    assert sched["espn_game_id"] == GAME_ID and sched["window"] == "open"
    assert sched["home_abbr"] == "SAS" and sched["away_abbr"] == "SAC"

    for who in ("b", "c"):
        notes = [n for n in notifications(client, trio[who]) if n["kind"] == "draft_scheduled"]
        assert len(notes) == 1
        assert "Your group has scheduled a draft for Spurs vs. Kings" in notes[0]["body"]
    assert not [n for n in notifications(client, trio["a"]) if n["kind"] == "draft_scheduled"]

    # Choosing the same game again changes nothing and sends nothing.
    again = client.post(f"/api/groups/{gid}/schedule", json={"espn_game_id": GAME_ID}, headers=trio["a"])
    assert again.status_code == 200
    assert len([n for n in notifications(client, trio["b"]) if n["kind"] == "draft_scheduled"]) == 1
    assert sum(1 for e in state(client, trio)["activity"] if e["kind"] == "scheduled") == 1


def test_changing_the_scheduled_game_notifies_for_the_new_game(client, trio, fake):
    gid = trio["group"]["id"]
    later = utcnow() + timedelta(hours=26)
    other = {"id": "401999777", "date": later.date().isoformat(), "scheduled_start": iso_z(later),
             "status_state": "scheduled", "postponed": False,
             "home_team": "Portland Trail Blazers", "home_abbreviation": "POR",
             "visitor_team": "Memphis Grizzlies", "visitor_abbreviation": "MEM"}
    base_games = fake.games
    game_data.configure(games=lambda: base_games() + [other])

    client.post(f"/api/groups/{gid}/schedule", json={"espn_game_id": GAME_ID}, headers=trio["a"])
    moved = client.post(f"/api/groups/{gid}/schedule", json={"espn_game_id": "401999777"}, headers=trio["a"])
    assert moved.status_code == 200
    assert moved.json()["schedule"]["window"] == "upcoming"
    bodies = [n["body"] for n in notifications(client, trio["b"]) if n["kind"] == "draft_scheduled"]
    assert len(bodies) == 2 and any("Trail Blazers vs. Grizzlies" in b for b in bodies)

    # Too early to begin: lines open 4 hours before tipoff.
    early = client.post(f"/api/groups/{gid}/drafts", json={"rounds": 2}, headers=trio["a"])
    assert early.status_code == 409


def test_begin_draft_uses_the_scheduled_game_and_clears_it(client, trio, fake):
    gid = trio["group"]["id"]
    assert client.post(f"/api/groups/{gid}/drafts", json={"rounds": 1}, headers=trio["a"]).status_code == 409
    client.post(f"/api/groups/{gid}/schedule", json={"espn_game_id": GAME_ID}, headers=trio["a"])
    began = client.post(f"/api/groups/{gid}/drafts", json={"rounds": 1}, headers=trio["a"])
    assert began.status_code == 201, began.text
    body = began.json()
    assert body["draft"]["game"]["espn_game_id"] == GAME_ID
    assert body["schedule"] is None
    # No rescheduling while the draft runs.
    blocked = client.post(f"/api/groups/{gid}/schedule", json={"espn_game_id": GAME_ID}, headers=trio["a"])
    assert blocked.status_code == 409


def test_cannot_schedule_a_finished_game(client, trio, fake):
    fake.start = utcnow() - timedelta(hours=3)
    response = client.post(f"/api/groups/{trio['group']['id']}/schedule", json={"espn_game_id": GAME_ID}, headers=trio["a"])
    assert response.status_code == 409


# =========================================================
# Medals and standings
# =========================================================

@pytest.mark.parametrize("size, expected", [
    (1, ["gold"]),
    (2, ["gold", None]),
    (3, ["gold", "silver", None]),
    (4, ["gold", "silver", "bronze", None]),
    (5, ["gold", "silver", "bronze", None, None]),
])
def test_medal_rules_by_group_size(size, expected):
    assert [groups_module.medal_for(place, size) for place in range(1, size + 1)] == expected


def test_ties_never_award_extra_medals():
    from datetime import datetime
    members = [(f"u{i}", datetime(2026, 12, 1, 12, i), f"P{i}") for i in range(4)]
    board = {uid: {"net": 0, "wins": 0, "losses": 0} for uid, _, _ in members}   # everyone tied
    ranks = groups_module.standings(board, members)
    medals = [m for _, m in ranks.values() if m]
    assert sorted(medals) == ["bronze", "gold", "silver"]
    assert ranks["u0"] == (1, "gold")       # earliest to join wins the tiebreak


def test_two_member_group_gets_gold_only_everywhere(client, outbox):
    a = user(client, outbox, "Carlos")
    b = user(TestClient(client.app), outbox, "Caleb")
    code = client.post("/api/groups", json={"name": "Duo"}, headers=a).json()["code"]
    client.post("/api/groups/join", json={"code": code}, headers=b)

    listed = client.get("/api/groups", headers=a).json()[0]
    assert [m["medal"] for m in listed["standings"]] == ["gold", None]
    assert [m["place"] for m in listed["standings"]] == [1, 2]

    s = client.get(f"/api/groups/{listed['id']}", headers=b).json()
    assert sorted((m["place"], m["medal"]) for m in s["members"]) == [(1, "gold"), (2, None)]


def test_groups_list_puts_most_recently_active_first(client, outbox):
    a = user(client, outbox, "Carlos")
    first = client.post("/api/groups", json={"name": "First"}, headers=a).json()
    second = client.post("/api/groups", json={"name": "Second"}, headers=a).json()
    assert [g["name"] for g in client.get("/api/groups", headers=a).json()] == ["Second", "First"]
    b = user(TestClient(client.app), outbox, "Caleb")
    client.post("/api/groups/join", json={"code": first["code"]}, headers=b)   # new activity in "First"
    listed = client.get("/api/groups", headers=a).json()
    assert [g["name"] for g in listed] == ["First", "Second"]
    assert listed[0]["last_activity_at"]


def test_user_facing_messages_never_name_the_sportsbook(client, trio, fake):
    fake.players = []
    fake.moneyline = []
    response = client.post(f"/api/groups/{trio['group']['id']}/drafts",
                           json={"espn_game_id": GAME_ID, "rounds": 1}, headers=trio["a"])
    assert response.status_code == 409 and "DraftKings" not in response.text
    import inspect
    source = inspect.getsource(groups_module)
    details = re.findall(r'detail="([^"]*)"', source) + re.findall(r'detail=f"([^"]*)"', source)
    assert details and not any("DraftKings" in d for d in details)


# ---------- Next phase: no one-person drafts ----------

def test_a_group_of_one_cannot_schedule_or_begin_a_draft(client, outbox):
    a = user(client, outbox, "Solo")
    group = client.post("/api/groups", json={"name": "Just me"}, headers=a).json()
    sched = client.post(f"/api/groups/{group['id']}/schedule", json={"espn_game_id": GAME_ID}, headers=a)
    assert sched.status_code == 409 and "Invite at least one friend" in sched.json()["detail"]
    begin = client.post(f"/api/groups/{group['id']}/drafts", json={"rounds": 1, "espn_game_id": GAME_ID}, headers=a)
    assert begin.status_code == 409 and "Invite at least one friend" in begin.json()["detail"]

    b = user(TestClient(client.app), outbox, "Pal")
    assert client.post("/api/groups/join", json={"code": group["code"]}, headers=b).status_code == 200
    assert client.post(f"/api/groups/{group['id']}/schedule", json={"espn_game_id": GAME_ID}, headers=a).status_code == 200


def test_draft_board_picks_carry_live_progress(client, trio, fake, monkeypatch):
    """The Draft Board shows picks like Your Predictions: game, state, quarter/clock and the stat right now."""
    import espn_provider

    start(client, trio)
    for body in (dict(kind="prop", player_id="wemby", market="player_rebounds", side="under"),
                 dict(kind="moneyline", team_abbr="SAS")):
        headers, _ = current_headers(client, trio)
        assert pick(client, trio, headers, **body).status_code == 201

    before = {p["kind"]: p for p in state(client, trio)["draft"]["picks"]}
    assert before["prop"]["game"] == "SAC @ SAS" and before["prop"]["game_start"]
    assert before["prop"]["game_state"] == "scheduled" and before["prop"]["actual"] is None
    assert before["prop"]["side"] == "under" and float(before["prop"]["line"]) == 10.5 and before["prop"]["stat"] == "REB"

    def live_games():
        game = fake.games()[0]
        game.update(status_state="in_progress", period=3, time="5:32", home_team_score=61, visitor_team_score=58)
        return [game]
    game_data.configure(games=live_games, props=fake.props, summary=lambda _gid: None)
    box = final_summary(61, 58, {"5104157": ["24", "14", "7", "1", "0", "2"]})
    monkeypatch.setattr(espn_provider, "get_cached_espn_summary", lambda _gid: box)

    picks = {p["kind"]: p for p in state(client, trio)["draft"]["picks"]}
    assert picks["prop"]["game_state"] == "live" and picks["prop"]["period"] == 3 and picks["prop"]["clock"] == "5:32"
    assert picks["prop"]["actual"] == "7" and picks["prop"]["status"] == "pending"
    assert picks["moneyline"]["actual"] == "61-58"
    # Reading the board changes nothing about the picks themselves.
    assert [(p["n"], p["wager"], p["odds"], p["status"]) for p in picks.values()] == \
           [(p["n"], p["wager"], p["odds"], p["status"]) for p in before.values()]


# ---------- Preselection (pick ahead of your turn) ----------

def order_headers(client, trio):
    """Headers in draft order: [(name, headers), ...] for picks 1, 2, 3."""
    s = state(client, trio)
    names = {m["user_id"]: m["username"] for m in s["members"]}
    return [(names[o["user_id"]], trio["all"][names[o["user_id"]]]) for o in s["draft"]["order"]]


def preselect(client, trio, headers, **body):
    body.setdefault("wager", 100)
    return client.put(f"/api/groups/{trio['group']['id']}/drafts/current/preselect", json=body, headers=headers)


def test_preselected_pick_is_drafted_when_the_turn_arrives(client, trio):
    start(client, trio)
    (n1, h1), (n2, h2), (n3, h3) = order_headers(client, trio)
    before = balance(client, h2)
    r = preselect(client, trio, h2, kind="prop", player_id="fox", market="player_assists", side="over", wager=150)
    assert r.status_code == 200, r.text
    mine = r.json()["draft"]["your_preselect"]
    assert mine["available"] and mine["label"].startswith("De'Aaron Fox Over 6.5") and mine["wager"] == 150
    # Nobody else can see it.
    assert state(client, trio, "a" if h1 is trio["a"] else ("b" if h1 is trio["b"] else "c"))["draft"]["your_preselect"] is None
    # Pick 1 is made by hand; pick 2 goes in automatically.
    assert pick(client, trio, h1, kind="moneyline", team_abbr="SAS").status_code == 201
    s = state(client, trio)
    p2 = next(p for p in s["draft"]["picks"] if p["n"] == 2)
    assert p2["username"] == n2 and p2["player_name"] == "De'Aaron Fox" and p2["side"] == "over" and p2["wager"] == 150
    assert s["draft"]["current_pick"] == 3 and s["draft"]["current_user_id"] != p2["user_id"]
    assert balance(client, h2) == before - 150
    assert any("auto-drafted their preselected pick" in e["text"] for e in s["activity"])


def test_taken_preselection_is_not_drafted(client, trio):
    start(client, trio)
    (n1, h1), (n2, h2), (n3, h3) = order_headers(client, trio)
    assert preselect(client, trio, h2, kind="prop", player_id="wemby", market="player_rebounds", side="over").status_code == 200
    before = balance(client, h2)
    # Pick 1 takes that exact outcome first.
    assert pick(client, trio, h1, kind="prop", player_id="wemby", market="player_rebounds", side="over").status_code == 201
    s2 = client.get(f"/api/groups/{trio['group']['id']}", headers=h2).json()
    assert s2["draft"]["current_pick"] == 2 and s2["draft"]["your_turn"]          # their turn, on the clock
    assert s2["draft"]["your_preselect"] is None                                  # cleared, not drafted
    assert balance(client, h2) == before
    assert not [p for p in s2["draft"]["picks"] if p["n"] == 2]
    # They can still pick something else as usual.
    assert pick(client, trio, h2, kind="prop", player_id="wemby", market="player_rebounds", side="under").status_code == 201


def test_preselection_shows_unavailable_once_taken_and_rules_hold(client, trio, fake):
    start(client, trio, rounds=2)
    (n1, h1), (n2, h2), (n3, h3) = order_headers(client, trio)
    url = f"/api/groups/{trio['group']['id']}/drafts/current/preselect"
    # Not on your own turn; not an outcome someone already has; wager limits; non-members can't.
    assert preselect(client, trio, h1, kind="moneyline", team_abbr="SAS").status_code == 409
    assert preselect(client, trio, h3, kind="moneyline", team_abbr="SAS", wager=10**9).status_code in (400, 422)
    assert preselect(client, trio, h3, kind="moneyline", team_abbr="SAC").status_code == 200
    assert preselect(client, trio, h2, kind="moneyline", team_abbr="SAC").status_code == 200   # same outcome, both may preselect
    # Pick 1 takes it: pick 2's preselection is skipped; pick 3's now shows as unavailable... (pick 2 is on the clock)
    assert pick(client, trio, h1, kind="moneyline", team_abbr="SAC").status_code == 201
    s3 = client.get(f"/api/groups/{trio['group']['id']}", headers=h3).json()["draft"]["your_preselect"]
    assert s3 and not s3["available"] and "took it" in s3["reason"]
    # Clearing works.
    assert client.delete(url, headers=h3).json()["draft"]["your_preselect"] is None
    assert preselect(client, trio, h3, kind="moneyline", team_abbr="SAC").status_code == 409


def test_preselection_with_worse_odds_is_not_drafted(client, trio, fake):
    start(client, trio)
    (n1, h1), (n2, h2), (n3, h3) = order_headers(client, trio)
    assert preselect(client, trio, h2, kind="prop", player_id="fox", market="player_assists", side="over").status_code == 200
    fake.players[1]["props"]["player_assists"][0]["odds"] = 105     # was +120: worse for them
    assert pick(client, trio, h1, kind="moneyline", team_abbr="SAS").status_code == 201
    s2 = client.get(f"/api/groups/{trio['group']['id']}", headers=h2).json()["draft"]
    assert s2["your_turn"] and s2["your_preselect"] is None and not [p for p in s2["picks"] if p["n"] == 2]


def test_preselection_is_drafted_after_the_previous_turn_times_out_or_is_skipped(client, trio):
    start(client, trio, rounds=1)
    (n1, h1), (n2, h2), (n3, h3) = order_headers(client, trio)
    assert preselect(client, trio, h2, kind="moneyline", team_abbr="SAS").status_code == 200
    assert preselect(client, trio, h3, kind="moneyline", team_abbr="SAC").status_code == 200
    with db_module.SessionLocal() as db:
        db.execute(update(Draft).values(turn_deadline=utcnow() - timedelta(seconds=1)))
        db.commit()
    groups_module.advance_due_drafts(db_module.SessionLocal)
    s = state(client, trio)
    kinds = {p["n"]: (p["kind"], p.get("team_abbr")) for p in s["draft"]["picks"]}
    assert kinds[1][0] == "skip" and kinds[2] == ("moneyline", "SAS") and kinds[3] == ("moneyline", "SAC")
    assert s["draft"]["status"] == "complete" or s["draft"]["current_pick"] is None


def test_skip_turn_only_on_your_own_turn(client, trio):
    start(client, trio)
    (n1, h1), (n2, h2), (n3, h3) = order_headers(client, trio)
    url = f"/api/groups/{trio['group']['id']}/drafts/current/skip"
    assert client.post(url, headers=h2).status_code == 409          # not their turn
    r = client.post(url, headers=h1)
    assert r.status_code == 200 and r.json()["draft"]["current_pick"] == 2
    assert client.post(url, headers=h1).status_code == 409          # can't skip again / someone else's turn
    assert client.get(f"/api/groups/{trio['group']['id']}", headers=h2).json()["draft"]["your_turn"]
