"""Game page payloads are built from cached data only."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import espn_provider
import game_data
import game_views

GID = "401777001"

SUMMARY = {
    "header": {"competitions": [{"status": {"type": {"state": "in", "completed": False}}, "competitors": [
        {"homeAway": "home", "team": {"id": "29", "abbreviation": "MEM"}},
        {"homeAway": "away", "team": {"id": "13", "abbreviation": "LAL"}},
    ]}]},
    "plays": [
        {"id": "1", "text": "Jump ball", "period": {"number": 1, "displayValue": "1st Quarter"}, "clock": {"displayValue": "12:00"}, "homeScore": 0, "awayScore": 0},
        {"id": "2", "text": "Ja Morant makes layup", "period": {"number": 1}, "clock": {"displayValue": "11:41"}, "team": {"id": "29"},
         "homeScore": 2, "awayScore": 0, "scoringPlay": True, "scoreValue": 2},
        {"id": "3", "text": "LeBron James makes 3-pt jumper", "period": {"number": 1}, "clock": {"displayValue": "11:20"}, "team": {"id": "13"},
         "homeScore": 2, "awayScore": 3, "scoringPlay": True, "scoreValue": 3},
    ],
    "boxscore": {"players": [{
        "team": {"id": "29", "abbreviation": "MEM", "displayName": "Memphis Grizzlies"},
        "statistics": [{"names": ["MIN", "FG", "3PT", "FT", "OREB", "DREB", "REB", "AST", "STL", "BLK", "TO", "PF", "+/-", "PTS"],
                        "totals": ["", "1-3", "0-1", "0-0", "0", "1", "1", "0", "0", "0", "0", "0", "", "2"],
                        "athletes": [
                            {"athlete": {"id": "4279888", "displayName": "Ja Morant", "headshot": {"href": "https://x/ja.png"}, "position": {"abbreviation": "PG"}},
                             "starter": True, "stats": ["3", "1-3", "0-1", "0-0", "0", "1", "1", "0", "0", "0", "0", "0", "-1", "2"]},
                            {"athlete": {"id": "99", "displayName": "Bench Guy"}, "didNotPlay": True, "reason": "COACH'S DECISION", "stats": []},
                        ]}],
    }]},
}


@pytest.fixture()
def client(monkeypatch):
    game = {"id": GID, "status_state": "in_progress", "period": 1, "time": "11:20", "home_team": "Memphis Grizzlies",
            "home_abbreviation": "MEM", "visitor_team": "Los Angeles Lakers", "visitor_abbreviation": "LAL",
            "home_team_score": 2, "visitor_team_score": 3, "home_color": "5d76a9", "visitor_color": "552583",
            "home_linescores": [2], "visitor_linescores": [3]}
    game_data.configure(games=lambda: [game], props=lambda: [], summary=lambda _g: None)
    monkeypatch.setattr(game_views, "get_cached_espn_summary", lambda gid: SUMMARY if gid == GID else None)
    monkeypatch.setattr(game_views, "get_espn_summary_last_updated", lambda gid: "v1" if gid == GID else None)

    def no_network(*_a, **_k):
        raise AssertionError("game views must not call a provider")
    monkeypatch.setattr(espn_provider.requests, "get", no_network)
    app = FastAPI()
    app.include_router(game_views.router)
    yield TestClient(app)
    game_data.configure(games=lambda: [], props=lambda: [], summary=lambda _g: None)
    game_views._memo.clear()


def test_recent_plays_newest_first(client):
    data = client.get(f"/api/games/{GID}/recent-plays?limit=2").json()
    assert [p["text"] for p in data["plays"]] == ["LeBron James makes 3-pt jumper", "Ja Morant makes layup"]
    assert data["plays"][0]["team"] == "LAL" and data["plays"][0]["points"] == 3


def test_game_view_has_header_plays_and_box_and_supports_unchanged(client):
    data = client.get(f"/api/games/{GID}/view").json()
    assert data["header"]["home"]["color"] == "5d76a9" and len(data["plays"]) == 3
    mem = data["box"][0]
    assert mem["team"] == "MEM" and mem["columns"][:6] == ["MIN", "PTS", "REB", "AST", "STL", "BLK"]
    ja, bench = mem["players"]
    assert ja["stats"]["FG"] == "1-3" and ja["headshot"] and not ja["dnp"]
    assert bench["dnp"] and bench["reason"] == "COACH'S DECISION"
    assert mem["shooting"]["FG"] == {"made": 1, "attempted": 3, "pct": 33.3}
    again = client.get(f"/api/games/{GID}/view", params={"since": data["stamp"]}).json()
    assert again == {"unchanged": True, "stamp": data["stamp"]}


def test_unknown_or_unstarted_games(client):
    assert client.get("/api/games/nope/view").status_code == 404
