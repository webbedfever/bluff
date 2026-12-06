"""Turning PropLine's DraftKings odds into the lines Bluff offers."""

import main


def _event(markets):
    return {"id": "e1", "home_team": "Detroit Pistons", "away_team": "Boston Celtics", "commence_time": "2026-12-06T00:40:00Z",
            "bookmakers": [{"key": "draftkings", "title": "DraftKings", "markets": markets}]}


def _player(pid, name):
    return {"player_id": pid, "player_name": name, "espn_athlete_id": "1", "team": "Detroit Pistons", "team_abbr": "DET",
            "position": "C", "role": "starter", "status": "expected", "average_minutes": 30}


def test_milestone_only_markets_become_one_sided_overs(monkeypatch):
    game = {"id": "401909452", "home_abbreviation": "DET", "visitor_abbreviation": "BOS", "home_team": "Detroit Pistons",
            "visitor_team": "Boston Celtics", "scheduled_start": "2026-12-06T00:40:00Z", "postponed": False}
    markets = [
        {"key": "player_points", "line_type": "main", "outcomes": [
            {"player_id": "nba:1", "name": "Over", "point": 10.5, "price": 101, "book_outcome_id": "a"},
            {"player_id": "nba:1", "name": "Under", "point": 10.5, "price": -128, "book_outcome_id": "b"}]},
        # Points also has milestones, but the main line wins.
        {"key": "player_points", "line_type": "milestone", "outcomes": [
            {"player_id": "nba:1", "name": "10+ Points", "point": None, "price": -135, "book_outcome_id": "c"}]},
        # Assists only has milestones (DraftKings does this for some bigs).
        {"key": "player_assists", "line_type": "milestone", "outcomes": [
            {"player_id": "nba:1", "name": "1+ Assists", "point": None, "price": -199, "book_outcome_id": "d"},
            {"player_id": "nba:1", "name": "3+ Assists", "point": None, "price": 810, "book_outcome_id": "e"},
            {"player_id": "nba:1", "name": "4+ Assists", "point": None, "price": 2100, "book_outcome_id": "f"},
            {"player_id": "nba:2", "name": "2+ Assists", "point": None, "price": 150, "book_outcome_id": "g"}]},
        {"key": "player_blocks", "line_type": "milestone", "outcomes": [
            {"player_id": "nba:1", "name": "Double-double", "point": None, "price": 300, "book_outcome_id": "h"},
            {"player_id": "nba:1", "name": "1+ Blocks", "point": None, "price": 1.5, "book_outcome_id": "i"}]},
    ]
    monkeypatch.setattr(main, "fetch_player_props", lambda force_refresh=False: [_event(markets)])
    monkeypatch.setattr(main, "games_cache", [game])
    monkeypatch.setattr(main, "game_in_pick_window", lambda g, now: True)
    monkeypatch.setattr(main, "get_game_eligible_players", lambda g, now: ([_player("nba:1", "John Collins")], None))

    entry = main.build_player_props()[0]
    props = entry["players"][0]["props"]
    assert [o["line"] for o in props["player_points"]] == [10.5, 10.5]           # the main line, both sides
    assert props["player_assists"] == [{**props["player_assists"][0], "side": "Over", "line": 0.5, "odds": -199, "milestone": True}]
    assert "player_blocks" not in props                                        # nothing valid: not offered
    assert len(entry["players"]) == 1                                          # other players' milestones ignored

    # The server takes the Over and refuses the Under, which the book doesn't offer.
    import groups
    over = groups.market_outcome(entry["players"][0], "player_assists", "over")
    assert over["line"] == 0.5 and groups.market_outcome(entry["players"][0], "player_assists", "under") is None
