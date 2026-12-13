"""Website-only story graphics.

Each published story can carry an "art" description that the Bluff website draws (team logos, team colors,
the player's headshot, the right trophy). It is built here from the story's verified facts and never leaves
the site: X posts stay text-only and nothing in xclient or publish() reads it.

To add a format later: write a builder and register it in BUILDERS (story kind -> builder).
Every builder returns None when something it needs is missing, so the site falls back to the plain card
instead of drawing a half-empty graphic (never a TBD team).
"""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
TROPHY = {"nba_cup": "nba-cup", "play_in": "larry-obrien", "playoffs": "larry-obrien"}   # files in frontend/assets/trophies
COMPETITION = {"nba_cup": "NBA Cup", "play_in": "Play-In Tournament", "playoffs": "NBA Playoffs"}
PERFORMANCES = ("statline", "live_statline", "triple_double", "scoring", "breakout", "efficient", "big_double")
_NOT_TEAMS = {"", "TBD", "TBA", "TBC", "UNK", "UNKNOWN", "NONE", "NULL", "N/A", "NA", "?"}


def team(t):
    """A real team's drawing info, or None (unknown or placeholder)."""
    if not isinstance(t, dict):
        return None
    abbr = str(t.get("abbr") or "").strip().upper()
    if abbr in _NOT_TEAMS or not re.fullmatch(r"[A-Z]{2,4}", abbr) or not t.get("name") or t["name"].upper() == abbr:
        return None
    out = {"abbr": abbr, "name": t["name"], "short": t.get("short") or t["name"], "color": t.get("color"), "alt_color": t.get("alt_color")}
    if t.get("score") is not None:
        out["score"] = int(t["score"]) if float(t["score"]).is_integer() else t["score"]
    return out


