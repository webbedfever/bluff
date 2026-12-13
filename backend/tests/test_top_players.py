"""Today's Top Players: ranking on real box scores (ESPN, Dec 10-11, 2026), today-only, live, ties, few games."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import nba_data

DATA = json.loads((Path(__file__).parent / "data" / "real_box_dec_10_11.json").read_text())
GAMES = {  # tip-off times (UTC) of the three real games
    "401937107": ("2026-12-11T00:00:00Z", "CHA", "NY"),    # Dec 10, 7:00 pm ET
    "401937110": ("2026-12-11T00:30:00Z", "BKN", "NO"),    # Dec 10, 7:30 pm ET
    "401909456": ("2026-12-12T00:30:00Z", "BOS", "SA"),    # Dec 11
}


def summary(game_id, states=None):
    """An ESPN-shaped summary for one game, from the saved real lines."""
    teams = {}
    for row in DATA["rows"]:
        if row[0] != game_id:
            continue
        teams.setdefault(row[1], []).append({"athlete": {"id": f"{row[1]}-{row[2]}", "displayName": row[2]}, "stats": row[3:]})
    return {"boxscore": {"players": [{"team": {"abbreviation": abbr},
                                      "statistics": [{"names": DATA["names"], "athletes": athletes}]} for abbr, athletes in teams.items()]}}


def scoreboard(state="final", period=4, clock="0:00"):
    return [{"id": gid, "status_state": state, "scheduled_start": start, "home_abbreviation": home,
             "visitor_abbreviation": away, "period": period, "time": clock} for gid, (start, home, away) in GAMES.items()]


@pytest.fixture
def games():
    current = {"list": scoreboard()}
    nba_data.configure(games=lambda: current["list"])
    yield current
    nba_data.configure(games=lambda: [])


DEC_10_NIGHT = datetime(2026, 12, 11, 4, 30, tzinfo=timezone.utc)   # 11:30 pm ET on Dec 10


def test_top_three_of_the_day_use_efficiency_not_just_points(games):
    top = nba_data.top_players(now=DEC_10_NIGHT, summary_for=summary)
    names = [p["name"] for p in top["players"]]
    assert top["date"] == "2026-12-10" and len(names) == 3
    assert names == ["Karl-Anthony Towns", "Zion Williamson", "Danny Wolf"]
    # Randle scored 32 (more than Wolf's 21) but on 13-24 shooting with 5 turnovers: efficiency counts.
    all_ranked = nba_data.top_players(n=10, now=DEC_10_NIGHT, summary_for=summary)["players"]
    order = [p["name"] for p in all_ranked]
    assert order.index("Danny Wolf") < order.index("Julius Randle")
    # Highlights are the impressive parts, not only points/rebounds/assists.
    wolf = next(p for p in all_ranked if p["name"] == "Danny Wolf")
    assert "6 3PM" in wolf["statline"] and "TS" in wolf["statline"]
    assert all(p["date"] == "2026-12-10" and not p["live"] for p in top["players"])


def test_previous_days_never_appear(games):
    names = {p["name"] for p in nba_data.top_players(n=50, now=DEC_10_NIGHT, summary_for=summary)["players"]}
    assert "Victor Wembanyama" not in names                         # his game was Dec 11
    after_midnight = datetime(2026, 12, 11, 7, 0, tzinfo=timezone.utc)   # 2 am ET: still Dec 10's slate
    assert nba_data.top_players(now=after_midnight, summary_for=summary)["date"] == "2026-12-10"
    next_day = datetime(2026, 12, 12, 4, 0, tzinfo=timezone.utc)
    top = nba_data.top_players(now=next_day, summary_for=summary)
    assert top["date"] == "2026-12-11" and top["players"][0]["name"] == "Victor Wembanyama"
    assert {p["game_id"] for p in top["players"]} == {"401909456"}


def test_live_games_count_and_say_live(games):
    games["list"] = scoreboard(state="in_progress", period=3, clock="5:12")
    top = nba_data.top_players(now=DEC_10_NIGHT, summary_for=summary)
    assert top["players"][0]["live"] and top["players"][0]["clock"] == "Q3 5:12"
    assert top["games_started"] == 2 and top["games_final"] == 0


def test_no_duplicates_and_fewer_than_three(games):
    one = {"names": DATA["names"], "rows": [r for r in DATA["rows"] if r[2] in ("Karl-Anthony Towns", "Josh Hart")]}
    def tiny(game_id):
        teams = {}
        for row in one["rows"]:
            if row[0] == game_id:
                teams.setdefault(row[1], []).append({"athlete": {"id": "same-id" if row[2] == "Karl-Anthony Towns" else "hart", "displayName": row[2]}, "stats": row[3:]})
        return {"boxscore": {"players": [{"team": {"abbreviation": a}, "statistics": [{"names": one["names"], "athletes": x}]} for a, x in teams.items()]}} if teams else None
    top = nba_data.top_players(now=DEC_10_NIGHT, summary_for=tiny)
    assert [p["name"] for p in top["players"]] == ["Karl-Anthony Towns", "Josh Hart"]
    assert len({p["player_id"] for p in top["players"]}) == len(top["players"])


def test_no_games_and_not_started(games):
    games["list"] = []
    assert nba_data.top_players(now=DEC_10_NIGHT, summary_for=summary) == {
        "date": "2026-12-10", "games_today": 0, "games_started": 0, "games_final": 0, "players": []}
    games["list"] = scoreboard(state="pre")
    top = nba_data.top_players(now=DEC_10_NIGHT, summary_for=summary)
    assert top["games_today"] == 2 and top["games_started"] == 0 and top["players"] == []


def test_defense_and_rare_feats_can_rank():
    base = {"MIN": "34", "PTS": "12", "FG": "5-9", "3PT": "0-1", "FT": "2-2", "REB": "9", "AST": "3", "TO": "1",
            "STL": "1", "BLK": "1", "OREB": "2", "DREB": "7", "PF": "2"}
    defensive = {**base, "STL": "5", "BLK": "5"}
    assert nba_data.impact(defensive)["score"] > nba_data.impact({**base, "PTS": "22", "FG": "9-17"})["score"]
    assert nba_data.impact(defensive)["bonus"] > 0 and nba_data.headline_for(defensive) == "5 steals, 5 blocks"
    triple = {**base, "PTS": "15", "REB": "12", "AST": "11"}
    assert nba_data.impact(triple)["bonus"] == 3 and nba_data.headline_for(triple) == "Triple-double"
    sloppy = {**base, "PTS": "30", "FG": "10-28", "TO": "7"}
    tidy = {**base, "PTS": "26", "FG": "10-15", "TO": "1"}
    assert nba_data.impact(tidy)["score"] > nba_data.impact(sloppy)["score"]


def test_endpoint_reads_no_database(games, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import db_quiet
    monkeypatch.setattr(nba_data, "get_cached_espn_summary", summary)
    monkeypatch.setattr(nba_data, "nba_day", lambda now=None: datetime(2026, 12, 10).date())
    app = FastAPI()
    app.include_router(nba_data.router)
    before = sum(v["request"] + v["background"] for v in db_quiet.hours_snapshot().values())
    r = TestClient(app).get("/api/nba/top-players")
    assert r.status_code == 200 and [p["name"] for p in r.json()["players"]][0] == "Karl-Anthony Towns"
    assert sum(v["request"] + v["background"] for v in db_quiet.hours_snapshot().values()) == before
