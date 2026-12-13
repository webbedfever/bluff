"""Team pages, player profiles, rankings, search, follows, nicknames, standouts — all from fake ESPN data."""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import db as db_module
import moderation
import nba_data
import nba_parse
import nba_rankings
from accounts import router as accounts_router
from models import utcnow
from rate_limit import limiter
from tests import nba_fixtures as fx
from tests.conftest import auth, register
from tests.test_groups import user
from tests.test_game_views import SUMMARY


def warm(max_ticks=2000):
    """Run background ticks until nothing is left to fetch."""
    for _ in range(max_ticks):
        nba_data._last_player_crawl = 0
        if nba_data.tick() is None:
            return
    raise AssertionError("background jobs never settled")


@pytest.fixture()
def nba(monkeypatch, db_url, outbox):
    nba_data.reset()
    calls = []

    def fake_get(url, params=None):
        calls.append(url)
        nba_data.stats["requests"] += 1
        return fx.respond(url, params)

    monkeypatch.setattr(nba_data, "_get", fake_get)
    db_module.init_db(db_url)
    limiter.reset()
    games = []
    depth = {fx.NORMAL.get(t[1], t[1]): fx.depth_chart(t[0]) for t in fx.TEAMS}
    nba_data.configure(games=lambda: games, standings=fx.standings, depth_charts=lambda: depth,
                       session_factory=db_module.SessionLocal)
    app = FastAPI()
    app.include_router(accounts_router)
    app.include_router(nba_data.router)
    yield {"client": TestClient(app), "calls": calls, "games": games}
    nba_data.reset()
    nba_data._session_factory = None
    db_module.get_engine().dispose()


def test_background_fetch_fills_everything_with_few_requests(nba):
    warm()
    players = len(nba_data.known_player_ids())
    # teams 1 + league 1 + team stats 1 + news 1 + rosters 30 + schedules 30 + 3 per player + 1 past season
    assert len(nba["calls"]) == 1 + 1 + 1 + 1 + 30 + 30 + 3 * players + 1
    assert nba_data.next_job() is None
    before = len(nba["calls"])
    c = nba["client"]
    for abbr in ("MEM", "LAL", "GSW"):
        assert c.get(f"/api/nba/teams/{abbr}").status_code == 200
    assert c.get("/api/nba/players/3945274").status_code == 200
    assert c.get("/api/search/index").status_code == 200
    assert len(nba["calls"]) == before   # pages never call the provider


def test_saved_cache_survives_a_restart(nba):
    warm()
    assert nba_data.flush(force=True) > 60          # saved in one batch (at shutdown, or while the database is awake)
    nba_data.reset()
    assert nba_data.get("teams") is None
    assert nba_data.load_from_db(db_module.SessionLocal) > 60
    assert len(nba_data.teams()) == 30 and nba_data.next_job() is None


def test_all_30_team_pages(nba):
    warm()
    c = nba["client"]
    listing = c.get("/api/nba/teams").json()["teams"]
    assert len(listing) == 30
    # ESPN's standings call them "Eastern" and "Western" (what the live API returns).
    assert {t["conference"] for t in listing} == {"Eastern", "Western"}
    assert sum(t["conference"] == "Eastern" for t in listing) == 15
    for team in listing:
        page = c.get(f"/api/nba/teams/{team['abbr']}").json()
        assert page["team"]["name"] == team["name"] and page["roster"], team["abbr"]
        assert page["team"]["color"] and page["recent"] and page["upcoming"]
    mem = c.get("/api/nba/teams/mem").json()
    assert mem["team"]["division"] == "Southwest" and mem["team"]["record"] == "14-8"
    assert mem["leaders"]["pts"]["name"] == "Jaren Jackson Jr."
    boozer = next(p for p in mem["roster"] if p["name"] == "Cameron Boozer")
    assert boozer["positions"] == ["PF", "C"] and boozer["injury"]["status"] == "Out"
    assert [a["headline"] for a in mem["news"]] == ["Grizzlies win third straight"]
    stats = {s["key"]: s for s in mem["team_stats"]}
    assert stats["ppg"]["value"] and stats["opp_ppg"]["value"] and stats["fg3_pct"]["bar"] is True
    assert stats["ppg"]["bar"] is False and stats["ortg"]["calculated"] is True
    assert all(1 <= s["rank"] <= 30 and s["of"] == 30 for s in mem["team_stats"])
    assert c.get("/api/nba/teams/XYZ").status_code == 404


