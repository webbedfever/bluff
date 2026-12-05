"""
League rankings (for the trophies on player profiles), computed from cached
league-wide tables, never from the handful of players on one page.

Qualification follows the NBA's published minimums for league leaders,
prorated by how much of the season has been played:
- per-game stats: played at least 70% of the team games so far;
- FG%: 300 made field goals over 82 games (prorated);
- 3P%: 82 made threes over 82 games (prorated);
- FT%: 125 made free throws over 82 games (prorated);
- TS%: the per-game rule plus the FG% rule.
Ties share a place (1, 1, 3). Every qualified player gets a rank in every
stat (trophies are only drawn for the top three, and never for turnovers
or fouls).

Career rankings compare active players only (no all-time leaderboard comes
from the provider), with a 400-game minimum.
"""

RANKED = ["pts", "reb", "ast", "stl", "blk", "fg_pct", "fg3_pct", "ft_pct", "ts_pct",
          "min", "fgm", "fga", "fg3m", "fg3a", "ftm", "fta", "to", "pf"]
# Ranked like NBA.com does (most is 1st) but never shown with a trophy.
NO_TROPHY = {"to", "pf"}
FULL_SEASON = 82
CAREER_MIN_GAMES = 400


def _games_so_far(table):
    games = [row.get("gp") or 0 for row in table.values()]
    return max(games) if games else 0


def qualifies(row, stat, team_games):
    gp = row.get("gp") or 0
    if team_games <= 0 or gp < 0.7 * team_games:
        return False
    share = min(1.0, team_games / FULL_SEASON)

    def total(avg_key, total_key):
        if row.get(total_key) is not None:
            return row[total_key]
        return (row.get(avg_key) or 0) * gp

    if stat in ("fg_pct", "ts_pct"):
        return total("fgm", "fgm_total") >= 300 * share
    if stat == "fg3_pct":
        return total("fg3m", "fg3m_total") >= 82 * share
    if stat == "ft_pct":
        return total("ftm", "ftm_total") >= 125 * share
    return True


def rank_table(table, team_games=None):
    """{athlete_id: {stat: {"rank", "of"}}} for qualified players only."""

    team_games = team_games or _games_so_far(table)
    ranks = {}
    for stat in RANKED:
        pool = [(round(row[stat], 1), athlete_id) for athlete_id, row in table.items()
                if row.get(stat) is not None and qualifies(row, stat, team_games)]
        pool.sort(key=lambda item: -item[0])
        place = 0
        previous = None
        for index, (value, athlete_id) in enumerate(pool):
            if value != previous:
                place = index + 1
                previous = value
            ranks.setdefault(athlete_id, {})[stat] = {"rank": place, "of": len(pool)}
    return ranks


def rank_careers(careers):
    """careers: {athlete_id: career row with gp}. Active players with 400+ games."""

    pool = {athlete_id: row for athlete_id, row in careers.items() if (row.get("gp") or 0) >= CAREER_MIN_GAMES}
    ranks = {}
    for stat in RANKED:
        values = sorted(((round(row[stat], 1), athlete_id) for athlete_id, row in pool.items() if row.get(stat) is not None),
                        key=lambda item: -item[0])
        place, previous = 0, None
        for index, (value, athlete_id) in enumerate(values):
            if value != previous:
                place, previous = index + 1, value
            ranks.setdefault(athlete_id, {})[stat] = {"rank": place, "of": len(values)}
    return ranks
