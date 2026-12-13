"""Time-sensitive Sportsroom stories, from feeds Bluff already loads (no new providers):

  matchup_injury_report  one report per game on today's slate, only the two teams in that game
                         (ESPN's league injury report, cross-checked against Bluff's rosters)
  player_status          a player's designation changes on game day (downgrade, upgrade, newly
                         listed, off the report): a short standalone post, never waiting for the report
  player_available       "<Player> is available tonight against the <Team>.": only for a player who was
                         on THAT game's injury report and is now listed as available (never inferred
                         from a player simply dropping off the report)
  lineup                 a team's starting five once PropLine marks the lineup "confirmed"
  tournament             NBA Cup knockout results and "Semifinals are set", Play-In and playoff results
                         (ESPN's game labels)
  standings              a new No. 1 seed in a conference (ESPN standings)
  records                a stretch that runs against a team's season ("1-8 in their last 9")

Every event says whether its data was verified (facts["verified"] + the reasons when not) and until
when it's worth posting (facts["valid_until"]). Only verified, still-timely stories can be published
automatically; anything else waits in the Content Studio for an admin.
"""

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from models import StoryEvent, utcnow
from sportsroom import config
from sportsroom.detect import final_time, game_date

ET = ZoneInfo("America/New_York")
# Every designation Bluff can report. "day-to-day" is ESPN's own catch-all: kept as is (never guessed into
# questionable or out). "suspended" is not an injury but keeps a player out, so it's listed too.
SEVERITY = {"out": 4, "suspended": 4, "doubtful": 3, "questionable": 2, "day-to-day": 2, "probable": 1, "available": 0}
STATUS_LABEL = {"out": "Out", "suspended": "Suspended", "doubtful": "Doubtful", "questionable": "Questionable",
                "day-to-day": "Day-To-Day", "probable": "Probable", "available": "Available"}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SUFFIXES = {"jr.", "jr", "sr.", "sr", "ii", "iii", "iv", "v"}


def _utc(value):
    """Naive UTC datetime from an ISO string (with or without Z/offset)."""
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def _iso(d):
    return d.isoformat() + "Z" if d else None


def _day_name(start):
    return start.replace(tzinfo=timezone.utc).astimezone(ET).strftime("%A")


def _md(start):
    d = start.replace(tzinfo=timezone.utc).astimezone(ET)
    return f"{d.month}/{d.day}"


def norm_status(value):
    """ESPN's status / fantasy status -> a designation key, or None if it can't be read (never defaults to out)."""
    v = str(value or "").strip().lower()
    if not v:
        return None
    if v in ("o", "out") or v.startswith("out ") or v.startswith("out-") or v == "injury_status_out":
        return "out"
    if "suspen" in v or v == "susp":
        return "suspended"
    for key in ("doubtful", "questionable", "probable", "available"):
        if key in v:
            return key
    if v in ("d",):
        return "doubtful"
    if v in ("q",):
        return "questionable"
    if v in ("p",):
        return "probable"
    if "day" in v or v in ("dtd", "gtd", "game-time decision", "game time decision"):
        return "day-to-day"
    return None


_NOTE_PATTERNS = (     # (pattern, designation) applied to ESPN's note; the LAST one in the note wins
    (r"\b(?:not available|unavailable|will not play|won'?t play|will miss|has been ruled out|is ruled out|ruled out|"
     r"is out|been listed as out|is listed as out|listed out|out for)\b", "out"),
    (r"\bdoubtful\b", "doubtful"),
    (r"\bquestionable\b", "questionable"),
    (r"\bprobable\b", "probable"),
    (r"\b(?:is available|available to play|available for|will play|cleared to play|will return|will make his return|"
     r"is active|will be active|in the starting lineup|will start)\b", "available"),
)


def note_designation(note):
    """(designation, weekday) a note gives for a specific game, e.g. 'Eason (illness) is questionable for
    Sunday's game' -> ('questionable', 'sunday'). (None, None) when the note doesn't designate a game
    ('won't return to Friday's game' is about a game already played, not a designation)."""
    text = str(note or "").lower()
    if not text or "won't return" in text or "will not return" in text or "did not return" in text:
        return None, None
    hits = []
    for pattern, key in _NOTE_PATTERNS:
        for m in re.finditer(pattern, text):
            hits.append((m.end(), key))
    if not hits:
        return None, None
    pos, key = max(hits)
    days = [(m.start(), m.group(1)) for m in re.finditer(r"\b(" + "|".join(WEEKDAYS) + r")\b", text)]
    after = [d for at, d in days if at >= pos - 40]
    day = after[0] if after else (days[-1][1] if days else ("today" if re.search(r"\b(tonight|today)\b", text) else None))
    return key, day


