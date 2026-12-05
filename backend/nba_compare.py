"""
Player vs player and team vs team comparisons.

Everything is read from the NBA cache (nba_data). Anything that isn't cached
yet (an older season's game log for the head-to-head record, a player's
awards) is queued for the background fetcher and reported as "loading";
nothing is fetched while the page waits, and missing numbers are sent as
null (shown as "–"), never as 0.
"""

from fastapi import APIRouter, HTTPException, Query

import nba_data as data
import nba_parse as parse
import nba_teamstats

router = APIRouter(prefix="/api/nba/compare", tags=["nba"])

PLAYER_STATS = [
    ("gp", "G"), ("pts", "PTS/G"), ("reb", "REB/G"), ("ast", "AST/G"), ("stl", "STL/G"), ("blk", "BLK/G"),
    ("fg_pct", "FG%"), ("fg3_pct", "3P%"), ("ft_pct", "FT%"), ("efg_pct", "eFG%"), ("ts_pct", "TS%"),
]
PERCENT = {"fg_pct", "fg3_pct", "ft_pct", "efg_pct", "ts_pct"}

ALWAYS_AWARDS = [("championships", "Championships"), ("all_nba_1", "All-NBA 1st Team"), ("all_nba", "All-NBA (any team)"),
                 ("mvp", "MVP"), ("dpoy", "DPOY"), ("finals_mvp", "Finals MVP"), ("all_star", "All-Star")]
OPTIONAL_AWARDS = [("roy", "Rookie of the Year"), ("mip", "Most Improved"), ("smoy", "Sixth Man")]
UNAVAILABLE_AWARDS = {"championships", "all_star"}   # ESPN's free data doesn't list these

TEAM_STATS = ["ppg", "opp_ppg", "rpg", "apg", "spg", "bpg", "topg", "fg_pct", "fg3_pct", "ft_pct", "efg_pct", "ts_pct",
              "ortg", "drtg", "net_rtg", "pace"]


def _efg(row):
    fgm, fg3m, fga = row.get("fgm"), row.get("fg3m"), row.get("fga")
    if fgm is None or fg3m is None or not fga:
        return None
    return round(100 * (fgm + 0.5 * fg3m) / fga, 1)


def _clean(row):
    if not row:
        return None
    out = {}
    for key, _label in PLAYER_STATS:
        value = _efg(row) if key == "efg_pct" else row.get(key)
        out[key] = round(value, 1) if isinstance(value, float) else value
    return out if any(v is not None for v in out.values()) else None


def _season_row(history, year):
    rows = [r for r in history.get("seasons") or [] if r.get("year") == year]
    if not rows:
        return None
    combined = [r for r in rows if r.get("combined")]
    return (combined or rows)[-1]["stats"]


def _player(player_id):
    player_id = str(player_id)
    if not player_id.isdigit():
        raise HTTPException(status_code=404, detail="Player not found.")
    cached = data.get(f"player:{player_id}")
    entry, team = data.roster_entry(player_id)
    league = data.league_row(player_id)
    if cached is None and entry is None and league is None:
        raise HTTPException(status_code=404, detail="That player isn't in Bluff's NBA data.")
    if cached is None:
        data.request_player(player_id)
    return player_id, cached or {}, entry or {}, team, league or {}


def player_stats(player_id, cached, league, period, season):
    history = cached.get("history") or {}
    games = cached.get("games") or []
    current = data.current_season()
    if period == "current":
        row = dict(league)
        own = _season_row(history, current)
        if own:
            row.update({k: v for k, v in own.items() if v is not None})
        return _clean(row)
    if period == "season":
        if season == current:
            return player_stats(player_id, cached, league, "current", None)
        return _clean(_season_row(history, season))
    if period == "career":
        return _clean(history.get("career"))
    if period in ("last5", "last10"):
        n = 5 if period == "last5" else 10
        return _clean(parse.average_games(games[:n]))
    raise HTTPException(status_code=400, detail="Unknown period.")


def _years(cached):
    return {r["year"] for r in (cached.get("history") or {}).get("seasons") or [] if r.get("year")}


def _gamelog(player_id, cached, year):
    if year == data.current_season():
        return cached.get("games") or [], True
    log = data.get(f"gamelog:{player_id}:{year}")
    if log is None:
        data.want(f"gamelog:{player_id}:{year}")
        return [], False
    return log, True


def head_to_head(a_id, a_cached, b_id, b_cached):
    """Games both players played, on opposite teams. Records from A's side (B's is the mirror)."""

    years = sorted(_years(a_cached) & _years(b_cached), reverse=True)
    current = data.current_season()
    if current and current not in years and a_cached.get("games") and b_cached.get("games"):
        years.insert(0, current)
    record = {"regular": [0, 0], "playoffs": [0, 0]}
    loaded = 0
    for year in years:
        a_log, a_ok = _gamelog(a_id, a_cached, year)
        b_log, b_ok = _gamelog(b_id, b_cached, year)
        if not (a_ok and b_ok):
            continue
        loaded += 1
        b_games = {g["event_id"]: g for g in b_log}
        for game in a_log:
            other = b_games.get(game["event_id"])
            if not other or game.get("result") not in ("W", "L") or other.get("result") == game.get("result"):
                continue   # not both in it, or teammates that night
            bucket = record["playoffs" if game.get("postseason") else "regular"]
            bucket[0 if game["result"] == "W" else 1] += 1

    def fmt(pair):
        return {"a_wins": pair[0], "b_wins": pair[1], "games": pair[0] + pair[1]} if sum(pair) else None

    return {"regular": fmt(record["regular"]), "playoffs": fmt(record["playoffs"]),
            "seasons": len(years), "seasons_loaded": loaded, "complete": loaded == len(years)}


