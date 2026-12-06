"""
Slips: singles and parlays, the payout formula, settlement 90 seconds after a
verified final, Cash Out / Dismiss, the 48-hour auto-claim, notifications and
the credits ledger. Same fake games and lines as test_groups (no API calls).
"""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update

import credits
import db as db_module
import game_data
import settlement
import slips
from accounts import router as accounts_router
from groups import router as groups_router
from models import CreditTransaction, GameFinal, Notification, Slip, SlipLeg, SoloBet, User, utcnow
from rate_limit import limiter
from social import router as social_router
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
    db_module.init_db(db_url)
    limiter.reset()
    test_app = FastAPI()
    for router in (accounts_router, groups_router, slips.router, social_router):
        test_app.include_router(router)
    yield test_app
    db_module.get_engine().dispose()


@pytest.fixture()
def client(app):
    return TestClient(app)


def leg(**values):
    body = {"espn_game_id": GAME_ID}
    body.update(values)
    return body


REB_OVER = dict(kind="prop", player_id="wemby", market="player_rebounds", side="over")     # -115, 12 reb: won
PTS_OVER = dict(kind="prop", player_id="wemby", market="player_points", side="over")       # +110, 20 pts: lost
SAB_PUSH = dict(kind="prop", player_id="sabonis", market="player_rebounds", side="over")   # 12.0 line, 12: push
FOX_DNP = dict(kind="prop", player_id="fox", market="player_assists", side="over")         # didn't play: void
SAS_ML = dict(kind="moneyline", team_abbr="SAS")                                           # -1000, SAS wins


def balance(client, headers):
    return client.get("/api/auth/me", headers=headers).json()["balance"]


def give(client, headers, amount):
    me = client.get("/api/auth/me", headers=headers).json()
    with db_module.SessionLocal() as s:
        credits.apply_credit(s, me["id"], amount, "admin_adjustment", "test", f"test-give:{me['id']}:{amount}")
        s.commit()


def parlay(client, headers, stake, *legs, key=None):
    body = {"mode": "parlay", "stake": stake, "legs": [leg(**l) for l in legs]}
    if key:
        body["client_key"] = key
    return client.post("/api/slips", json=body, headers=headers)


def singles(client, headers, *legs):
    return client.post("/api/slips", json={"mode": "singles", "legs": [leg(**l) for l in legs]}, headers=headers)


def finish_game(fake, *, aged=True):
    fake.summary = final_summary(118, 104, {
        "5104157": ["34", "20", "12", "3", "1", "4"],
        "3155942": ["36", "18", "12", "9", "1", "0"],
        "4066259": [],
    })
    with db_module.SessionLocal() as s:
        s.execute(update(SlipLeg).values(game_start=utcnow() - timedelta(hours=3)))
        s.execute(update(SoloBet).values(game_start=utcnow() - timedelta(hours=3)))
        s.commit()


def age_final(seconds=120):
    with db_module.SessionLocal() as s:
        s.execute(update(GameFinal).values(first_final_at=utcnow() - timedelta(seconds=seconds)))
        s.commit()


# ---------- The payout formula ----------

def test_payout_formula():
    one = slips.calculate(100, [-110])
    assert one["payout"] == 190 and one["multiplier"] == 1.0          # a single pays what it always did
    three = slips.calculate(100, [-110, -110, -110])
    assert (three["base"], three["boosted"], three["profit"], three["payout"]) == (270, 459, 459, 559)
    assert not three["capped"] and three["cap"] == 595
    favorites = slips.calculate(100, [-500] * 8)
    assert favorites["boosted"] == 880 and favorites["profit"] == 329 and favorites["capped"]   # never more than a real parlay
    dogs = slips.calculate(100, [200, 200])
    assert dogs["profit"] == 500 and dogs["cap"] == 800                 # 400 × 1.25
    assert slips.calculate(100, [])["void"] is True
    assert [slips.MULTIPLIERS[n] for n in range(1, 9)] == [100, 125, 170, 250, 325, 400, 475, 550]


# ---------- Placing ----------

