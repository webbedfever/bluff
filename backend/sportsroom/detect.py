"""Find noteworthy NBA events in data Bluff already has. No new provider, no extra requests:
finished games come from the live game cache or the game archive, season averages from the
league table, game logs from the player cache, and streaks from team schedules.

Only FINAL games are used, so a story never celebrates numbers that can still change.
Each event has a dedupe key (one per player per game, one per team per game, one per streak
mark, one per night), stored once in story_events, so nothing is covered twice.
"""

import json
import re
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from models import Story, StoryEvent, utcnow

STAT_KEYS = {"PTS": "pts", "REB": "reb", "AST": "ast", "STL": "stl", "BLK": "blk", "TO": "to", "MIN": "min", "+/-": "pm"}


def _int(value):
    try:
        return int(float(str(value).replace("+", "")))
    except (TypeError, ValueError):
        return None


def score(value):
    """A final score is a whole number: 102.0 and "102" both become 102 (None stays None)."""
    if value is None or value == "":
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f


# Not a team yet: tournament brackets list these until a game decides who plays.
PLACEHOLDER_TEAMS = {"", "TBD", "TBA", "TBC", "UNK", "UNKNOWN", "NONE", "NULL", "N/A", "NA", "?", "W1", "W2"}


def real_team(ctx, abbr):
    """True only for an actual NBA team Bluff knows (never TBD/TBA or a bracket slot)."""
    a = str(abbr or "").strip().upper()
    if a in PLACEHOLDER_TEAMS or not re.fullmatch(r"[A-Z]{2,4}", a):
        return False
    info = ctx.team_info(a) or {}
    return bool(info.get("name")) and info["name"].upper() != a


def _pair(value):
    m = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", str(value or ""))
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def player_line(stats):
    """ESPN box-score strings -> whole numbers. Missing stats stay None (never guessed)."""
    line = {}
    for src, key in STAT_KEYS.items():
        line[key] = _int(stats.get(src))
    line["fgm"], line["fga"] = _pair(stats.get("FG"))
    line["fg3m"], line["fg3a"] = _pair(stats.get("3PT"))
    line["ftm"], line["fta"] = _pair(stats.get("FT"))
    return line


def box_from_compact(game_id, compact):
    """A compact game (nba_data.compact_game) -> one normalized box, or None if unusable."""
    if not compact or not compact.get("header"):
        return None
    head = compact["header"]
    final = bool(compact.get("final")) or (head.get("state") == "post" and head.get("completed"))
    home, away = head.get("home") or {}, head.get("away") or {}
    if not home.get("abbr") or not away.get("abbr"):
        return None
    teams = {}
    for t in compact.get("box") or []:
        players = []
        for p in t.get("players") or []:
            if p.get("dnp"):
                continue
            players.append({"id": str(p["id"]), "name": p.get("name") or "", "jersey": p.get("jersey"),
                            "position": p.get("position"), "starter": p.get("starter"), "line": player_line(p.get("stats") or {})})
        teams[t.get("team")] = players
    return {"game_id": str(game_id), "date": head.get("date"), "final": final,
            "period": head.get("period"), "detail": head.get("detail"),           # live posts: Q1 and halftime only
            "postseason": bool(head.get("postseason")),
            "home": {"abbr": home["abbr"], "name": home.get("name"), "score": score(home.get("score"))},
            "away": {"abbr": away["abbr"], "name": away.get("name"), "score": score(away.get("score"))},
            "teams": teams, "plays": compact.get("plays") or []}


# ---------------------------------------------------------
# Context helpers (all read-only, all from caches)
# ---------------------------------------------------------

class Context:
    """What the detector may look up. The real one reads nba_data; tests pass their own."""

    def __init__(self, team_info, season_avg, game_log, schedule):
        self.team_info = team_info        # abbr -> {"abbr","name","short","color","alt_color"}
        self.season_avg = season_avg      # player_id -> {"pts","reb","ast","gp"} or None
        self.game_log = game_log          # player_id -> (games list, season gp) or None
        self.schedule = schedule          # abbr -> list of games (oldest first) or None