def test_player_profile_views_ranks_and_draft(nba):
    warm()
    c = nba["client"]
    luka = c.get("/api/nba/players/3945274").json()
    assert luka["name"] == "Luka Doncic" and luka["team"]["abbr"] == "LAL" and luka["positions"] == ["PG", "SG"]
    assert luka["views"]["current"]["stats"]["pts"] == 36.3
    assert luka["views"]["current"]["ranks"]["pts"] == {"rank": 1, "of": luka["views"]["current"]["ranks"]["pts"]["of"]}
    assert luka["draft"] == {"year": 2018, "round": 1, "overall": 3, "pick_in_round": 3, "team": "ATL", "text": "2018: Rd 1, Pk 3 (ATL)"}
    assert [s["label"] for s in luka["views"]["seasons"]] == ["2025-26", "2026-27"]
    assert luka["views"]["seasons"][0]["ranks_ready"] is True
    last5 = luka["views"]["last5"]
    assert last5["stats"]["gp"] == 5 and last5["stats"]["pts"] == 24.0       # 26,25,24,23,22 (newest first)
    assert "ranks" not in last5
    last = luka["views"]["last"]                                             # the "Last N" filter: 2 to 20 games
    assert (last["min"], last["default"]) == (2, 5) and last["max"] == min(20, len(last["games"])) == len(last["by_count"]) + 1
    assert last["by_count"]["5"] == last5["stats"]                           # Last 5 is the same numbers as before
    assert last["by_count"]["2"]["gp"] == 2 and last["by_count"]["2"]["pts"] == 25.5
    assert luka["views"]["current"]["stats"]["ts_pct"] == nba_parse.true_shooting(36.3, 25.5, 9.7)

    jokic = c.get("/api/nba/players/3112335").json()
    assert jokic["draft"]["round"] == 2 and jokic["draft"]["overall"] == 41 and jokic["draft"]["pick_in_round"] == 11
    assert jokic["views"]["current"]["ranks"]["ast"]["rank"] == 1 and jokic["views"]["current"]["ranks"]["reb"]["rank"] == 1
    murray = c.get("/api/nba/players/4594326").json()
    assert murray["draft"] is None and murray["draft_listed"] is False
    # Boozer has played 4 of ~21 games: not qualified for leaderboards.
    boozer = c.get("/api/nba/players/5041935").json()
    assert boozer["views"]["current"]["ranks"] is None
    assert c.get("/api/nba/players/123").status_code == 404


def test_rankings_qualification_and_ties():
    table = {
        "a": {"gp": 20, "pts": 30.0, "fgm": 10, "fga": 20, "fg_pct": 50.0},
        "b": {"gp": 20, "pts": 30.0, "fgm": 2, "fga": 3, "fg_pct": 66.7},
        "c": {"gp": 20, "pts": 25.0, "fgm": 9, "fga": 20, "fg_pct": 45.0},
        "d": {"gp": 5, "pts": 50.0, "fgm": 20, "fga": 30, "fg_pct": 66.7},
    }
    ranks = nba_rankings.rank_table(table)
    assert ranks["a"]["pts"]["rank"] == ranks["b"]["pts"]["rank"] == 1 and ranks["c"]["pts"]["rank"] == 3
    assert "d" not in ranks                       # 5 of 20 games: not qualified
    assert "fg_pct" not in ranks["b"]             # 40 made FGs over 20 games is below the prorated 73
    assert ranks["a"]["fg_pct"]["rank"] == 1


