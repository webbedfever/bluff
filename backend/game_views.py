"""
Compact game views for the homepage play feed and the Scores tab game page.

Everything here is read from data Bluff already keeps in memory:
- the scoreboard (refreshed every 7 seconds by the games loop), and
- the ESPN game summaries the same loop refreshes for live games and fetches
  once more for finished games.

These endpoints never call ESPN or PropLine, so a thousand people watching a
game cost the providers nothing extra. Results are memoized per summary
version, so building the payload once serves every viewer.
"""

from threading import Lock

from fastapi import APIRouter, HTTPException, Query

import game_data
from espn_provider import (
    get_cached_espn_summary,
    get_espn_summary_last_updated,
    normalize_abbreviation,
)

router = APIRouter(prefix="/api", tags=["game views"])

# Box-score columns shown on the game page, in order. Others ESPN sends
# (when present) are passed through too.
BOX_COLUMNS = ["MIN", "PTS", "REB", "AST", "STL", "BLK", "FG", "3PT", "FT", "OREB", "DREB", "TO", "PF", "+/-"]

_memo = {}
_memo_lock = Lock()


def _team_maps(summary):
    """ESPN team id -> abbreviation, from the summary header and box score."""

    ids = {}
    try:
        for competitor in summary["header"]["competitions"][0]["competitors"]:
            team = competitor.get("team") or {}
            if team.get("id"):
                ids[str(team["id"])] = normalize_abbreviation(str(team.get("abbreviation") or "").upper())
    except (KeyError, IndexError, TypeError):
        pass
    for group in ((summary.get("boxscore") or {}).get("players") or []):
        team = group.get("team") or {}
        if team.get("id") and str(team["id"]) not in ids:
            ids[str(team["id"])] = normalize_abbreviation(str(team.get("abbreviation") or "").upper())
    return ids