def live_context():
    import nba_data

    def team_info(abbr):
        t = nba_data.team_by_abbr(abbr)
        return {"abbr": t["abbr"], "name": t["name"], "short": t.get("short"), "color": t.get("color"),
                "alt_color": t.get("alt_color")} if t else {"abbr": abbr, "name": abbr, "short": abbr}

    def season_avg(player_id):
        row = nba_data.league_row(player_id)
        return {k: row.get(k) for k in ("pts", "reb", "ast", "gp")} if row else None

    def game_log(player_id):
        cached = nba_data.get(f"player:{player_id}") or {}
        games = cached.get("games")
        row = nba_data.league_row(player_id) or {}
        return (games, row.get("gp")) if games else None

    def schedule(abbr):
        try:
            return nba_data.team_schedule(abbr)
        except Exception:
            return None

    return Context(team_info, season_avg, game_log, schedule)


def _r1(x):
    return None if x is None else round(float(x), 1)


def _pct(made, att):
    return round(made * 100 / att) if made is not None and att else None


def _season_high(ctx, player_id, game_id, pts):
    """True only when the cached game log covers the whole season so far and tonight beats all of it."""
    found = ctx.game_log(player_id)
    if not found or pts is None:
        return None
    games, gp = found
    previous = [g for g in games if str(g.get("event_id")) != str(game_id)]
    if not gp or len(previous) < int(gp) - 1:          # log incomplete: don't claim a season high
        return None
    best = max(((g.get("stats") or {}).get("pts") or 0) for g in previous) if previous else 0
    return {"is_high": pts > best, "previous_best": int(best)}


def _team_highs(box, team_abbr, player_id):
    """{"pts": "team-high", "ast": "T-team-high"} for the stats where he led his team in this box score."""
    mates = box["teams"].get(team_abbr) or []
    out = {}
    for k in ("pts", "reb", "ast", "stl", "blk"):
        mine = next(((p["line"].get(k) or 0) for p in mates if p["id"] == player_id), 0)
        if not mine:
            continue
        others = [(p["line"].get(k) or 0) for p in mates if p["id"] != player_id]
        best_other = max(others) if others else 0
        if mine > best_other:
            out[k] = "team-high"
        elif mine == best_other:
            out[k] = "T-team-high"
    return out


def _season_counts(ctx, player_id, game_id, triple, pts):
    """How many triple-doubles / 40-point games he has this season, counting tonight. Only when the cached
    game log already includes tonight and covers every game he's played (otherwise no count is claimed)."""
    found = ctx.game_log(player_id)
    if not found or not (triple or (pts or 0) >= 40):
        return None
    games, gp = found
    games = [g for g in games if not g.get("postseason")]
    if not games or str(games[0].get("event_id")) != str(game_id) or not gp or len(games) < int(gp):
        return None
    def tens(g):
        st = g.get("stats") or {}
        return sum(1 for k in ("pts", "reb", "ast", "stl", "blk") if (st.get(k) or 0) >= 10)
    out = {}
    if triple:
        out["triple_doubles"] = sum(1 for g in games if tens(g) >= 3)
    if (pts or 0) >= 40:
        out["forty"] = sum(1 for g in games if ((g.get("stats") or {}).get("pts") or 0) >= 40)
        out["forty_mark"] = 40
    return out or None


# ---------------------------------------------------------
# Detectors
# ---------------------------------------------------------

def _base_facts(box, team_abbr, ctx):
    opp_side = "away" if box["home"]["abbr"] == team_abbr else "home"
    my_side = "home" if opp_side == "away" else "away"
    mine, theirs = box[my_side], box[opp_side]
    won = (mine.get("score") or 0) > (theirs.get("score") or 0)
    return {"game_id": box["game_id"], "date": box["date"], "occurred_at": final_time(box), "final": True, "postseason": box["postseason"],
            "team": {**ctx.team_info(team_abbr)}, "opponent": {**ctx.team_info(theirs["abbr"])},
            "home": my_side == "home", "result": "W" if won else "L",
            "score": {"team": mine.get("score"), "opp": theirs.get("score")}}