def test_career_ranks_wait_for_league_coverage(nba):
    warm()
    luka = nba["client"].get("/api/nba/players/3945274").json()
    assert luka["views"]["career"]["ranks_ready"] is True
    assert luka["views"]["career"]["ranks"]                 # 450 games: qualifies
    murray = nba["client"].get("/api/nba/players/4594326").json()
    assert murray["views"]["career"]["ranks"] is None      # 90 games: not ranked


def test_uncached_profile_is_queued_not_fetched(nba):
    for _ in range(64):   # teams, league, stats, news, rosters, schedules only
        nba_data.tick()
    calls = len(nba["calls"])
    page = nba["client"].get("/api/nba/players/3136193").json()
    assert page["profile_ready"] is False and page["name"] == "Devin Booker"
    assert len(nba["calls"]) == calls                      # no request from the page
    assert nba_data.tick() == "player:3136193"             # but it's fetched next


def test_search_index_and_popularity(nba):
    warm()
    c = nba["client"]
    index = c.get("/api/search/index").json()
    assert len(index["teams"]) == 30 and any(p[1] == "Jaren Jackson Jr." and p[3] == "PF/C" for p in index["players"])
    assert len({p[0] for p in index["players"]}) == len(index["players"])
    default = c.get("/api/nba/popular-players").json()
    assert default["source"] == "default" and [p["name"] for p in default["players"]] == ["Luka Doncic", "Victor Wembanyama", "Nikola Jokic"]
    for _ in range(6):
        c.post("/api/search/click", json={"kind": "player", "target_id": "4277961"})
        c.post("/api/search/click", json={"kind": "player", "target_id": "3136193"})
        c.post("/api/search/click", json={"kind": "player", "target_id": "5041935"})
    popular = c.get("/api/nba/popular-players").json()
    assert popular["source"] == "searches" and {p["id"] for p in popular["players"]} == {"4277961", "3136193", "5041935"}
    assert c.post("/api/search/click", json={"kind": "player", "target_id": "nope"}).status_code == 204


def test_follows_and_private_nicknames(nba, outbox):
    warm()
    c = nba["client"]
    me = user(c, outbox, "Carlos")
    other = user(TestClient(c.app), outbox, "Caleb")
    assert c.put("/api/nicknames/4277961", json={"nickname": "Trip"}, headers=me).status_code == 409   # follow first
    r = c.put("/api/follows", json={"kind": "player", "target_id": "4277961", "on": True}, headers=me)
    assert r.status_code == 200 and r.json()["follows"][0]["name"] == "Jaren Jackson Jr."
    assert c.put("/api/follows", json={"kind": "team", "target_id": "mem", "on": True}, headers=me).json()["follows"][1]["id"] == "MEM"
    ok = c.put("/api/nicknames/4277961", json={"nickname": "Trip 🐻"}, headers=me)
    assert ok.status_code == 200 and ok.json()["nicknames"] == {"4277961": "Trip 🐻"}
    bad = c.put("/api/nicknames/4277961", json={"nickname": "sh1t head"}, headers=me)
    assert bad.status_code == 422 and "isn't allowed" in bad.json()["detail"]
    theirs = c.get("/api/follows", headers=other).json()
    assert theirs["follows"] == [] and theirs["nicknames"] == {}
    # The official name never changes for anyone.
    assert c.get("/api/nba/players/4277961").json()["name"] == "Jaren Jackson Jr."
    off = c.put("/api/follows", json={"kind": "player", "target_id": "4277961", "on": False}, headers=me).json()
    assert off["nicknames"] == {} and len(off["follows"]) == 1
    assert c.put("/api/follows", json={"kind": "team", "target_id": "XX", "on": True}, headers=me).status_code == 404
    assert c.get("/api/follows").status_code == 401


def test_nickname_filter():
    for good in ("Trip", "Wemby 👽", "The Joker 🃏", "Big Memphis", "Dickey", "hell yeah"):
        assert moderation.problem(good) is None, good
    for bad in ("sh1t", "b!tch", "f.u.c.k", "fuuuuck", "n1gg4", "🖕", "KKK", "x" * 30, "www.spam.com"):
        assert moderation.problem(bad), bad
    assert moderation.clean("  Tr\u202eip ") == "Trip"     # hidden direction-flipping characters are removed


