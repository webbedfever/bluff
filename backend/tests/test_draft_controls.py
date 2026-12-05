"""Clearing the next draft's game, sitting out a draft, skipping a pick, special game labels."""

from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
from espn_provider import special_game
from models import CreditTransaction, DraftPick, GroupMember
from tests.test_groups import (  # noqa: F401  (fixtures)
    GAME_ID, app, client, current_headers, fake, state, trio, user,
)


def gid(trio):
    return trio["group"]["id"]


def schedule(client, trio, who="a"):
    return client.post(f"/api/groups/{gid(trio)}/schedule", json={"espn_game_id": GAME_ID}, headers=trio[who])


def participate(client, trio, who, value):
    return client.post(f"/api/groups/{gid(trio)}/schedule/participation", json={"participating": value}, headers=trio[who])


def test_clear_selection_is_leader_only_and_idempotent(client, trio):
    assert schedule(client, trio).status_code == 200
    assert client.delete(f"/api/groups/{gid(trio)}/schedule", headers=trio["b"]).status_code == 403
    cleared = client.delete(f"/api/groups/{gid(trio)}/schedule", headers=trio["a"])
    assert cleared.status_code == 200 and cleared.json()["schedule"] is None
    assert any("cleared the next draft's game" in e["text"] for e in cleared.json()["activity"])
    again = client.delete(f"/api/groups/{gid(trio)}/schedule", headers=trio["a"])
    assert again.status_code == 200 and again.json()["schedule"] is None
    # Everyone sees it cleared.
    assert state(client, trio, "c")["schedule"] is None


def test_add_twice_is_one_selection(client, trio):
    schedule(client, trio)
    schedule(client, trio)
    s = state(client, trio)
    assert s["schedule"]["espn_game_id"] == GAME_ID
    assert sum(1 for e in s["activity"] if e["kind"] == "scheduled") == 1


def test_opt_out_excludes_member_but_keeps_membership(client, trio, outbox):
    d = user(TestClient(client.app), outbox, "Dana")
    assert client.post("/api/groups/join", json={"code": trio["group"]["code"]}, headers=d).status_code == 200
    trio["d"] = d
    trio["all"]["Dana"] = d
    schedule(client, trio)
    out = participate(client, trio, "c", False)
    assert out.status_code == 200
    sched = out.json()["schedule"]
    assert len(sched["opted_out"]) == 1 and sched["participants"] == 3
    assert participate(client, trio, "c", False).status_code == 200      # idempotent
    begun = client.post(f"/api/groups/{gid(trio)}/drafts", json={"rounds": 2}, headers=trio["a"])
    assert begun.status_code == 201, begun.text
    draft = begun.json()["draft"]
    duffy = next(m["user_id"] for m in begun.json()["members"] if m["username"] == "Duffy")
    assert duffy not in [o["user_id"] for o in draft["order"]] and len(draft["order"]) == 3
    assert draft["total_picks"] == 6
    # Still a member, and can't opt back in once it started.
    with db_module.SessionLocal() as s:
        assert s.scalar(select(GroupMember.id).where(GroupMember.user_id == duffy)) is not None
    assert participate(client, trio, "c", True).status_code == 409

    # The draft completes with the 3 participants; Duffy is never on the clock.
    for _ in range(6):
        headers, name = current_headers(client, trio)
        assert name != "Duffy"
        r = client.post(f"/api/groups/{gid(trio)}/drafts/current/skip", headers=headers)
        assert r.status_code == 200, r.text
    assert state(client, trio)["draft"]["status"] == "completed"


def test_opt_outs_reset_when_the_game_changes_or_too_few_remain(client, trio, fake):
    schedule(client, trio)
    participate(client, trio, "b", False)
    participate(client, trio, "c", False)
    too_few = client.post(f"/api/groups/{gid(trio)}/drafts", json={"rounds": 1}, headers=trio["a"])
    assert too_few.status_code == 409 and "at least 2" in too_few.json()["detail"]
    participate(client, trio, "c", True)
    assert state(client, trio)["schedule"]["participants"] == 2
    client.delete(f"/api/groups/{gid(trio)}/schedule", headers=trio["a"])
    schedule(client, trio)
    assert state(client, trio)["schedule"]["opted_out"] == []
    assert participate(client, trio, "a", False).status_code == 200      # the leader can sit out too
    assert client.post(f"/api/groups/{gid(trio)}/drafts", json={"rounds": 1}, headers=trio["a"]).status_code == 201


def test_no_schedule_no_opt_out(client, trio):
    assert participate(client, trio, "b", False).status_code == 409


def test_skip_makes_no_bet_and_only_the_picker_can_skip(client, trio):
    schedule(client, trio)
    client.post(f"/api/groups/{gid(trio)}/drafts", json={"rounds": 1}, headers=trio["a"])
    headers, name = current_headers(client, trio)
    other = next(h for n, h in trio["all"].items() if n != name)
    assert client.post(f"/api/groups/{gid(trio)}/drafts/current/skip", headers=other).status_code == 409
    with db_module.SessionLocal() as s:
        before = s.query(CreditTransaction).count()
    r = client.post(f"/api/groups/{gid(trio)}/drafts/current/skip", headers=headers)
    assert r.status_code == 200
    assert f"{name} skipped pick 1" in [e["text"] for e in r.json()["activity"]]
    with db_module.SessionLocal() as s:
        assert s.query(CreditTransaction).count() == before
        row = s.scalar(select(DraftPick).where(DraftPick.pick_number == 1))
        assert row.kind == "skip" and row.wager == 0 and row.outcome_key is None
    assert r.json()["draft"]["current_pick"] == 2


def test_special_game_labels_from_espn_metadata():
    def label(event, competition):
        result = special_game(event, competition)
        return result and result["label"]

    assert label({"season": {"type": 2}}, {"neutralSite": True, "notes": [{"headline": "NBA Berlin Game 2026"}], "venue": {"address": {"city": "Berlin"}}}) == "NBA Global · Berlin"
    assert label({"season": {"type": 2}}, {"neutralSite": True, "notes": [{"headline": "NBA Mexico City Game 2025"}]}) == "NBA Global · Mexico City"
    assert label({"season": {"type": 2}, "notes": [{"headline": "NBA Cup - Quarterfinals"}]}, {}) == "NBA Cup · Quarterfinal"
    assert label({"season": {"type": 2}, "notes": [{"headline": "NBA Cup - West Group C"}]}, {}) == "NBA Cup"
    assert label({"season": {"type": 5}}, {"notes": [{"headline": "NBA Play-In - East - 7th Place vs 8th Place"}]}) == "Play-In Tournament"
    assert label({"season": {"type": 3}, "notes": [{"headline": "East 1st Round - Game 3"}]}, {}) == "Playoffs - Round 1, Game 3"
    assert label({"season": {"type": 3}, "notes": [{"headline": "NBA Finals - Game 7"}]}, {}) == "NBA Finals, Game 7"
    assert label({"season": {"type": 1}}, {"venue": {"address": {"city": "Toronto", "state": "ON"}}}) == "Preseason"
    # Ordinary games, including Toronto home games and US neutral sites, get nothing.
    assert label({"season": {"type": 2}}, {"notes": [], "venue": {"address": {"city": "Toronto", "state": "ON"}}}) is None
    assert label({"season": {"type": 2}}, {"neutralSite": True, "venue": {"address": {"city": "Las Vegas", "state": "NV"}}}) is None
