"""
Live game data used by groups, drafts and settlement.

main.py connects these to its ESPN and PropLine caches at startup with
configure(). Tests connect them to fixed data, so no API is called.
"""

# Player prop markets that can be drafted, in display order. To bring a
# market back (or drop one), edit this list. A market with no DraftKings
# lines for a game is simply not offered for that game.
PROP_MARKETS = (
    "player_points",
    "player_rebounds",
    "player_assists",
    "player_steals",
    "player_blocks",
)

# Stat name in ESPN's box score for each market.
MARKET_STATS = {
    "player_points": "PTS",
    "player_rebounds": "REB",
    "player_assists": "AST",
    "player_steals": "STL",
    "player_blocks": "BLK",
}

MARKET_LABELS = {
    "player_points": "Points",
    "player_rebounds": "Rebounds",
    "player_assists": "Assists",
    "player_steals": "Steals",
    "player_blocks": "Blocks",
}


def _no_games():
    return []


def _no_props():
    return []


def _no_summary(_game_id):
    return None


_games = _no_games
_props = _no_props
_summary = _no_summary


def configure(games=None, props=None, summary=None):
    """
    games():          list of normalized ESPN games (as /api/games returns)
    props():          the /api/player-props list (DraftKings lines per game)
    summary(game_id): a fresh ESPN game summary, or None
    """

    global _games, _props, _summary

    if games is not None:
        _games = games
    if props is not None:
        _props = props
    if summary is not None:
        _summary = summary


def games():
    return list(_games() or [])


def find_game(espn_game_id):
    for game in games():
        if str(game.get("id")) == str(espn_game_id):
            return game
    return None


def props_for_game(espn_game_id):
    """The /api/player-props entry for one game, or None."""

    for entry in _props() or []:
        if str(entry.get("espn_game_id")) == str(espn_game_id):
            return entry
    return None


def game_summary(espn_game_id):
    return _summary(str(espn_game_id))