def player_events(box, ctx, cfg):
    P = cfg["player"]
    out = []
    for team_abbr, players in box["teams"].items():
        for p in players:
            ln = p["line"]
            pts, reb, ast, stl, blk = (ln.get(k) for k in ("pts", "reb", "ast", "stl", "blk"))
            if pts is None:
                continue
            avg = ctx.season_avg(p["id"]) or {}
            tens = sum(1 for v in (pts, reb, ast, stl, blk) if (v or 0) >= 10)
            fg_pct = _pct(ln.get("fgm"), ln.get("fga"))
            kinds = []
            if tens >= 3:
                kinds.append(("triple_double", 80 + max(0, pts - 20) + (reb or 0) // 2 + (ast or 0) // 2))
            if pts >= P["scoring_abs"]:
                kinds.append(("scoring", 70 + (pts - P["scoring_abs"]) * 3))
            if (pts >= P["big_double_pts"] and (reb or 0) >= P["big_double_reb"]):
                kinds.append(("big_double", 60 + (pts - P["big_double_pts"]) + (reb - P["big_double_reb"]) * 2))
            if (avg.get("pts") is not None and (avg.get("gp") or 0) >= P["breakout_min_gp"]
                    and pts >= P["breakout_min"] and pts >= avg["pts"] + P["breakout_over_avg"]):
                kinds.append(("breakout", 50 + int((pts - avg["pts"]) * 2)))
            if (ln.get("fga") or 0) >= P["efficient_fga"] and (fg_pct or 0) >= P["efficient_fg_pct"] and pts >= P["efficient_pts"]:
                kinds.append(("efficient", 55 + (fg_pct - P["efficient_fg_pct"])))
            if not kinds:
                continue
            kinds.sort(key=lambda k: -k[1])
            kind, score = kinds[0]
            high = _season_high(ctx, p["id"], box["game_id"], pts)
            if high and high["is_high"] and pts >= 25:
                score += 15
            facts = _base_facts(box, team_abbr, ctx)
            facts.update({
                "kind": kind, "also": [k for k, _ in kinds[1:]],
                "player": {"id": p["id"], "name": p["name"], "jersey": p.get("jersey"), "position": p.get("position"),
                           "team": team_abbr},
                "line": {k: ln.get(k) for k in ("pts", "reb", "ast", "stl", "blk", "to", "min", "fgm", "fga", "fg3m", "fg3a", "ftm", "fta")},
                "fg_pct": fg_pct,
                "season_avg": {"pts": _r1(avg.get("pts")), "reb": _r1(avg.get("reb")), "ast": _r1(avg.get("ast")),
                               "gp": int(avg["gp"]) if avg.get("gp") else None} if avg else None,
                "season_high": high if high and high["is_high"] else None,
                "triple_double": tens >= 3,
                "team_highs": _team_highs(box, team_abbr, p["id"]),
                "season_counts": None if box["postseason"] else _season_counts(ctx, p["id"], box["game_id"], tens >= 3, pts),
            })
            out.append({"dedupe_key": f"perf:{box['game_id']}:{p['id']}", "kind": kind, "score": int(score),
                        "game_id": box["game_id"], "player_id": p["id"], "team_abbr": team_abbr, "facts": facts})
    return out


def _max_deficit(box, winner_side):
    """Largest deficit the winner overcame, from the play-by-play scores (None without plays)."""
    worst, when = 0, None
    for play in box["plays"]:
        h, a = play.get("home_score"), play.get("away_score")
        if h is None or a is None:
            continue
        deficit = (a - h) if winner_side == "home" else (h - a)
        if deficit > worst:
            worst, when = deficit, play.get("period")
    return (worst, when) if box["plays"] else (None, None)


def _streak(ctx, abbr, game_id):
    """The team's current winning streak including this game, from its cached schedule (None if unverifiable)."""
    games = ctx.schedule(abbr)
    if not games:
        return None
    done = [g for g in games if g.get("result") in ("W", "L")]
    if not done or str(done[-1].get("id")) != str(game_id) or done[-1]["result"] != "W":
        return None
    n = 0
    for g in reversed(done):
        if g["result"] != "W":
            break
        n += 1
    return n


def team_events(box, ctx, cfg):
    T = cfg["team"]
    hs, as_ = box["home"].get("score"), box["away"].get("score")
    if hs is None or as_ is None or hs == as_:
        return []
    side = "home" if hs > as_ else "away"
    winner, loser = box[side], box["away" if side == "home" else "home"]
    margin = abs(hs - as_)
    facts = _base_facts(box, winner["abbr"], ctx)
    facts["margin"] = margin
    kinds = []
    deficit, period = _max_deficit(box, side)
    if deficit is not None and deficit >= T["comeback_deficit"]:
        kinds.append(("comeback", 60 + int(deficit * 1.5)))
        facts["comeback"] = {"deficit": deficit, "period": period}
    if margin >= T["blowout_margin"]:
        kinds.append(("blowout", 45 + margin))
    if winner.get("score", 0) >= T["offense_pts"]:
        kinds.append(("offense", 45 + (winner["score"] - T["offense_pts"])))
    if loser.get("score", 999) <= T["defense_opp_pts"]:
        kinds.append(("defense", 40 + (T["defense_opp_pts"] - loser["score"])))
    out = []
    if kinds:
        kinds.sort(key=lambda k: -k[1])
        facts["kind"] = kinds[0][0]
        facts["also"] = [k for k, _ in kinds[1:]]
        out.append({"dedupe_key": f"team:{box['game_id']}:{winner['abbr']}", "kind": kinds[0][0], "score": int(kinds[0][1]),
                    "game_id": box["game_id"], "player_id": None, "team_abbr": winner["abbr"], "facts": facts})
    streak = _streak(ctx, winner["abbr"], box["game_id"])
    if streak and streak in T["streak_marks"]:
        f = _base_facts(box, winner["abbr"], ctx)
        f.update({"kind": "streak", "streak": streak, "margin": margin})
        out.append({"dedupe_key": f"streak:{winner['abbr']}:{streak}:{box['game_id']}", "kind": "streak", "score": 50 + streak * 3,
                    "game_id": box["game_id"], "player_id": None, "team_abbr": winner["abbr"], "facts": f})
    return out


def night_event(boxes, all_final, ctx, cfg):
    """Top scorers of a finished night (all of the date's games final)."""
    N = cfg["night"]
    if not N["enabled"] or not all_final or len(boxes) < N["min_games"]:
        return []
    rows = []
    for box in boxes:
        for abbr, players in box["teams"].items():
            opp = box["away"]["abbr"] if box["home"]["abbr"] == abbr else box["home"]["abbr"]
            for p in players:
                if p["line"].get("pts") is not None:
                    rows.append({"id": p["id"], "name": p["name"], "team": abbr, "opponent": opp, "game_id": box["game_id"],
                                 "pts": p["line"]["pts"], "reb": p["line"].get("reb"), "ast": p["line"].get("ast")})
    rows.sort(key=lambda r: (-r["pts"], -(r["reb"] or 0)))
    top = rows[:N["top"]]
    if not top:
        return []
    date = game_date(boxes[0]["date"])
    facts = {"kind": "night", "final": True, "date": date, "occurred_at": max(final_time(b) for b in boxes), "games": len(boxes), "leaders": top}
    return [{"dedupe_key": f"night:{date}", "kind": "night", "score": 40 + top[0]["pts"] // 2, "game_id": None,
             "player_id": top[0]["id"], "team_abbr": top[0]["team"], "facts": facts}]


FINAL_SEEN = "final_seen"


def mark_final(db, boxes, now=None):
    """Remember when Bluff first saw each game final (its real completion time, to within one scan).
    Kept across restarts, so a restart that re-reads yesterday's box scores can't make them look new."""
    from sportsroom import config
    now = now or utcnow()
    seen = dict(config.get_setting(db, FINAL_SEEN) or {})
    changed = False
    for box in boxes:
        gid = str(box["game_id"])
        if gid not in seen:
            seen[gid] = now.isoformat() + "Z"
            changed = True
        box["final_at"] = seen[gid]
    if changed:
        cutoff = now - timedelta(days=4)
        seen = {k: v for k, v in seen.items() if (_when(v) or now) >= cutoff}
        config.put_setting(db, FINAL_SEEN, seen)


def final_time(box, now=None):
    """When a final game's result became news: when Bluff first saw it final, but never later than
    3h15m after tip-off (a game first noticed after a restart or an outage still counts as having ended
    then). Without a sighting: about 2.5 hours after tip-off. Never later than now.
    Old-news, fresh-start and freshness checks use this, not tip-off."""
    start = _when(box.get("date"))
    if start is None:
        return None
    now = now or utcnow()
    seen = _when(box.get("final_at"))
    end = min(seen, start + timedelta(hours=3, minutes=15)) if seen else start + timedelta(hours=2, minutes=30)
    return min(end, now).isoformat() + "Z"


def detect(boxes, ctx, cfg, all_final_by_date=None):
    """All candidate events for these final boxes, best first."""
    from sportsroom import performance
    events = []
    finals = [b for b in boxes if b and b["final"]]
    for box in finals:
        events += performance.final_events(box, ctx, cfg, _base_facts, None)
        events += team_events(box, ctx, cfg)
    by_date = {}
    for box in finals:
        by_date.setdefault(game_date(box["date"]), []).append(box)
    for date, day in by_date.items():
        events += night_event(day, (all_final_by_date or {}).get(date, False), ctx, cfg)
    events.sort(key=lambda e: -e["score"])
    return events


def game_date(iso):
    """The game's date the way the NBA dates it: tipoff in US Eastern time (late games end after midnight UTC)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except ValueError:
        return str(iso or "")[:10]


# ---------------------------------------------------------
# Recording (idempotent)
# ---------------------------------------------------------

# ---------------------------------------------------------
# Fresh start: only developments from the baseline on are news
# ---------------------------------------------------------

BASELINE_KEY = "detection_baseline"


def _when(value):
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.replace(tzinfo=None) - (d.utcoffset() or timedelta(0)) if d.tzinfo else d


def baseline(db):
    """The moment detection started from a clean slate (None before the first fresh start)."""
    from sportsroom import config
    return _when((config.get_setting(db, BASELINE_KEY) or {}).get("at"))


def fresh_start(db, now=None, by=None):
    """Make *now* the baseline. Anything that happened before it is never drafted or posted: waiting events are
    set aside and the detector's unreviewed drafts are rejected (kept, restorable). Published stories and all
    history are untouched."""
    from sportsroom import config
    now = now or utcnow()
    config.put_setting(db, BASELINE_KEY, {"at": now.isoformat() + "Z", "by": by})
    waiting = db.scalars(select(StoryEvent).where(StoryEvent.status == "new")).all()
    for row in waiting:
        row.status, row.reason = "skipped", "Before the fresh start: not new"
    drafts = db.scalars(select(Story).where(Story.status.in_(("draft", "approved")), Story.created_by.is_(None))).all()
    for story in drafts:
        story.status, story.rejected_at, story.reject_reason = "rejected", now, "Fresh start: detected before the new baseline"
    return {"at": now.isoformat() + "Z", "events": len(waiting), "drafts": len(drafts)}


def ensure_baseline(db):
    """Run once after this system is deployed: the first start gets a fresh slate."""
    if baseline(db) is None:
        return fresh_start(db, by="deploy")
    return None


def occurred_at(event):
    """When the development itself happened: the game for game stories, detection time for state changes."""
    f = event.get("facts") or {}
    return _when(f.get("occurred_at") or f.get("date"))


def too_old(event, cfg, base, now):
    """Why this event isn't news any more (None if it is)."""
    when = occurred_at(event)
    if when is None:
        return None
    if base is not None and when < base:
        return "Before the fresh start: not new"
    if (now - when).total_seconds() > cfg["max_event_age_hours"] * 3600:
        return f"Old news: it happened {int((now - when).total_seconds() // 3600)}h ago"
    until = _when((event.get("facts") or {}).get("valid_until"))
    if until is not None and now >= until:
        return "Too late: no longer timely when it was found"
    return None


FINAL_PERF = ("statline", "duo", "triple_double", "scoring", "breakout", "efficient", "big_double")


def _covers(kind, facts):
    if kind == "duo":
        return {str((x.get("player") or {}).get("id")) for x in facts.get("players") or []}
    return {str((facts.get("player") or {}).get("id"))} if facts.get("player") else set()


def already_covered(db, e):
    """One performance story per player per game. A final story is skipped when that player already has
    one for this game (alone or in a two-player story), or when a live post already covered the night
    and the final line isn't much more notable (8+ more points, or a new milestone)."""
    if e["kind"] not in FINAL_PERF or not e.get("game_id"):
        return None
    mine = _covers(e["kind"], e["facts"])
    if not mine:
        return None
    rows = db.scalars(select(StoryEvent).where(StoryEvent.game_id == str(e["game_id"]),
                                               StoryEvent.kind.in_(FINAL_PERF + ("live_statline",)))).all()
    for row in rows:
        if row.dedupe_key == e["dedupe_key"]:
            continue
        if row.status not in ("new", "drafted"):
            continue                                 # skipped or expired: never posted, covers nobody
        f = json.loads(row.facts_json or "{}")
        theirs = _covers(row.kind, f)
        if not (mine & theirs):
            continue
        if row.kind == "live_statline":
            fin = e["facts"].get("line") or {}
            if e["kind"] != "duo" and ((fin.get("pts") or 0) >= ((f.get("line") or {}).get("pts") or 0) + 8
                                       or (e["kind"] == "triple_double" and f.get("tier") != "triple_double")):
                continue                             # much more notable than the live post: a real follow-up
            return "Covered by the live post during the game"
        return "Already covered for this game"
    return None


# Skips that say nothing about the performance itself: a later look (the final box, a retry) may qualify.
TRANSIENT = ("Below the priority bar", "Draft failed")


def revive(db, e, cfg, base, now):
    """An event seen before and skipped for a passing reason gets a second chance when it now qualifies
    (better final numbers, or a draft that failed for a technical reason). Never for old news, a
    covered performance, a rejected draft or anything already drafted or published."""
    row = db.scalar(select(StoryEvent).where(StoryEvent.dedupe_key == e["dedupe_key"]))
    reason = str((row.reason if row else "") or "")
    # Also: games that tipped before the fresh start but finished after it were wrongly set aside as
    # "Before the fresh start" (the check used tip-off). Re-checked with the game's end time, they're news.
    if row is None or row.status != "skipped" or not (reason.startswith(TRANSIENT) or reason.startswith("Before the fresh start")):
        return None
    if e["score"] < cfg["min_score"] or too_old(e, cfg, base, now) or e.get("covered_by"):
        return None
    row.status, row.reason, row.score, row.facts_json = "new", None, e["score"], json.dumps(e["facts"])
    return row


def record(db, events, cfg, now=None):
    """Store new events at or above the floor. Returns the newly stored rows. Re-running stores nothing twice.
    Old news (before the fresh start, or older than max_event_age_hours) is stored as skipped, so it is
    never drafted and never comes back as "new"."""
    now = now or utcnow()
    base = baseline(db)
    fresh = []
    known = set(db.scalars(select(StoryEvent.dedupe_key).where(StoryEvent.dedupe_key.in_([e["dedupe_key"] for e in events]))).all()) if events else set()
    for e in events:
        if e["dedupe_key"] in known:
            revive(db, e, cfg, base, now)
            continue
        if e["score"] < cfg["record_floor"]:
            continue
        reason = too_old(e, cfg, base, now)
        if reason is None and e["score"] < cfg["min_score"]:
            reason = f"Below the priority bar ({e['score']} < {cfg['min_score']})"
        if reason is None and e.get("covered_by"):
            reason = f"Covered in {e['covered_by']}"
        if reason is None:
            reason = already_covered(db, e)
        if reason is None and e["kind"] == "live_statline":
            from sportsroom.performance import live_covered
            reason = live_covered(db, e)
        row = StoryEvent(dedupe_key=e["dedupe_key"], kind=e["kind"], score=e["score"], game_id=e["game_id"],
                         player_id=e["player_id"], team_abbr=e["team_abbr"], facts_json=json.dumps(e["facts"]),
                         status="new" if reason is None else "skipped", reason=reason)
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            continue
        known.add(e["dedupe_key"])
        fresh.append(row)
    return fresh


def expire_stale(db, cfg, now=None):
    now = now or utcnow()
    cutoff = now - timedelta(hours=cfg["stale_hours"])
    rows = db.scalars(select(StoryEvent).where(StoryEvent.status == "new", StoryEvent.detected_at < cutoff)).all()
    for row in rows:
        row.status = "stale"
        row.reason = "No longer timely"
    return len(rows)


def scan_live(db, cfg):
    """Production entry point: today's finished games from Bluff's caches -> recorded events."""
    import nba_data

    games = nba_data._providers["games"]() or []
    boxes, live, all_final = [], [], {}
    for g in games:
        date = game_date(g.get("scheduled_start"))
        if g.get("status_state") == "in_progress":       # in-game milestones (40 points, a triple-double)
            box = box_from_compact(g["id"], nba_data.game_data_for(g["id"]))
            if box and not box["final"]:
                box["period"] = box.get("period") or g.get("period")
                box["detail"] = box.get("detail") or g.get("time")        # the scoreboard says "Halftime" too
                live.append(box)
        if g.get("status_state") != "final":
            all_final[date] = False
            continue
        all_final.setdefault(date, True)
        compact = nba_data.game_data_for(g["id"])
        box = box_from_compact(g["id"], compact)
        if box and box["final"]:
            boxes.append(box)
        else:
            all_final[date] = False
    mark_final(db, boxes)
    ctx = live_context()
    events = detect(boxes, ctx, cfg, all_final)
    from sportsroom import voice
    voice.annotate_returns(db, events, ctx, cfg)           # "back from injury" only when verified
    from sportsroom import performance
    for box in live:
        events += performance.live_events(box, ctx, cfg, _base_facts)
    from sportsroom import detect_more
    events += detect_more.extra_events(db, boxes, ctx, cfg, games=games)
    from sportsroom import detect_live
    events += detect_live.scan(db, games, boxes, ctx, cfg)
    events.sort(key=lambda e: -e["score"])
    return record(db, events, cfg)