def designation(row, start):
    """A listed player's designation for the game at `start` (naive UTC):
    the note's game-specific designation when it names that game's day (or 'tonight' on that date);
    otherwise ESPN's own status as given (Out stays Out, Day-To-Day stays Day-To-Day). None = unreadable."""
    if row.get("note_status") and start is not None:
        local = start.replace(tzinfo=timezone.utc).astimezone(ET)
        day = row.get("note_day")
        dated = row.get("date")
        fresh = dated is None or (start - dated) <= timedelta(days=6)
        if fresh and (day == WEEKDAYS[local.weekday()] or (day == "today" and dated and
                                                            dated.replace(tzinfo=timezone.utc).astimezone(ET).date() == local.date())):
            return row["note_status"]
    return row.get("feed_status")


def last_name(name):
    parts = str(name or "").split()
    if len(parts) >= 3 and parts[-1].lower() in SUFFIXES:
        return " ".join(parts[-2:])
    return parts[-1] if parts else ""


def name_key(name):
    """A player's name for comparing two feeds: no accents, no punctuation, no Jr./Sr./II/III, lower case.
    'Nikola Jović' == 'Nikola Jovic', "Kel'el Ware" == 'Kelel Ware', 'Jimmy Butler III' == 'Jimmy Butler'."""
    import unicodedata
    plain = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    words = re.sub(r"[^a-z0-9 ]+", "", plain.lower().replace("-", " ")).split()
    while len(words) > 1 and words[-1] in {w.rstrip(".") for w in SUFFIXES}:
        words.pop()
    return " ".join(words)


def _pid(athlete):
    if not isinstance(athlete, dict):
        return None
    if athlete.get("id") not in (None, ""):
        return str(athlete["id"])
    for text in [athlete.get("uid") or ""] + [str((l or {}).get("href") or "") for l in athlete.get("links") or []]:
        m = re.search(r"/id/(\d+)|~a:(\d+)", text)
        if m:
            return m.group(1) or m.group(2)
    return None


# ---------------------------------------------------------
# Feeds
# ---------------------------------------------------------

def parse_injury_feed(raw, teams):
    """ESPN's league injury report -> {abbr: [{"id", "name", "status", "body"}]}. Entries whose team or
    status can't be read are dropped (never guessed)."""
    by_name = {}
    for t in teams:
        for label in (t.get("name"), t.get("short"), t.get("nickname")):
            if label:
                by_name[label.lower()] = t["abbr"]
    out = {}
    for block in (raw or {}).get("injuries") or []:
        abbr = str(block.get("abbreviation") or "").upper() or by_name.get(str(block.get("displayName") or "").lower())
        for inj in block.get("injuries") or []:
            ath = inj.get("athlete") or {}
            team_abbr = abbr or str(((ath.get("team") or {}).get("abbreviation")) or "").upper()
            details = inj.get("details") if isinstance(inj.get("details"), dict) else {}
            raw = inj.get("status") or (inj.get("type") or {}).get("description") or ""
            fantasy = ((details.get("fantasyStatus") or {}).get("description") or (details.get("fantasyStatus") or {}).get("abbreviation")
                       if isinstance(details.get("fantasyStatus"), dict) else None)
            feed_status = norm_status(raw) or norm_status(fantasy)
            note_status, note_day = note_designation(inj.get("shortComment"))
            pid, name = _pid(ath), ath.get("displayName") or ath.get("fullName")
            if not (team_abbr and pid and name):
                continue                                     # can't say who or which team: never guessed
            body = details.get("type") or details.get("location")
            out.setdefault(team_abbr, []).append({
                "id": pid, "name": name, "status": feed_status, "feed_status": feed_status, "raw_status": str(raw)[:40],
                "fantasy": fantasy, "note_status": note_status, "note_day": note_day, "date": _utc(inj.get("date")),
                "body": str(body).lower() if body and str(body).lower() not in ("other", "not specified") else None})
    for rows in out.values():
        rows.sort(key=lambda r: (-SEVERITY.get(r["status"] or "", -1), r["name"]))
    return out


