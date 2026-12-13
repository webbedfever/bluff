"""A player's Advanced page: real numbers only, with sources, formulas checked by hand, and honest gaps."""
import pytest

import advanced_player as ap
import nba_data
from tests.test_advanced import client, member  # noqa: F401  (fixture + helper)
from tests.test_nba_analytics import first_half


def row(pid, name, team, gp, mins, pts, fga, fgm, fta, to, ast=5.0, reb=5.0, stl=1.0, blk=0.5, fg3a=5.0, fg3m=2.0, fg3_pct=40.0):
    r = {"id": pid, "name": name, "team": team, "gp": gp, "min": mins, "pts": pts, "fga": fga, "fgm": fgm, "fta": fta, "to": to,
         "ast": ast, "reb": reb, "stl": stl, "blk": blk, "fg3a": fg3a, "fg3m": fg3m, "fg3_pct": fg3_pct}
    return r


@pytest.fixture
def league(monkeypatch):
    nba_data.reset()
    players = {
        "1": row("1", "Star Guard", "LAL", 20, 36.0, 30.0, 22.0, 10.0, 8.0, 3.5, ast=8.0, stl=1.5),
        "2": row("2", "Big Man", "LAL", 20, 30.0, 14.0, 9.0, 6.0, 4.0, 1.5, reb=12.0, blk=2.5, fg3a=0.2, fg3m=0.0, fg3_pct=0.0),
        "3": row("3", "Role Player", "BOS", 18, 24.0, 9.0, 7.0, 3.0, 1.0, 1.0),
        "4": row("4", "Bench Guy", "BOS", 6, 10.0, 4.0, 4.0, 1.5, 0.5, 0.5),          # too few games/minutes
        "5": row("5", "Shooter", "BOS", 19, 28.0, 15.0, 12.0, 5.0, 2.0, 1.2, fg3a=8.0, fg3m=3.4, fg3_pct=42.5),
    }
    nba_data.put("league:current", {"season": 2027})
    nba_data.put("league:2027", {"season": 2027, "players": players})
    # ESPN byteam season totals (20 games each).
    nba_data.put("teamstats", {
        "LAL": {"own": {"points": 2300.0, "avgPoints": 115.0, "fieldGoalsAttempted": 1760.0, "freeThrowsAttempted": 440.0, "turnovers": 280.0}, "opp": {}},
        "BOS": {"own": {"points": 2240.0, "avgPoints": 112.0, "fieldGoalsAttempted": 1800.0, "freeThrowsAttempted": 400.0, "turnovers": 260.0}, "opp": {}},
    })
    wanted = []
    monkeypatch.setattr(nba_data, "want", lambda name: wanted.append(name))
    yield wanted
    nba_data.reset()


def test_usage_matches_the_formula_by_hand(league):
    d = ap.report("1")
    s = d["season_stats"]
    # LAL per game: FGA 88, FTA 22, TOV 14 -> team plays 88 + 9.68 + 14 = 111.68
    expected = 100 * (22 + 0.44 * 8 + 3.5) * 48 / (36 * 111.68)
    assert s["usg"] == round(expected, 1) == 34.6
    assert s["ts"] == round(100 * 30 / (2 * (22 + 0.44 * 8)), 1)
    assert s["efg"] == round(100 * (10 + 0.5 * 2) / 22, 1) and s["ast_to"] == round(8 / 3.5, 2)
    assert s["three_rate"] == round(100 * 5 / 22, 1) and s["ft_rate"] == round(100 * 8 / 22, 1)


def test_group_percentiles_and_who_qualifies(league):
    d = ap.report("1")
    assert d["group"]["size"] == 4 and "10+ games and 15+ minutes" in d["group"]["label"]
    assert "4" not in {p["id"] for p in d["group"]["players"]} and d["qualified"]
    radar = {m["key"]: m["percentile"] for m in d["radar"]}
    assert radar["usg"] == 100 and radar["ast"] == 100 and radar["blk"] == 33   # top usage/assists; blocks tied 3 ways at the bottom (ties count half)
    assert ap.report("4")["qualified"] is False


def test_missing_game_log_is_fetched_once_and_nothing_is_drawn_from_guesses(league):
    d = ap.report("1")
    assert league == ["gamelog:1:2027"] and d["ready"] is False and d["pending"] == ["game log"]
    assert d["games"] == [] and d["shots"] is None


def test_game_log_and_shots_from_play_by_play(league, monkeypatch):
    log = [{"event_id": str(401909452 - i), "date": f"2026-12-{12 - i:02d}T00:00Z", "opponent": "BOS", "at_vs": "vs",
            "stats": {"min": 34, "pts": p, "fgm": 9, "fga": 18, "fta": 4}} for i, p in enumerate([30, 20, 25, 35, 10, 40])]
    nba_data.put("gamelog:1:2027", log)
    pbp = first_half()
    monkeypatch.setattr(nba_data, "game_data_for", lambda gid: pbp if gid == "401909452" else None)
    d = ap.report("1")
    pts = [g["pts"] for g in d["games"]]
    assert pts == [40, 10, 35, 25, 20, 30]                            # oldest -> newest
    assert d["games"][-1]["rolling5"] == round((10 + 35 + 25 + 20 + 30) / 5, 1)
    assert d["games"][0]["rolling5"] == 40
    assert d["shots"]["games_used"] == 1 and d["shots"]["games_wanted"] == 6
    assert d["pending"] == ["play-by-play for 5 games"]


def test_tracking_stats_are_listed_as_unavailable_not_estimated(league):
    d = ap.report("1")
    names = " ".join(u["stat"] for u in d["unavailable"]).lower()
    for word in ("potential assists", "touches", "drives", "defensive matchups"):
        assert word in names
    assert not any(k in d["season_stats"] for k in ("potential_ast", "touches", "drives"))


def test_endpoint_is_admin_only(client, outbox, league):  # noqa: F811
    user = member(client, outbox, "Carlos", "carlos@hoopsmail.com")
    for headers in ({}, user):
        assert client.get("/api/advanced/players/1", headers=headers).status_code == 404
    boss = member(client, outbox, "Boss", "admin@hoopsmail.com")
    r = client.get("/api/advanced/players/1", headers=boss)
    assert r.status_code == 200 and r.json()["season_stats"]["usg"] == 34.6
    assert client.get("/api/advanced/players/abc", headers=boss).status_code == 404