def _awards(player_id):
    found = data.get(f"awards:{player_id}")
    if found is None:
        data.want(f"awards:{player_id}")
    return found


def awards_rows(a_awards, b_awards):
    def count(awards, key):
        if key in UNAVAILABLE_AWARDS or awards is None:
            return None
        if key == "all_nba":
            return sum(len(awards.get(k, [])) for k in ("all_nba_1", "all_nba_2", "all_nba_3"))
        return len(awards.get(key, []))

    rows = [{"key": k, "label": label, "a": count(a_awards, k), "b": count(b_awards, k), "available": k not in UNAVAILABLE_AWARDS}
            for k, label in ALWAYS_AWARDS]
    for key, label in OPTIONAL_AWARDS:
        a, b = count(a_awards, key), count(b_awards, key)
        if (a or 0) > 0 or (b or 0) > 0:
            rows.append({"key": key, "label": label, "a": a, "b": b, "available": True})
    return rows


def _identity(player_id, cached, entry, team, league):
    bio = cached.get("bio") or {}
    if team is None:
        team = data.team_by_abbr(bio.get("team") or league.get("team"))
    return {
        "id": player_id, "name": bio.get("name") or entry.get("name") or league.get("name"),
        "headshot": entry.get("headshot") or bio.get("headshot") or f"https://a.espncdn.com/i/headshots/nba/players/full/{player_id}.png",
        "team": data.team_card(team) if team else None,
        "ready": bool(cached),
    }


def _leader(a, b, higher=True):
    if a is None or b is None or a == b:
        return None
    return "a" if (a > b) == higher else "b"


@router.get("/players")
def compare_players(a: str, b: str, period: str = Query(default="current", pattern="^(current|season|career|last5|last10)$"),
                    season: int | None = None):
    if a == b:
        raise HTTPException(status_code=400, detail="Pick two different players.")
    a_id, a_cached, a_entry, a_team, a_league = _player(a)
    b_id, b_cached, b_entry, b_team, b_league = _player(b)
    current = data.current_season()
    if period == "season" and not season:
        season = current
    a_stats = player_stats(a_id, a_cached, a_league, period, season)
    b_stats = player_stats(b_id, b_cached, b_league, period, season)
    rows = []
    for key, label in PLAYER_STATS:
        av = (a_stats or {}).get(key)
        bv = (b_stats or {}).get(key)
        rows.append({"key": key, "label": label, "a": av, "b": bv, "percent": key in PERCENT, "leader": _leader(av, bv)})
    seasons = sorted(_years(a_cached) | _years(b_cached) | ({current} if current else set()), reverse=True)
    return {
        "a": _identity(a_id, a_cached, a_entry, a_team, a_league),
        "b": _identity(b_id, b_cached, b_entry, b_team, b_league),
        "period": period, "season": season,
        "seasons": [{"year": y, "label": f"{y - 1}-{str(y)[2:]}"} for y in seasons],
        "stats": rows,
        "head_to_head": head_to_head(a_id, a_cached, b_id, b_cached),
        "awards": awards_rows(_awards(a_id), _awards(b_id)),
        "awards_loading": data.get(f"awards:{a_id}") is None or data.get(f"awards:{b_id}") is None,
        "notes": ["Championships and All-Star selections aren't in Bluff's free data source yet, so they show –.",
                  "Head-to-head counts only games both players played, on opposite teams."],
    }


@router.get("/teams")
def compare_teams(a: str, b: str):
    team_a, team_b = data.team_by_abbr(a), data.team_by_abbr(b)
    if team_a is None or team_b is None:
        raise HTTPException(status_code=404, detail="Team not found.")
    if team_a["abbr"] == team_b["abbr"]:
        raise HTTPException(status_code=400, detail="Pick two different teams.")
    table = data.team_table()
    rows = []
    card_a, card_b = data.team_card(team_a), data.team_card(team_b)

    def pct(card):
        w, l = card.get("wins"), card.get("losses")
        return round(100 * w / (w + l), 1) if w is not None and l is not None and (w + l) else None

    av, bv = pct(card_a), pct(card_b)
    rows.append({"key": "win_pct", "label": "Win %", "a": av, "b": bv, "percent": True, "leader": _leader(av, bv),
                 "a_rank": None, "b_rank": None})
    for key in TEAM_STATS:
        spec = nba_teamstats.LABELS[key]
        sa = (table.get(team_a["abbr"]) or {}).get(key) or {}
        sb = (table.get(team_b["abbr"]) or {}).get(key) or {}
        av, bv = sa.get("value"), sb.get("value")
        rows.append({"key": key, "label": spec[1], "a": av, "b": bv, "percent": spec[2] == "pct", "calculated": spec[4],
                     "leader": _leader(av, bv, spec[3]), "a_rank": sa.get("rank"), "b_rank": sb.get("rank")})
    record = [0, 0]
    for event in data.team_schedule(team_a["abbr"]):
        if event.get("opponent") == team_b["abbr"] and event.get("result"):
            record[0 if event["result"] == "W" else 1] += 1
    return {
        "a": card_a, "b": card_b, "period": "current",
        "stats": rows,
        "head_to_head": {"regular": {"a_wins": record[0], "b_wins": record[1], "games": sum(record)} if sum(record) else None,
                         "playoffs": None, "seasons": 1, "seasons_loaded": 1, "complete": True,
                         "note": "This season's regular-season meetings."},
        "notes": ["Stats marked ✱ are calculated by Bluff from ESPN season totals."],
    }