def for_game(rows, start):
    """The team's listed players with their designation for this game; unreadable ones are returned apart."""
    known, unclear = [], []
    for x in rows:
        st = designation(x, start)
        (known if st else unclear).append({**x, "status": st})
    known.sort(key=lambda r: (-SEVERITY[r["status"]], r["name"]))
    return known, unclear


def live_feeds():
    import nba_data
    feeds = {"injuries": None, "injuries_at": None, "lineups": [], "lineups_at": None}
    try:
        raw, at = nba_data._providers["injury_feed"]()
        feeds["injuries"] = parse_injury_feed(raw, nba_data.teams()) if raw else None
        feeds["injuries_at"] = datetime.fromtimestamp(at, timezone.utc).replace(tzinfo=None) if at else None
    except Exception:   # noqa: BLE001  feed unavailable: these stories simply aren't made
        pass
    try:
        games, at = nba_data._providers["lineups"]()
        feeds["lineups"], feeds["lineups_at"] = games or [], _utc(at) if at else None
    except Exception:   # noqa: BLE001
        pass
    return feeds


def _slate(games, now):
    """Today's games (Eastern date) that haven't started, with their start times."""
    today = now.replace(tzinfo=timezone.utc).astimezone(ET).strftime("%Y-%m-%d")
    out = []
    for g in games or []:
        start = _utc(g.get("scheduled_start"))
        if not start or game_date(g.get("scheduled_start")) != today:
            continue
        if g.get("status_state") not in (None, "", "pre", "scheduled"):
            continue
        from sportsroom.detect import PLACEHOLDER_TEAMS
        teams = [str(g.get(k) or "").strip().upper() for k in ("home_abbreviation", "visitor_abbreviation")]
        if all(t and t not in PLACEHOLDER_TEAMS for t in teams):
            out.append((start, g))
    return sorted(out, key=lambda x: x[0])


def _team(ctx, abbr):
    return dict(ctx.team_info(abbr))


# ---------------------------------------------------------
# Matchup injury reports
# ---------------------------------------------------------

def matchup_reports(games, feeds, rosters, ctx, cfg, now):
    R = cfg["injury_report"]
    if not R["enabled"] or feeds.get("injuries") is None:
        return []
    out = []
    for start, g in _slate(games, now):
        if not (start - timedelta(hours=R["hours_before_tip"]) <= now <= start - timedelta(minutes=5)):
            continue
        reasons = []
        age = (now - feeds["injuries_at"]).total_seconds() / 60 if feeds.get("injuries_at") else None
        if age is None or age > R["max_feed_age_min"]:
            reasons.append(f"the injury report data is {int(age) if age is not None else '?'} minutes old")
        sides = []
        for abbr in (g["visitor_abbreviation"], g["home_abbreviation"]):
            listed, unclear = for_game(feeds["injuries"].get(abbr, []), start)
            for x in unclear:                                # never invented, never silently dropped
                reasons.append(f"{x['name']}'s designation couldn't be read from the feed ({x['raw_status'] or 'blank'})")
            roster = rosters.get(abbr)
            if not roster:
                reasons.append(f"Bluff has no current {abbr} roster to check names against")
            else:
                on_roster = {p["id"] for p in roster.get("players") or []}
                for x in listed:
                    if x["id"] not in on_roster:
                        reasons.append(f"{x['name']} isn't on the {abbr} roster in Bluff's data")
            sides.append({**_team(ctx, abbr), "players": [{"id": x["id"], "name": x["name"], "status": x["status"], "body": x["body"],
                                                           "status_label": STATUS_LABEL[x["status"]]} for x in listed]})
        if not any(s["players"] for s in sides):
            continue                                         # nobody listed for either team: nothing to report
        facts = {"kind": "matchup_injury_report", "final": True, "date": _iso(now), "game_id": str(g["id"]),
                 "away": sides[0], "home": sides[1], "date_short": _md(start), "day": _day_name(start),
                 "start": _iso(start), "valid_until": _iso(start), "feed_updated": _iso(feeds.get("injuries_at")),
                 "listed": sum(len(s["players"]) for s in sides), "verified": not reasons, "verify_notes": reasons}
        out.append({"dedupe_key": f"matchup_injuries:{g['id']}", "kind": "matchup_injury_report", "score": 95,
                    "game_id": str(g["id"]), "player_id": None, "team_abbr": sides[1]["abbr"], "facts": facts})
    return out