def _date_label(iso):
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    d = (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(ET)
    return f"{d.strftime('%a').upper()}, {d.strftime('%b').upper()} {d.day}"


def tournament(facts):
    event = facts.get("event")
    if facts.get("sub") == "cup_champion":
        return champion(facts)
    if event not in TROPHY or not facts.get("stage_label"):
        return None
    stage = facts["stage_label"].upper()
    if facts.get("sub") in ("preview", "cup_set") and facts.get("games"):
        games = []
        for g in facts.get("games") or []:
            away, home = team(g.get("away")), team(g.get("home"))
            if not (away and home and g.get("time")):
                return None                                  # never draw a game with a missing team or time
            games.append({"away": away, "home": home, "time": g["time"],
                          "stage": (g.get("stage_label") or "").upper() or None})
        if not 1 <= len(games) <= 2:
            return None                                      # the layouts are one game or two (3+ = separate stories)
        # The date on the poster is the day of the games, from their tip-off times; the stored label is only
        # a fallback (older stories carry the day the story was made there).
        date = _date_label((facts["games"][0] or {}).get("start")) or facts.get("date_label")
    else:
        away, home = team(facts.get("away")), team(facts.get("home"))
        if not (away and home) or away.get("score") is None or home.get("score") is None:
            return None
        games = [{"away": away, "home": home, "final": True}]
        date = _date_label(facts.get("date")) or facts.get("date_label")      # a result's "date" is its tip-off
    return {"type": "tournament", "trophy": TROPHY[event], "competition": COMPETITION[event].upper(),
            "stage": stage, "date": date, "games": games}


def champion(facts):
    """The champions graphic: the winner's logo and colors, the competition's own trophy, the title line.
    Only for an NBA Cup Final for now (the Larry O'Brien trophy needs a series clincher, which isn't tracked)."""
    event = facts.get("event")
    win, lose = team(facts.get("winner")), team(facts.get("loser"))
    sc = facts.get("score") or {}
    if event != "nba_cup" or not (win and lose) or sc.get("winner") is None or sc.get("loser") is None or not facts.get("year"):
        return None
    return {"type": "champion", "trophy": TROPHY[event], "competition": COMPETITION[event].upper(),
            "title": f"{facts['year']} CHAMPIONS", "team": win, "opponent": lose,
            "score": f"{int(sc['winner'])}-{int(sc['loser'])}", "date": _date_label(facts.get("date")) or facts.get("date_label")}


def trade(facts):
    """Both teams' logos and colors with a TRADE chip (who moves is in the text)."""
    a, b = team(facts.get("team_a")), team(facts.get("team_b"))
    if not (a and b):
        return None
    return {"type": "trade", "label": "TRADE" if facts.get("stage") == "completed" else "TRADE AGREED", "away": a, "home": b,
            "date": _date_label(facts.get("date"))}


def matchup_report(facts):
    away, home = team(facts.get("away")), team(facts.get("home"))
    if not (away and home):
        return None
    return {"type": "matchup", "label": "INJURY REPORT", "date": _date_label(facts.get("start")), "away": away, "home": home}


def game(facts):
    """Both teams and the score for a performance poster, only when the facts confirm them (else None)."""
    t, o, sc = team(facts.get("team")), team(facts.get("opponent")), facts.get("score") or {}
    if not (t and o) or sc.get("team") is None or sc.get("opp") is None or facts.get("home") is None:
        return None
    mine, theirs = {**t, "score": sc["team"]}, {**o, "score": sc["opp"]}
    mine, theirs = team(mine), team(theirs)
    away, home = (theirs, mine) if facts["home"] else (mine, theirs)
    return {"away": away, "home": home, "state": "FINAL" if facts.get("final") else "LIVE"}


def _player(facts, label):
    p = facts.get("player") or {}
    t = team(facts.get("team"))
    if not (p.get("id") and p.get("name") and t):
        return None
    out = {"type": "player", "player": {"id": str(p["id"]), "name": p["name"]}, "team": t, "label": label}
    if facts.get("kind") in PERFORMANCES and game(facts):
        out["game"] = game(facts)
    return out


def player_status(facts):
    if facts.get("change") == "removed":
        label = "OFF INJURY REPORT"
    elif facts.get("status_label"):
        label = facts["status_label"].upper()
    else:
        return None
    return _player(facts, label)


def performance(facts):
    if facts.get("highlights"):
        label = " · ".join(facts["highlights"])
        return _player(facts, f"LIVE · {label}" if facts.get("kind") == "live_statline" else label)
    ln = facts.get("line") or {}
    parts = [f"{int(ln[k])} {lab}" for k, lab in (("pts", "PTS"), ("reb", "REB"), ("ast", "AST")) if ln.get(k) is not None]
    for k, lab in (("stl", "STL"), ("blk", "BLK")):
        if (ln.get(k) or 0) >= 4:
            parts.append(f"{int(ln[k])} {lab}")
    return _player(facts, " · ".join(parts) if parts else None)


def duo(facts):
    t = team(facts.get("team"))
    players = []
    for x in facts.get("players") or []:
        p = x.get("player") or {}
        if not (p.get("id") and p.get("name") and x.get("highlights")):
            return None
        players.append({"id": str(p["id"]), "name": p["name"], "label": " · ".join(x["highlights"])})
    if not t or len(players) != 2:
        return None
    out = {"type": "duo", "team": t, "players": players}
    if game(facts):
        out["game"] = game(facts)
    return out


def lineup(facts):
    t = team(facts.get("team"))
    if not t:
        return None
    return {"type": "lineup", "team": t, "date": _date_label(facts.get("valid_until"))}


BUILDERS = {"duo": duo, "lineup": lineup, "tournament": tournament, "trade": trade, "matchup_injury_report": matchup_report, "player_status": player_status,
            "player_available": lambda facts: _player(facts, "AVAILABLE"),
            **{k: performance for k in PERFORMANCES}}


def for_story(kind, facts):
    build = BUILDERS.get(kind)
    if build is None:
        return None
    try:
        return build(facts or {})
    except (KeyError, TypeError, ValueError):
        return None                                      # an older story without these facts: plain card