def test_singles_and_parlays_take_stakes_through_the_ledger(client, outbox):
    me = user(client, outbox, "Carlos")
    give(client, me, 1000)
    start = balance(client, me)
    r = singles(client, me, {**REB_OVER, "wager": 100, "expected_line": 10.5, "expected_odds": -115}, {**SAS_ML, "wager": 50})
    assert r.status_code == 201, r.text
    assert [s["legs_count"] for s in r.json()["slips"]] == [1, 1] and balance(client, me) == start - 150
    p = parlay(client, me, 200, PTS_OVER, SAB_PUSH, FOX_DNP)
    assert p.status_code == 201, p.text
    slip = p.json()["slips"][0]
    assert slip["legs_count"] == 3 and slip["potential"]["multiplier"] == 1.7 and slip["status"] == "pending"
    assert balance(client, me) == start - 350
    with db_module.SessionLocal() as s:
        wagers = s.scalars(select(CreditTransaction).where(CreditTransaction.kind == "wager")).all()
        assert sorted(t.amount for t in wagers) == [-200, -100, -50]
        assert all(t.description.startswith("Slip #") for t in wagers)
    mine = client.get("/api/slips", headers=me).json()
    assert len(mine["slips"]) == 3 and mine["record"]["open_count"] == 3 and mine["record"]["open_stake"] == 350
    # No way to take a confirmed slip back.
    assert client.delete(f"/api/slips/{slip['id']}", headers=me).status_code == 405
    assert client.post(f"/api/slips/{slip['id']}/claim", headers=me).status_code == 409