# ---------------------------------------------------------
# Player status updates (changes after the report)
# ---------------------------------------------------------

def status_updates(games, feeds, previous, rosters, ctx, cfg, now, was_listed=lambda pid, game_id: False):
    """Compare the injury feed with the last snapshot. Returns (events, new_snapshot). A player leaving the
    report has to stay off it for two checks in a row before it counts (one missing row is not news).
    Order: a game's team vs. team injury report comes first. Changes before the report window opens
    (injury_report.hours_before_tip before tip-off) update the snapshot quietly and show in the report;
    only changes after that are status updates."""
    P = cfg["player_status"]
    feed = feeds.get("injuries")
    if feed is None:
        return [], previous
    snap = {"players": dict((previous or {}).get("players") or {}), "at": _iso(feeds.get("injuries_at"))}
    if previous and previous.get("at") == snap["at"]:
        return [], previous                                  # same feed as last time: nothing can have changed
    first = not (previous or {}).get("players")
    playing = {}
    for start, g in _slate(games, now):
        for abbr in (g["visitor_abbreviation"], g["home_abbreviation"]):
            playing.setdefault(abbr, (start, g))
    current, unclear = {}, set()
    for abbr, rows in feed.items():
        start = playing.get(abbr, (None, None))[0]
        for x in rows:
            st = designation(x, start)
            if st:
                current[x["id"]] = {"id": x["id"], "name": x["name"], "body": x["body"], "status": st, "team": abbr}
            else:
                unclear.add(x["id"])                 # still listed, designation unreadable: not a change, not a removal
    events = []
    fresh = feeds.get("injuries_at") and (now - feeds["injuries_at"]).total_seconds() / 60 <= cfg["injury_report"]["max_feed_age_min"]
    for pid in set(current) | set(snap["players"]):
        now_row, before = current.get(pid), snap["players"].get(pid)
        if now_row:
            snap["players"][pid] = {"team": now_row["team"], "status": now_row["status"], "name": now_row["name"],
                                    "body": now_row["body"], "missing": 0}
        elif before and pid in unclear:
            continue
        elif before:
            missing = int(before.get("missing") or 0) + 1
            if missing < 2:
                snap["players"][pid] = {**before, "missing": missing}
                continue
            snap["players"].pop(pid, None)
        if first or not P["enabled"]:
            continue
        old = (before or {}).get("status")
        new = now_row["status"] if now_row else None
        if old == new:
            continue
        row = now_row or before
        team = row["team"]
        if team not in playing:
            continue                                         # only game-day news
        start, g = playing[team]               # any rostered player counts, whatever his stats (or none)
        if now < start - timedelta(hours=cfg["injury_report"]["hours_before_tip"]):
            continue      # before the game's injury report: the report will carry this designation (and a
                          # change that only comes from the game day starting is not news either)
        if new is None:
            change = "removed"
        elif old is None:
            change = "listed"
        else:
            change = "downgraded" if SEVERITY[new] > SEVERITY[old] else "upgraded" if SEVERITY[new] < SEVERITY[old] else "changed"
        if change == "changed":
            continue
        if new == "available":
            # Confirmed available. Posted only for a player who was on this game's injury report, as its own
            # kind of post; a player who was never listed for this game gets no post at all.
            if old and old != "available" and was_listed(pid, str(g["id"])) and cfg.get("player_available", {}).get("enabled", True):
                events.append(availability_event(g, start, pid, row, old, team, rosters, ctx, fresh, now))
            continue
        reasons = [] if fresh else ["the injury report data isn't fresh"]
        roster = rosters.get(team)
        if not roster or pid not in {p["id"] for p in roster.get("players") or []}:
            reasons.append(f"{row['name']} isn't on the {team} roster in Bluff's data")
        facts = {"kind": "player_status", "final": True, "date": _iso(now), "game_id": str(g["id"]),
                 "player": {"id": pid, "name": row["name"], "team": team}, "team": _team(ctx, team),
                 "status": new, "previous": old, "change": change, "body": row.get("body"),
                 "status_label": STATUS_LABEL.get(new) if new else None, "previous_label": STATUS_LABEL.get(old) if old else None,
                 "day": _day_name(start), "valid_until": _iso(start), "verified": not reasons, "verify_notes": reasons,
                 "matchup": {"away": g["visitor_abbreviation"], "home": g["home_abbreviation"]}}
        events.append({"dedupe_key": f"status:{pid}:{g['id']}:{old or 'none'}>{new or 'none'}", "kind": "player_status",
                       "score": 80, "game_id": str(g["id"]), "player_id": pid, "team_abbr": team,
                       "facts": facts})
    return events, snap


