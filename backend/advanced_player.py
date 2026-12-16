"""Bluff — real data for a player's Advanced page (admins only for now).

Every number comes from data Bluff already keeps; nothing is estimated or invented:

  stat                      source (already cached by Bluff)                         formula
  ------------------------  -------------------------------------------------------  ------------------------------------------
  points per game (chart)   ESPN game log (athletes/{id}/gamelog), fetched once      as ESPN lists it; rolling = mean of last 5
  FG% by shot distance      ESPN play-by-play of the player's recent games (Bluff's  makes / attempts by ESPN's written distance;
                            game archive; up to 10 games, missing ones fetched once)  threes separate (see nba_analytics.is_three)
  Usage %                   ESPN season averages (statistics/byathlete) + the        100 x (FGA + 0.44 FTA + TOV) x (Team MIN / 5)
                            team's season totals (statistics/byteam)                 / (MIN x (Team FGA + 0.44 Team FTA + Team TOV))
                                                                                      Team MIN = 240 x games: ESPN gives no team
                                                                                      minutes, so overtime is left out (moves
                                                                                      usage by a fraction of a point)
  TS%                       ESPN season averages                                     PTS / (2 x (FGA + 0.44 FTA))
  eFG%                      ESPN season averages                                     (FGM + 0.5 x 3PM) / FGA
  AST/TO, 3PA rate, FT rate ESPN season averages                                     AST / TOV, 3PA / FGA, FTA / FGA
  percentiles               the same numbers for every qualified player              share of the group below (ties count half)

Qualified group: 10+ games and 15+ minutes a game this season (named on every chart that uses it).

Not available from ESPN's data, so not shown (no estimates): potential assists, touches, points per
touch, drives, passes, defensive matchups and matchup FG%, contested shots, deflections, speed/distance.
Those come from the NBA's player-tracking cameras (nba.com/stats; not an official API Bluff can use).
"""

import nba_analytics
import nba_data

QUAL_GP, QUAL_MPG = 10, 15.0
RECENT_GAMES = 20
SHOT_GAMES = 10

UNAVAILABLE = [
    ("Potential assists, passes, assist points from tracking", "NBA player tracking (passes that would have been assists) isn't in ESPN's data."),
    ("Touches, points per touch, time of possession", "Needs NBA player tracking."),
    ("Drives", "Needs NBA player tracking."),
    ("Defensive matchups, matchup FG%, contested shots", "Needs NBA player tracking; ESPN's play-by-play doesn't say who guarded whom."),
    ("Deflections, loose balls, speed and distance", "Needs NBA hustle/tracking data."),
]


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def team_totals(abbr):
    """The team's season totals (ESPN byteam): FGA, FTA, TOV and games."""
    raw = ((nba_data.get("teamstats") or {}).get(abbr) or {}).get("own") or {}
    pts, avg = _f(raw.get("points")), _f(raw.get("avgPoints"))
    gp = round(pts / avg) if pts and avg else _f(raw.get("gamesPlayed"))
    fga, fta, tov = _f(raw.get("fieldGoalsAttempted")), _f(raw.get("freeThrowsAttempted")), _f(raw.get("turnovers"))
    if not (gp and fga is not None and fta is not None and tov is not None):
        return None
    return {"gp": gp, "fga": fga / gp, "fta": fta / gp, "tov": tov / gp}


def usage(row, team):
    """USG% from per-game averages (same result as from totals: both sides are per game)."""
    fga, fta, to, mins = _f(row.get("fga")), _f(row.get("fta")), _f(row.get("to")), _f(row.get("min"))
    if None in (fga, fta, to) or not mins or not team:
        return None
    team_plays = team["fga"] + 0.44 * team["fta"] + team["tov"]
    if not team_plays:
        return None
    return round(100 * (fga + 0.44 * fta + to) * (240 / 5) / (mins * team_plays), 1)


def derived(row, team=None):
    g = lambda k: _f(row.get(k))   # noqa: E731
    fga, fta, fgm, tpm, tpa, ast, to, pts = g("fga"), g("fta"), g("fgm"), g("fg3m"), g("fg3a"), g("ast"), g("to"), g("pts")
    out = {
        "id": row.get("id"), "name": row.get("name"), "team": row.get("team"), "position": row.get("position"),
        "gp": g("gp"), "min": g("min"), "pts": pts, "reb": g("reb"), "ast": ast, "stl": g("stl"), "blk": g("blk"), "to": to,
        "fg3a": tpa, "fg3_pct": g("fg3_pct"), "fg_pct": g("fg_pct"), "ft_pct": g("ft_pct"),
        "ts": nba_data.parse.true_shooting(pts, fga, fta),
        "efg": round(100 * (fgm + 0.5 * tpm) / fga, 1) if fga and fgm is not None and tpm is not None else None,
        "ast_to": round(ast / to, 2) if ast is not None and to else None,
        "three_rate": round(100 * tpa / fga, 1) if fga and tpa is not None else None,
        "ft_rate": round(100 * fta / fga, 1) if fga and fta is not None else None,
        "usg": usage(row, team),
    }
    return out