def test_slip_rules_are_checked_on_the_server(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    give(client, me, 1000)
    nine = [REB_OVER, {**REB_OVER, "side": "under"}, PTS_OVER, {**PTS_OVER, "side": "under"}, FOX_DNP,
            {**FOX_DNP, "side": "under"}, SAB_PUSH, {**SAB_PUSH, "side": "under"}, SAS_ML]
    assert parlay(client, me, 100, *nine).status_code == 422                      # max 8 legs
    assert parlay(client, me, 40, SAS_ML).status_code == 422                       # stake limits
    assert parlay(client, me, 100, SAS_ML, SAS_ML).json()["detail"]["errors"][0]["code"] == "duplicate"
    moved = parlay(client, me, 100, {**PTS_OVER, "expected_line": 24.5, "expected_odds": 120})
    assert moved.json()["detail"]["errors"][0]["code"] == "odds_changed"
    sneaky = client.post("/api/slips", json={"mode": "parlay", "stake": 100, "multiplier": 99, "legs": [leg(**SAS_ML)]}, headers=me)
    assert sneaky.status_code == 422                                              # the browser can't send its own multiplier
    start = balance(client, me)
    first = parlay(client, me, 100, SAS_ML, REB_OVER, key="abc123")
    again = parlay(client, me, 100, SAS_ML, REB_OVER, key="abc123")               # Confirm pressed twice
    assert first.status_code == 201 and again.json()["repeat"] is True
    assert again.json()["slips"][0]["id"] == first.json()["slips"][0]["id"] and balance(client, me) == start - 100
    dup = parlay(client, me, 100, SAS_ML)
    assert dup.json()["detail"]["errors"][0]["code"] == "duplicate"               # same pick can't be stacked on another slip
    fake.start = utcnow() - timedelta(minutes=10)
    assert "started" in parlay(client, me, 100, PTS_OVER).json()["detail"]["errors"][0]["message"]


# ---------- Settling, claiming ----------

def test_settles_after_90_seconds_and_pays_on_cash_out(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    give(client, me, 1000)
    won = parlay(client, me, 100, REB_OVER, SAS_ML, SAB_PUSH).json()["slips"][0]["id"]    # push drops out: 2 legs count
    lost = parlay(client, me, 100, PTS_OVER, {**FOX_DNP, "side": "under"}).json()["slips"][0]["id"]
    void = singles(client, me, {**FOX_DNP, "wager": 100}).json()["slips"][0]["id"]
    after_bets = balance(client, me)
    finish_game(fake)

    assert settlement.settle_due(db_module.SessionLocal) == 0        # final just seen: wait 90 seconds
    age_final(60)
    assert settlement.settle_due(db_module.SessionLocal) == 0
    age_final(95)
    assert settlement.settle_due(db_module.SessionLocal) == 6
    assert settlement.settle_due(db_module.SessionLocal) == 0        # never twice
    assert balance(client, me) == after_bets                         # nothing paid until Cash Out

    slips_now = {s["id"]: s for s in client.get("/api/slips", headers=me).json()["slips"]}
    w = slips_now[won]
    assert w["status"] == "won" and w["action"] == "cashout" and w["payout"] == 205 and w["net"] == 105
    calc = w["calc"]
    assert (calc["legs"], calc["base"], calc["multiplier"], calc["boosted"], calc["profit"], calc["capped"]) == (2, 96, 1.25, 120, 105, True)
    assert [l["status"] for l in w["legs"]] == ["won", "won", "push"] and w["legs"][0]["actual"] == "12"
    assert slips_now[lost]["status"] == "lost" and slips_now[lost]["action"] == "dismiss" and slips_now[lost]["net"] == -100
    assert slips_now[void]["status"] == "void" and slips_now[void]["payout"] == 100

    r = client.post(f"/api/slips/{won}/claim", headers=me)
    assert r.status_code == 200 and r.json()["balance"] == after_bets + 205
    assert client.post(f"/api/slips/{won}/claim", headers=me).status_code == 409   # no second cash out
    assert client.post(f"/api/slips/{lost}/claim", headers=me).json()["slip"]["claim_kind"] == "dismiss"
    assert balance(client, me) == after_bets + 205                                 # dismissing costs nothing more

    other = user(TestClient(client.app), outbox, "Caleb")
    assert client.post(f"/api/slips/{void}/claim", headers=other).status_code == 404   # only the owner

    with db_module.SessionLocal() as s:   # the void slip was never claimed: after 48 hours it claims itself
        s.execute(update(Slip).where(Slip.id == void).values(claim_deadline=utcnow() - timedelta(minutes=1)))
        s.commit()
    settlement.slip_jobs(db_module.SessionLocal)
    assert balance(client, me) == after_bets + 205 + 100
    history = client.get("/api/slips/history", headers=me).json()
    kinds = {s["id"]: s["claim_kind"] for s in history["slips"]}
    assert kinds == {won: "cashout", lost: "dismiss", void: "auto"}
    assert history["record"]["won"] == 1 and history["record"]["lost"] == 1
    # Slip History and the credits history agree.
    tx = client.get("/api/credits/transactions", headers=me).json()
    tx = tx["transactions"] if isinstance(tx, dict) else tx
    slip_tx = sorted(t["amount"] for t in tx if "Slip #" in t["description"])
    assert slip_tx == [-100, -100, -100, 100, 205]
    assert balance(client, me) == 300 + 1000 + sum(slip_tx)


def test_outcome_notifications(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    give(client, me, 1000)
    a = singles(client, me, {**REB_OVER, "wager": 100}).json()["slips"][0]["id"]
    finish_game(fake)
    settlement.settle_due(db_module.SessionLocal)
    age_final(95)
    settlement.settle_due(db_module.SessionLocal)
    items = client.get("/api/inbox", headers=me).json()["items"]
    ready = [n for n in items if n["kind"] == "slip_ready"]
    assert len(ready) == 1 and ready[0]["link"] == f"#predictions/slip/{a}" and "won" in ready[0]["title"]
    settlement.slip_jobs(db_module.SessionLocal)
    assert sum(1 for n in client.get("/api/inbox", headers=me).json()["items"] if n["kind"].startswith("slip")) == 1


def test_several_finished_slips_get_one_summary_and_none_if_claimed(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    give(client, me, 1000)
    ids = [s["id"] for s in singles(client, me, {**REB_OVER, "wager": 100}, {**PTS_OVER, "wager": 100}, {**SAS_ML, "wager": 100}).json()["slips"]]
    finish_game(fake)
    settlement.settle_due(db_module.SessionLocal)
    age_final(95)
    settlement.settle_due(db_module.SessionLocal)
    assert not [n for n in client.get("/api/inbox", headers=me).json()["items"] if n["kind"].startswith("slip")]   # batching
    with db_module.SessionLocal() as s:
        s.execute(update(Slip).values(settled_at=utcnow() - timedelta(minutes=30)))
        s.commit()
    settlement.slip_jobs(db_module.SessionLocal)
    settlement.slip_jobs(db_module.SessionLocal)
    notes = [n for n in client.get("/api/inbox", headers=me).json()["items"] if n["kind"].startswith("slip")]
    assert len(notes) == 1 and notes[0]["kind"] == "slip_summary" and notes[0]["link"] == "#predictions" and "3" in notes[0]["body"]

    # Someone who claims everything before the summary would go out gets nothing.
    other = user(TestClient(client.app), outbox, "Caleb")
    give(client, other, 1000)
    fake.summary = None
    fake.start = utcnow() + timedelta(hours=2)
    with db_module.SessionLocal() as s:
        s.query(GameFinal).delete()
        s.commit()
    theirs = [s["id"] for s in singles(client, other, {**REB_OVER, "side": "under", "wager": 100}, {**FOX_DNP, "side": "under", "wager": 100}).json()["slips"]]
    finish_game(fake)
    settlement.settle_due(db_module.SessionLocal)
    age_final(95)
    settlement.settle_due(db_module.SessionLocal)
    for slip_id in theirs:
        assert client.post(f"/api/slips/{slip_id}/claim", headers=other).status_code == 200
    with db_module.SessionLocal() as s:
        s.execute(update(Slip).values(settled_at=utcnow() - timedelta(minutes=30)))
        s.commit()
    settlement.slip_jobs(db_module.SessionLocal)
    assert not [n for n in client.get("/api/inbox", headers=other).json()["items"] if n["kind"].startswith("slip")]


def test_slip_detail_and_preferences(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    slip_id = singles(client, me, {**REB_OVER, "wager": 100}).json()["slips"][0]["id"]
    detail = client.get(f"/api/slips/{slip_id}", headers=me).json()
    assert detail["legs"][0]["plays"] == [] and detail["legs"][0]["stat"] == "REB"
    assert client.get(f"/api/slips/{slip_id}", headers=user(TestClient(client.app), outbox, "Caleb")).status_code == 404
    # Turning slip outcome notifications off keeps them out of the Inbox.
    client.put("/api/settings/notifications", json={"prefs": {"slip_outcomes": {"inbox": False}}}, headers=me)
    finish_game(fake)
    settlement.settle_due(db_module.SessionLocal)
    age_final(95)
    settlement.settle_due(db_module.SessionLocal)
    assert not [n for n in client.get("/api/inbox", headers=me).json()["items"] if n["kind"].startswith("slip")]
    with db_module.SessionLocal() as s:
        assert s.get(Slip, slip_id).notified_at is not None     # handled (not retried every pass)


def test_legacy_predictions_still_settle_and_show_in_history(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    me_id = client.get("/api/auth/me", headers=me).json()["id"]
    with db_module.SessionLocal() as s:
        s.add(SoloBet(user_id=me_id, kind="moneyline", espn_game_id=GAME_ID, home_abbr="SAS", away_abbr="SAC",
                      home_name="Spurs", away_name="Kings", outcome_key="ml:SAS", team_abbr="SAS", odds=-1000,
                      wager=50, status="pending", game_start=utcnow()))
        s.commit()
    finish_game(fake)
    settlement.settle_due(db_module.SessionLocal)
    age_final(95)
    assert settlement.settle_due(db_module.SessionLocal) == 1
    history = client.get("/api/slips/history", headers=me).json()
    assert history["legacy"][0]["status"] == "won" and history["legacy"][0]["payout"] == 55


def test_claiming_all_but_one_before_the_summary_sends_that_ones_own_notification(client, outbox, fake):
    me = user(client, outbox, "Carlos")
    give(client, me, 1000)
    ids = [s["id"] for s in singles(client, me, {**REB_OVER, "wager": 100}, {**PTS_OVER, "wager": 100}, {**SAS_ML, "wager": 100}).json()["slips"]]
    finish_game(fake)
    settlement.settle_due(db_module.SessionLocal)
    age_final(95)
    settlement.settle_due(db_module.SessionLocal)
    settlement.slip_jobs(db_module.SessionLocal)          # still inside the batching wait: nothing yet
    for slip_id in ids[:2]:
        assert client.post(f"/api/slips/{slip_id}/claim", headers=me).status_code == 200
    settlement.slip_jobs(db_module.SessionLocal)
    settlement.slip_jobs(db_module.SessionLocal)
    notes = [n for n in client.get("/api/inbox", headers=me).json()["items"] if n["kind"].startswith("slip")]
    assert len(notes) == 1 and notes[0]["kind"] == "slip_ready" and notes[0]["link"] == f"#predictions/slip/{ids[2]}"