def _when(start):
    """'tonight' for a game starting at 5 p.m. Eastern or later, otherwise 'today'."""
    return "tonight" if start.replace(tzinfo=timezone.utc).astimezone(ET).hour >= 17 else "today"


def availability_event(g, start, pid, row, old, team, rosters, ctx, fresh, now):
    reasons = [] if fresh else ["the injury report data isn't fresh"]
    roster = rosters.get(team)
    if not roster or str(pid) not in {str(p["id"]) for p in roster.get("players") or []}:
        reasons.append(f"{row['name']} isn't on the {team} roster in Bluff's data")
    opp = g["home_abbreviation"] if g["visitor_abbreviation"] == team else g["visitor_abbreviation"]
    facts = {"kind": "player_available", "final": True, "date": _iso(now), "game_id": str(g["id"]),
             "player": {"id": str(pid), "name": row["name"], "team": team}, "team": _team(ctx, team), "opponent": _team(ctx, opp),
             "status": "available", "previous": old, "previous_label": STATUS_LABEL.get(old), "when": _when(start),
             "day": _day_name(start), "valid_until": _iso(start), "verified": not reasons, "verify_notes": reasons,
             "was_on_report": True}
    return {"dedupe_key": f"available:{pid}:{g['id']}", "kind": "player_available", "score": 80, "game_id": str(g["id"]),
            "player_id": str(pid), "team_abbr": team, "facts": facts}


def listed_for_game(db):
    """was_listed(pid, game_id): True when Bluff's own records show the player on that game's injury report:
    in the game's team vs. team report, or in an earlier status update for that game with a designation."""
    import json
    cache = {}

    def was_listed(pid, game_id):
        if game_id not in cache:
            seen = set()
            for row in db.scalars(select(StoryEvent).where(StoryEvent.game_id == str(game_id),
                                                           StoryEvent.kind.in_(("matchup_injury_report", "player_status")))).all():
                f = json.loads(row.facts_json or "{}")
                if row.kind == "player_status":
                    if f.get("status") and f.get("status") != "available":
                        seen.add(str((f.get("player") or {}).get("id")))
                else:
                    for side in (f.get("away") or {}, f.get("home") or {}):
                        seen |= {str(x.get("id")) for x in side.get("players") or [] if x.get("status") != "available"}
            cache[game_id] = seen
        return str(pid) in cache[game_id]
    return was_listed


# ---------------------------------------------------------
# Confirmed lineups
# ---------------------------------------------------------

def lineup_alerts(games, feeds, rosters, ctx, cfg, now):
    L = cfg["lineups"]
    if not L["enabled"]:
        return []
    out = []
    slate = {frozenset((g["home_abbreviation"], g["visitor_abbreviation"])): (start, g) for start, g in _slate(games, now)}
    for lg in feeds.get("lineups") or []:
        teams = lg.get("teams") or []
        key = frozenset(t.get("team_abbr") for t in teams)
        if key not in slate:
            continue
        start, g = slate[key]
        if now >= start:
            continue
        for t in teams:
            if str(t.get("status") or "").lower() != "confirmed":
                continue                                     # "expected" lineups are projections: never posted
            abbr = t.get("team_abbr")
            starters = [p for p in t.get("players") or [] if p.get("role") == "starter"]
            names = [p.get("name") or p.get("player_name") for p in starters]
            reasons = []
            if len(names) != 5 or not all(names):
                reasons.append(f"PropLine lists {len(names)} starters")
            roster = {name_key(p["name"]) for p in (rosters.get(abbr) or {}).get("players") or []}
            for n in names:
                # Same person, same spelling apart from accents, punctuation and suffixes: "Nikola Jovic" is
                # ESPN's "Nikola Jović", "Kelel Ware" is "Kel'el Ware". Anyone else still fails the check.
                if n and roster and name_key(n) not in roster:
                    reasons.append(f"{n} isn't on the {abbr} roster in Bluff's data")
            if not roster:
                reasons.append(f"Bluff has no current {abbr} roster to check names against")
            facts = {"kind": "lineup", "final": True, "date": _iso(now), "game_id": str(g["id"]), "team": _team(ctx, abbr),
                     "starters": [{"name": n, "last": last_name(n)} for n in names], "day": _day_name(start),
                     "opponent": _team(ctx, next(iter(key - {abbr}))) if len(key) == 2 else None,
                     "valid_until": _iso(start), "verified": not reasons, "verify_notes": reasons}
            out.append({"dedupe_key": f"lineup:{g['id']}:{abbr}", "kind": "lineup", "score": 90, "game_id": str(g["id"]),
                        "player_id": None, "team_abbr": abbr, "facts": facts})
    return out