def test_standouts_are_found_once_from_final_box_scores(nba):
    warm()
    final = {**SUMMARY, "header": {"competitions": [{"status": {"type": {"state": "post", "completed": True}}, "competitors": SUMMARY["header"]["competitions"][0]["competitors"]}]}}
    final["boxscore"] = {"players": [{"team": {"id": "29", "abbreviation": "MEM"}, "statistics": [{
        "names": ["MIN", "FG", "3PT", "FT", "OREB", "DREB", "REB", "AST", "STL", "BLK", "TO", "PF", "+/-", "PTS"],
        "athletes": [
            {"athlete": {"id": "4277961", "displayName": "Jaren Jackson Jr."}, "stats": ["36", "17-24", "5-8", "6-6", "1", "8", "9", "2", "1", "4", "1", "3", "+12", "45"]},
            {"athlete": {"id": "1", "displayName": "Role Player"}, "stats": ["20", "3-8", "1-3", "0-0", "0", "2", "2", "1", "0", "0", "1", "2", "-3", "7"]},
        ]}]}]}
    nba["games"].append({"id": "401777001", "status_state": "final", "date": utcnow().date().isoformat(),
                         "home_abbreviation": "MEM", "visitor_abbreviation": "LAL"})
    assert nba_data.scan_standouts(db_module.SessionLocal, summary_for=lambda g: final) == 1
    nba_data._standouts_seen.clear()
    assert nba_data.scan_standouts(db_module.SessionLocal, summary_for=lambda g: final) == 0   # no duplicates
    items = nba["client"].get("/api/nba/standouts").json()["standouts"]
    assert len(items) == 1 and items[0]["headline"] == "45 points on 17-24 shooting" and items[0]["opponent"] == "LAL"
    assert items[0]["statline"] == "45 PTS, 84% TS, 4 BLK, 9 REB"
    assert nba_data.get("game:401777001")["box"]        # kept for the player's Last Game view


def test_live_player_from_the_game_cache(nba, monkeypatch):
    warm()
    live = {**SUMMARY}
    live["plays"] = SUMMARY["plays"] + [
        {"id": "9", "text": "Jaren Jackson Jr. blocks LeBron James's layup", "period": {"number": 1}, "clock": {"displayValue": "10:00"},
         "team": {"id": "29"}, "participants": [{"athlete": {"id": "4277961"}}, {"athlete": {"id": "1966"}}]},
    ]
    live["boxscore"] = {"players": [{"team": {"id": "29", "abbreviation": "MEM"}, "statistics": [{
        "names": ["MIN", "PTS", "REB"], "athletes": [{"athlete": {"id": "4277961", "displayName": "Jaren Jackson Jr."}, "stats": ["6", "4", "2"]},
                                                     {"athlete": {"id": "5041935", "displayName": "Cameron Boozer"}, "didNotPlay": True, "reason": "INJURY", "stats": []}]}]}]}
    monkeypatch.setattr(nba_data, "get_cached_espn_summary", lambda gid: live)
    nba["games"].append({"id": "401777002", "status_state": "in_progress", "period": 1, "time": "9:30",
                         "home_abbreviation": "MEM", "visitor_abbreviation": "LAL", "home_team_score": 12, "visitor_team_score": 10})
    c = nba["client"]
    jjj = c.get("/api/nba/players/4277961/live").json()["live"]
    assert jjj["state"] == "playing" and jjj["stats"]["PTS"] == "4"
    assert [p["text"] for p in jjj["plays"]] == ["Jaren Jackson Jr. blocks LeBron James's layup"]
    assert c.get("/api/nba/players/5041935/live").json()["live"]["state"] == "dnp"
    assert c.get("/api/nba/players/3945274/live").json()["live"]["state"] == "bench"     # Lakers: in the game, not in the box score yet
    assert c.get("/api/nba/players/3112335/live").json()["live"] is None                # Nuggets aren't playing