def _num(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def compact_plays(summary):
    """Every play as a small dict, oldest first."""

    team_ids = _team_maps(summary)
    plays = []
    for index, play in enumerate(summary.get("plays") or []):
        if not isinstance(play, dict):
            continue
        period = play.get("period") or {}
        clock = play.get("clock") or {}
        team = play.get("team") or {}
        plays.append({
            "id": str(play.get("id") or index),
            "seq": index,
            "period": _num(period.get("number")) or 0,
            "period_label": period.get("displayValue") or "",
            "clock": clock.get("displayValue") or "",
            "text": str(play.get("text") or play.get("type", {}).get("text") or "").strip(),
            "team": team_ids.get(str(team.get("id") or ""), None),
            "home_score": _num(play.get("homeScore")),
            "away_score": _num(play.get("awayScore")),
            "scoring": bool(play.get("scoringPlay")),
            "points": _num(play.get("scoreValue")) or 0,
            # ESPN's play type ("Pullup Jump Shot", "Substitution"…) and shot flag: used by nba_analytics.
            "type": str((play.get("type") or {}).get("text") or ""),
            "shooting": bool(play.get("shootingPlay")),
            # Where the shot was taken (ESPN feet: x 0-50 across, y from the baseline). Corner threes are
            # sometimes written as "23-foot jump shot" with no "three": the corner tells them apart.
            "xy": [(play.get("coordinate") or {}).get("x"), (play.get("coordinate") or {}).get("y")] if play.get("shootingPlay") else None,
            # Players involved (shooter, assister, fouler…): powers player profiles' live feed.
            "athletes": [str((p.get("athlete") or {}).get("id")) for p in play.get("participants") or []
                         if isinstance(p, dict) and (p.get("athlete") or {}).get("id")],
        })
    return [p for p in plays if p["text"]]


def _made_attempted(value):
    """'5-11' -> (5, 11)."""

    try:
        made, attempted = str(value).split("-")
        return int(made), int(attempted)
    except (ValueError, AttributeError):
        return None


def box_score(summary):
    """Players per team with every stat ESPN provides, plus team totals."""

    teams = []
    for group in ((summary.get("boxscore") or {}).get("players") or []):
        if not isinstance(group, dict):
            continue
        team = group.get("team") or {}
        abbr = normalize_abbreviation(str(team.get("abbreviation") or "").upper())
        players = []
        columns = []
        totals = {}
        for block in group.get("statistics") or []:
            names = [str(n) for n in (block.get("names") or block.get("labels") or [])]
            for name in names:
                if name not in columns:
                    columns.append(name)
            raw_totals = block.get("totals") or []
            for i, name in enumerate(names):
                if i < len(raw_totals) and raw_totals[i] not in (None, ""):
                    totals[name] = raw_totals[i]
            for entry in block.get("athletes") or []:
                athlete = entry.get("athlete") or {}
                if not athlete.get("id"):
                    continue
                stats = {}
                values = entry.get("stats") or []
                for i, name in enumerate(names):
                    if i < len(values):
                        stats[name] = values[i]
                position = athlete.get("position")
                headshot = athlete.get("headshot")
                players.append({
                    "id": str(athlete["id"]),
                    "name": athlete.get("displayName") or athlete.get("shortName") or "",
                    "short": athlete.get("shortName") or athlete.get("displayName") or "",
                    "jersey": athlete.get("jersey"),
                    "position": position.get("abbreviation") if isinstance(position, dict) else position,
                    "headshot": headshot.get("href") if isinstance(headshot, dict) else None,
                    "starter": bool(entry.get("starter")),
                    "dnp": bool(entry.get("didNotPlay")) or not values,
                    "reason": entry.get("reason") or None,
                    "ejected": bool(entry.get("ejected")),
                    "stats": stats,
                })
        players.sort(key=lambda p: (p["dnp"], not p["starter"]))
        shooting = {}
        for key in ("FG", "3PT", "FT"):
            pair = _made_attempted(totals.get(key))
            if pair:
                made, attempted = pair
                shooting[key] = {"made": made, "attempted": attempted,
                                 "pct": round(made * 100 / attempted, 1) if attempted else None}
        teams.append({
            "team": abbr,
            "name": team.get("displayName") or abbr,
            "columns": [c for c in BOX_COLUMNS if c in columns] + [c for c in columns if c not in BOX_COLUMNS],
            "players": players,
            "totals": totals,
            "shooting": shooting,
        })
    return teams


def _built(game_id):
    """(last_updated, plays, box) for a game, built once per summary version."""

    summary = get_cached_espn_summary(game_id)
    if summary is None:
        return None, [], []
    version = get_espn_summary_last_updated(game_id)
    with _memo_lock:
        hit = _memo.get(game_id)
        if hit and hit[0] == version:
            return hit
    built = (version, compact_plays(summary), box_score(summary))
    with _memo_lock:
        _memo[game_id] = built
        if len(_memo) > 60:
            for key in list(_memo)[:-60]:
                _memo.pop(key, None)
    return built


def _team(game, side):
    prefix = "home" if side == "home" else "visitor"
    return {
        "abbr": game.get(f"{prefix}_abbreviation"),
        "name": game.get(f"{prefix}_team"),
        "score": game.get(f"{prefix}_team_score"),
        "color": game.get(f"{prefix}_color"),
        "alt_color": game.get(f"{prefix}_alt_color"),
        "record": game.get(f"{prefix}_record"),
        "linescores": game.get(f"{prefix}_linescores") or [],
    }


def _game_or_404(game_id):
    game = game_data.find_game(game_id)
    if game is None:
        raise HTTPException(status_code=404, detail="That game isn't on the current schedule.")
    return game


@router.get("/games/{game_id}/recent-plays")
def recent_plays(game_id: str, limit: int = Query(default=5, ge=1, le=25)):
    """The latest plays (newest first) for the homepage panel."""

    game = _game_or_404(game_id)
    version, plays, _box = _built(str(game_id))
    return {
        "game_id": str(game_id),
        "status_state": game.get("status_state"),
        "last_updated": version,
        "available": bool(plays),
        "plays": list(reversed(plays[-limit:])),
    }


@router.get("/games/{game_id}/view")
def game_view(game_id: str, since: str | None = None):
    """
    Everything the Scores tab game page shows. Pass the last_updated you got
    as ?since=… and, if nothing changed, the reply is just {"unchanged": true}.
    """

    game = game_data.find_game(game_id)
    if game is None:
        return _archived_view(str(game_id), since)
    version, plays, box = _built(str(game_id))
    header = {
        "status_state": game.get("status_state"),
        "period": game.get("period"),
        "clock": game.get("time"),
        "scheduled_start": game.get("scheduled_start"),
        "postponed": game.get("postponed"),
        "special": game.get("special"),
        "home": _team(game, "home"),
        "away": _team(game, "visitor"),
    }
    stamp = f"{version}|{header['home']['score']}|{header['away']['score']}|{header['period']}|{header['clock']}|{header['status_state']}"
    if since and since == stamp:
        return {"unchanged": True, "stamp": stamp}
    return {
        "game_id": str(game_id),
        "stamp": stamp,
        "last_updated": version,
        "summary_available": version is not None,
        "header": header,
        "plays": plays,
        "box": box,
    }


def _archived_view(game_id, since=None):
    """A game outside the live schedule window (e.g. from a team's full schedule):
    served from Bluff's NBA archive, or fetched once in the background."""

    import nba_data

    if not game_id.isdigit():
        raise HTTPException(status_code=404, detail="Game not found.")
    archived = nba_data.game_data_for(game_id)
    if archived is None:
        return {"game_id": game_id, "pending": True, "stamp": "pending", "summary_available": False,
                "header": None, "plays": [], "box": []}
    head = archived.get("header") or {}

    def side(which):
        info = head.get(which) or {}
        team = nba_data.team_by_abbr(info.get("abbr")) or {}
        return {"abbr": info.get("abbr"), "name": info.get("name") or team.get("name"), "score": info.get("score"),
                "color": team.get("color"), "alt_color": team.get("alt_color") or team.get("alternate_color"),
                "record": None, "linescores": info.get("linescores") or []}

    state = {"post": "final", "in": "in_progress", "pre": "scheduled"}.get(head.get("state"), "final")
    header = {"status_state": state, "period": head.get("period"), "clock": head.get("detail"),
              "scheduled_start": head.get("date"), "postponed": False, "special": None,
              "home": side("home"), "away": side("away")}
    stamp = f"archive|{game_id}|{nba_data.stamp(f'game:{game_id}')}"
    if since and since == stamp:
        return {"unchanged": True, "stamp": stamp}
    return {"game_id": game_id, "stamp": stamp, "last_updated": nba_data.updated_at(f"game:{game_id}"),
            "summary_available": True, "archived": True, "header": header,
            "plays": archived.get("plays") or [], "box": archived.get("box") or []}