# ---------------------------------------------------------
# Tournaments: NBA Cup, Play-In, playoffs
# ---------------------------------------------------------

NEXT_CUP_ROUND = {"quarterfinal": "Semifinals", "semifinal": "Championship"}


def _cup_stage(label):
    m = re.search(r"\b(Quarterfinal|Semifinal|Championship|Final)", label or "", re.I)
    return m.group(1).lower() if m else None


CUP_STAGE_LABEL = {"quarterfinal": "Quarterfinals", "semifinal": "Semifinals", "championship": "Championship", "final": "Championship"}
COMPETITION = {"nba_cup": "NBA Cup", "play_in": "Play-In Tournament", "playoffs": "NBA Playoffs"}


def _stage(kind, label):
    """(stage key, display label) for a tournament game; (None, None) for an NBA Cup group-stage game."""
    if kind == "nba_cup":
        st = _cup_stage(label)
        return (st, CUP_STAGE_LABEL[st]) if st else (None, None)
    if kind == "play_in":
        return "play_in", "Play-In Tournament"
    game = re.search(r"Game (\d+)", label or "")
    rnd = re.search(r"Round (\d+)", label or "")
    where = "NBA Finals" if "Finals" in (label or "") else f"Round {rnd.group(1)}" if rnd else "Playoffs"
    return "playoffs", f"{where}, Game {game.group(1)}" if game else where


def _et(start):
    return start.replace(tzinfo=timezone.utc).astimezone(ET)


def _time_et(start):
    d = _et(start)
    return f"{d.strftime('%I').lstrip('0')}:{d.strftime('%M')} {d.strftime('%p')} ET"


def _date_label(start):
    d = _et(start)
    return f"{d.strftime('%a').upper()}, {d.strftime('%b').upper()} {d.day}"


def _side(ctx, abbr, score=None):
    out = _team(ctx, abbr)
    if score is not None:
        out["score"] = score
    return out