def qualified(rows):
    return [r for r in rows if (r.get("gp") or 0) >= QUAL_GP and (r.get("min") or 0) >= QUAL_MPG]


def percentile(values, v):
    vals = [x for x in values if x is not None]
    if v is None or len(vals) < 2:
        return None
    below = sum(1 for x in vals if x < v)
    same = sum(1 for x in vals if x == v)
    return round(100 * (below + 0.5 * (same - 1)) / (len(vals) - 1))


def league(season):
    table = (nba_data.get(f"league:{season}") or {}).get("players") or {}
    teams = {}
    rows = []
    for row in table.values():
        abbr = row.get("team")
        if abbr not in teams:
            teams[abbr] = team_totals(abbr)
        rows.append(derived(row, teams[abbr]))
    return rows


RADAR = [("usg", "Usage %"), ("ts", "TS%"), ("ast", "Assists"), ("reb", "Rebounds"), ("stl", "Steals"), ("blk", "Blocks")]


def report(player_id):
    player_id = str(player_id)
    season = nba_data.current_season()
    rows = league(season) if season else []
    me = next((r for r in rows if r["id"] == player_id), None)
    group = qualified(rows)
    pending = []

    # Game log: points per game and a 5-game rolling average (regular season and playoffs of this season).
    log_key = f"gamelog:{player_id}:{season}"
    log = nba_data.get(log_key) if season else None
    if season and log is None:
        nba_data.want(log_key)
        pending.append("game log")
    played = [g for g in (log or []) if (g.get("stats") or {}).get("min")]
    recent = list(reversed(played[:RECENT_GAMES]))
    games = []
    for i, g in enumerate(recent):
        s = g["stats"]
        window = [x["stats"].get("pts") or 0 for x in recent[max(0, i - 4):i + 1]]
        games.append({"event_id": g.get("event_id"), "date": g.get("date"), "opponent": g.get("opponent"), "at_vs": g.get("at_vs"),
                      "result": g.get("result"), "pts": s.get("pts"), "min": s.get("min"),
                      "fgm": s.get("fgm"), "fga": s.get("fga"), "fta": s.get("fta"),
                      "ts": nba_data.parse.true_shooting(s.get("pts"), s.get("fga"), s.get("fta")),
                      "rolling5": round(sum(window) / len(window), 1)})

    # Shot distances: from play-by-play of the most recent games Bluff has archived.
    shot_games, waiting = [], 0
    for g in played[:SHOT_GAMES]:
        data = nba_data.game_data_for(g.get("event_id"))      # asks for missing ones (fetched once, archived)
        if data and data.get("plays"):
            shot_games.append(data)
        elif data is None:
            waiting += 1
    if waiting:
        pending.append(f"play-by-play for {waiting} game{'s' if waiting != 1 else ''}")
    shots = nba_analytics.shot_profile(shot_games, player_id) if shot_games else None

    radar = None
    if me:
        radar = [{"key": k, "label": label, "value": me.get(k), "percentile": percentile([r.get(k) for r in group], me.get(k))}
                 for k, label in RADAR]
    in_group = bool(me and me in group)
    return {
        "player": {"id": player_id, "name": (me or {}).get("name"), "team": (me or {}).get("team")},
        "season": season,
        "ready": not pending,
        "pending": pending,
        "season_stats": me,
        "qualified": in_group,
        "group": {"label": f"{len(group)} players with {QUAL_GP}+ games and {int(QUAL_MPG)}+ minutes a game",
                  "size": len(group),
                  "players": [{k: r.get(k) for k in ("id", "name", "team", "usg", "ts", "fg3a", "fg3_pct")} for r in group]},
        "games": games,
        "shots": {"games_used": len(shot_games), "games_wanted": min(SHOT_GAMES, len(played)), **(shots or {})} if played else None,
        "radar": radar,
        "sources": {           # short labels on each chart; the full source is in each chart's description
            "games": "ESPN game log",
            "shots": "ESPN play-by-play",
            "season": "ESPN season stats",
        },
        "formulas": {
            "usg": "100 × (FGA + 0.44 FTA + TOV) × (Team MIN ÷ 5) ÷ (MIN × (Team FGA + 0.44 Team FTA + Team TOV)); Team MIN = 240 per game (ESPN has no team minutes, so overtime is left out)",
            "ts": "PTS ÷ (2 × (FGA + 0.44 FTA))",
            "efg": "(FGM + 0.5 × 3PM) ÷ FGA",
            "rolling5": "Average points of this game and the 4 before it",
            "percentile": "Share of the qualified group below the player (ties count half)",
        },
        "unavailable": [{"stat": s, "why": w} for s, w in UNAVAILABLE],
    }