def tournament_events(games, boxes, ctx, cfg, now):
    """NBA Cup knockout games, the Play-In and the playoffs.

    Results: one story per finished game (both teams real, whole-number scores).
    Previews: posted as the games approach (within preview_hours_before of tip-off), never with a
    placeholder team. Exactly two games of one competition on one day share one story; one game gets its
    own; a day with three or more gets one story per game, so no matchup is ever left out."""
    from sportsroom.detect import real_team, score as whole
    T = cfg["tournament"]
    if not T["enabled"]:
        return []
    out = []
    finals = {b["game_id"]: b for b in boxes}
    days = {}
    for g in games or []:
        sp = g.get("special") or {}
        kind, label = sp.get("kind"), sp.get("label") or ""
        if kind not in COMPETITION:
            continue
        stage, stage_label = _stage(kind, label)
        if not stage:
            continue                                         # NBA Cup group stage: an ordinary game
        start = _utc(g.get("scheduled_start"))
        if start is None:
            continue
        confirmed = real_team(ctx, g.get("visitor_abbreviation")) and real_team(ctx, g.get("home_abbreviation"))
        if g.get("status_state") in (None, "", "pre", "scheduled"):
            days.setdefault((kind, _et(start).date()), []).append((start, g, stage, stage_label, confirmed))
        box = finals.get(str(g["id"]))
        if not box or not confirmed:
            continue
        hs, as_ = whole(box["home"].get("score")), whole(box["away"].get("score"))
        if hs is None or as_ is None or hs == as_ or not (real_team(ctx, box["home"]["abbr"]) and real_team(ctx, box["away"]["abbr"])):
            continue
        win, lose = (box["home"], box["away"]) if hs > as_ else (box["away"], box["home"])
        facts = {"kind": "tournament", "final": True, "date": box["date"], "occurred_at": final_time(box), "game_id": box["game_id"], "event": kind,
                 "competition": COMPETITION[kind], "stage": stage, "stage_label": stage_label, "label": label,
                 "year": start.year, "date_label": _date_label(start),
                 "winner": _team(ctx, win["abbr"]), "loser": _team(ctx, lose["abbr"]),
                 "away": _side(ctx, box["away"]["abbr"], as_), "home": _side(ctx, box["home"]["abbr"], hs),
                 "score": {"winner": max(hs, as_), "loser": min(hs, as_)}, "verified": True, "verify_notes": []}
        if kind == "nba_cup" and stage in ("championship", "final"):
            # The NBA Cup Final: a championship story (its own wording and the champions graphic).
            facts.update(sub="cup_champion", next_round=None, champion=_team(ctx, win["abbr"]))
        elif kind == "nba_cup":
            facts.update(sub="cup_result", next_round=NEXT_CUP_ROUND.get(stage))
        elif kind == "play_in":
            facts.update(sub="play_in")
        else:
            m = re.search(r"Game (\d+)", label)
            facts.update(sub="playoff_game", game_number=int(m.group(1)) if m else None)
        out.append({"dedupe_key": f"tournament:{box['game_id']}", "kind": "tournament", "score": 92, "game_id": box["game_id"],
                    "player_id": None, "team_abbr": win["abbr"], "facts": facts})
    if T.get("previews", True):
        for (kind, _day), rows in days.items():
            rows.sort(key=lambda r: r[0])
            if len(rows) == 2 and all(r[4] for r in rows):
                groups = [rows]                              # exactly two on one day: one story, both games
            elif len(rows) == 2:
                continue                                     # a team isn't decided yet: wait, never post half a day
            else:
                groups = [[r] for r in rows if r[4]]         # one game, or 3+: each game on its own
            for group in groups:
                first, last = group[0][0], group[-1][0]
                if not (first - timedelta(hours=T["preview_hours_before"]) <= now <= first - timedelta(minutes=5)):
                    continue
                stage_label = group[0][3] if len({r[3] for r in group}) == 1 else None
                gl = [{"game_id": str(g["id"]), "away": _team(ctx, g["visitor_abbreviation"]), "home": _team(ctx, g["home_abbreviation"]),
                       "start": _iso(st), "time": _time_et(st), "stage_label": sl} for st, g, _, sl, _ in group]
                facts = {"kind": "tournament", "sub": "preview", "final": True, "date": _iso(now), "event": kind,
                         "competition": COMPETITION[kind], "stage": group[0][2], "stage_label": stage_label or group[0][3],
                         "year": first.year, "day": _day_name(first), "date_label": _date_label(first), "games": gl,
                         "valid_until": _iso(first), "relevant_until": _iso(last + timedelta(hours=3)),
                         "verified": True, "verify_notes": []}
                ids = "-".join(x["game_id"] for x in gl)
                out.append({"dedupe_key": f"tournament:preview:{ids}", "kind": "tournament", "score": 91, "game_id": gl[0]["game_id"],
                            "player_id": None, "team_abbr": gl[0]["home"]["abbr"], "facts": facts})
    return out


# ---------------------------------------------------------
# Standings: a new No. 1 seed
# ---------------------------------------------------------

def standings_events(standings, previous, ctx, cfg, now):
    S = cfg["standings"]
    rows = {}
    for r in standings or []:
        abbr = ((r.get("team") or {}).get("abbreviation") or "").upper()
        if abbr and r.get("conference") and r.get("conference_rank"):
            rows[abbr] = r
    snap = {abbr: {"conference": r["conference"], "rank": r["conference_rank"]} for abbr, r in rows.items()}
    if not S["enabled"] or not previous or not rows:
        return [], snap if rows else previous
    out = []
    for abbr, r in rows.items():
        before = previous.get(abbr)
        games = (r.get("wins") or 0) + (r.get("losses") or 0)
        if r["conference_rank"] != 1 or not before or before.get("rank") == 1 or games < S["min_games"]:
            continue
        day = now.replace(tzinfo=timezone.utc).astimezone(ET).strftime("%Y-%m-%d")
        facts = {"kind": "standings", "sub": "top_seed", "final": True, "date": _iso(now), "team": _team(ctx, abbr),
                 "conference": r["conference"], "seed": 1, "previous_seed": before.get("rank"),
                 "record": {"wins": r["wins"], "losses": r["losses"]}, "verified": True, "verify_notes": []}
        out.append({"dedupe_key": f"standings:top:{r['conference']}:{abbr}:{day}", "kind": "standings", "score": 70,
                    "game_id": None, "player_id": None, "team_abbr": abbr, "facts": facts})
    return out, snap


# ---------------------------------------------------------
# Notable and surprising records
# ---------------------------------------------------------

def record_events(boxes, ctx, cfg, recent=lambda abbr: False):
    """A stretch that runs against the team's season: a winning team going 1-8, a losing team going 8-1.
    Built only from the cached schedule, and only once it includes tonight's game."""
    R = cfg["records"]
    if not R["enabled"]:
        return []
    out = []
    for box in boxes:
        for side in ("home", "away"):
            abbr = box[side]["abbr"]
            if recent(abbr):
                continue
            sched = ctx.schedule(abbr) or []
            done = [g for g in sched if g.get("result") in ("W", "L")]
            if not done or str(done[-1].get("id")) != str(box["game_id"]) or len(done) < R["min_season_games"]:
                continue
            results = [g["result"] for g in done]
            season_w = results.count("W")
            season_pct = season_w / len(results)
            best = None
            for n in range(R["min_n"], min(15, len(results)) + 1):
                last = results[-n:]
                w = last.count("W")
                prior = results[:-n]
                prior_pct = (prior.count("W") / len(prior)) if prior else season_pct
                if w / n <= 0.2 and prior_pct >= 0.55:
                    best = ("cold", n, w, n - w)
                elif w / n >= 0.8 and prior_pct <= 0.45:
                    best = ("hot", n, w, n - w)
            if not best:
                continue
            mood, n, w, l = best
            facts = {"kind": "records", "sub": mood, "final": True, "date": box["date"], "occurred_at": final_time(box), "game_id": box["game_id"],
                     "team": _team(ctx, abbr), "last_n": n, "wins": w, "losses": l,
                     "season": {"wins": season_w, "losses": len(results) - season_w}, "verified": True, "verify_notes": []}
            out.append({"dedupe_key": f"records:{abbr}:{box['game_id']}", "kind": "records", "score": 60 + n,
                        "game_id": box["game_id"], "player_id": None, "team_abbr": abbr, "facts": facts})
    return out


# ---------------------------------------------------------
# Entry point (one scan)
# ---------------------------------------------------------

def scan(db, games, boxes, ctx, cfg, rosters=None, feeds=None, standings=None, now=None):
    now = now or utcnow()
    feeds = feeds if feeds is not None else live_feeds()
    if rosters is None:
        from sportsroom.detect_more import live_rosters
        rosters = live_rosters()
    events = matchup_reports(games, feeds, rosters, ctx, cfg, now)
    prev = config.get_setting(db, "injury_feed_state", {}) or {}
    more, snap = status_updates(games, feeds, prev, rosters, ctx, cfg, now, listed_for_game(db))
    if snap is not prev:
        config.put_setting(db, "injury_feed_state", snap)
    events += more
    events += lineup_alerts(games, feeds, rosters, ctx, cfg, now)
    events += tournament_events(games, boxes, ctx, cfg, now)
    if standings is None:
        import nba_data
        standings = nba_data._providers["standings"]() or []
    prev_st = config.get_setting(db, "standings_state", {}) or {}
    more, snap = standings_events(standings, prev_st, ctx, cfg, now)
    if snap is not prev_st and snap:
        config.put_setting(db, "standings_state", snap)
    events += more
    week = now - timedelta(days=cfg["records"]["cooldown_days"])
    recent = set(db.scalars(select(StoryEvent.team_abbr).where(StoryEvent.kind == "records", StoryEvent.detected_at >= week)).all())
    events += record_events(boxes, ctx, cfg, lambda abbr: abbr in recent)
    return events
