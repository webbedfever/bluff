"""Bluff's voice for editorial posts: a short human reaction at the end, picked from the numbers.

Applies to performances (single-game, two-player, live), multi-game stretches, team trends and team
results. NOT to injury reports, status updates, availability, lineups or reporter news: those stay
strictly informational, exactly as before.

Rules:
  * A closer never adds a fact. No numbers, names or claims that aren't already in the post's facts,
    so writer.check() still verifies every number and name.
  * It's earned by the stats: the bigger the night, the bigger the reaction. Ordinary qualifying
    nights often get none at all; not every post needs one.
  * Emoji only where they fit (🔥 a big night or a hot run, 👀 something to watch, 🤯 an extraordinary
    line), never more than one.
  * "Back like he never left" and other comeback lines only when facts["return_from_absence"] is set,
    and that is only set after checking the player's absence against his team's schedule, his game
    log AND Bluff's own injury reports (see verify_return). Otherwise a different line is used.
  * The choice is deterministic per story (hash of the story key), so a re-draft gives the same text,
    and it rotates across stories, so the feed doesn't repeat itself.
"""

import hashlib
import json


def pick(options, key, salt=""):
    options = [o for o in options if o is not None]
    if not options:
        return ""
    h = int(hashlib.sha256(f"{key}|{salt}".encode()).hexdigest(), 16)
    return options[h % len(options)]


def _n(v):
    return v if isinstance(v, (int, float)) else 0


def _tens(ln):
    return sum(1 for k in ("pts", "reb", "ast", "stl", "blk") if _n(ln.get(k)) >= 10)


# ---------------------------------------------------------
# Single-game performances
# ---------------------------------------------------------

def performance_closer(facts, key):
    """The last line of a final-game performance post, or "" for none."""
    ln = facts.get("line") or {}
    pts, fgm, fga = _n(ln.get("pts")), _n(ln.get("fgm")), _n(ln.get("fga"))
    rating = _n(facts.get("rating"))
    back = facts.get("return_from_absence") or {}
    if back.get("verified"):
        return pick(["Back like he never left 👀", "Welcome back 👀", "Picked up right where he left off 🔥"], key, "back")
    if pts >= 50:
        return pick(["Absolutely ridiculous 🤯", "Unreal.", "Wow."], key, "50")
    if _tens(ln) >= 3:
        return pick(["Did a little bit of everything 🔥", "Filled up the stat sheet.", "Wow."], key, "td")
    if pts >= 40:
        return pick(["What a night 🔥", "He was on another level tonight.", "Wow."], key, "40")
    if fga >= 12 and fgm / fga >= 0.7:
        return pick(["Couldn't miss 🔥", "Automatic.", "Hard to be more efficient than that."], key, "eff")
    if facts.get("season_high"):
        return pick(["A season-best night 👀", "Best scoring night of his season 🔥"], key, "high")
    if rating >= 60:
        return pick(["Big night 🔥", "He was cooking 🔥", "Took over 👀", ""], key, "big")
    return pick(["", "", "Big night.", "Solid all around."], key, "ok")


def duo_closer(facts, key):
    combined = _n(facts.get("combined_pts"))
    if combined >= 70:
        return pick(["Too much to handle 🔥", "Two-man show 🤯", "Wow."], key, "duo-big")
    return pick(["Quite the duo 🔥", "Dynamic duo 👀", "", "Two-man show."], key, "duo")


def live_closer(facts, key):
    """Live posts always say when: in the first quarter, or at the half."""
    ln = facts.get("line") or {}
    big = _n(ln.get("pts")) >= 50 or facts.get("tier") == "50pt"
    if facts.get("phase") == "q1":
        return pick(["In the first quarter 🔥", "And that's just the first quarter 👀", "All in the first quarter."], key, "q1")
    if facts.get("phase") == "half":
        if big:
            return pick(["At the half 🤯", "At halftime. Unreal 🤯", "At the half. He's just getting started 👀"], key, "half-big")
        return pick(["At the half 🔥", "At halftime 👀", "At the half. He's just getting started 👀"], key, "half")
    return ""


# ---------------------------------------------------------
# Multi-game stretches and team stories
# ---------------------------------------------------------

def stretch_options(facts):
    av = facts.get("averages") or {}
    pts = _n(av.get("pts"))
    if facts.get("thirty_run"):
        return "run", ["Can't be stopped 🔥", "Wow.", "What a run 🔥"]
    if pts >= 32:
        return "32", ["Absolutely ridiculous 🤯", "Unreal.", "He's been on another level."]
    if pts >= 27:
        return "27", ["Wow.", "What a run 🔥", "The numbers speak for themselves.", "He's been on another level."]
    return "steady", ["The numbers speak for themselves.", "Steady as it gets.", "Doing it all 👀"]


def stretch_closer(facts, key, shortest=False):
    """The reaction under a multi-game post. shortest=True: the shortest one that fits the same mood
    (a long stretch post may only have room for "Wow.")."""
    salt, options = stretch_options(facts)
    if shortest:
        return min(options, key=len)
    return pick(options, key, salt)


def records_closer(facts, key):
    if facts.get("sub") == "cold":
        return pick(["Rough stretch.", "Searching for answers 👀", "Not the stretch they wanted."], key, "cold")
    return pick(["They're rolling 🔥", "Hard to stop right now 🔥", "Don't look now 👀", "Playing their best ball 🔥"], key, "hot")


def team_closer(kind, facts, key):
    if kind == "streak":
        n = _n(facts.get("streak"))
        return pick(["They're rolling 🔥", "Can't stop winning 🔥", "Don't look now 👀"] if n >= 7 else ["Rolling 🔥", "", "Keep it going 👀"], key, "streak")
    if kind == "comeback":
        return pick(["What a comeback 🤯", "Never out of it 👀", "Wow."], key, "comeback")
    if kind == "blowout":
        return pick(["Never close 🔥", "Statement win 👀", ""], key, "blowout")
    if kind == "offense":
        return pick(["Couldn't miss 🔥", "Buckets all night 🔥", ""], key, "offense")
    if kind == "defense":
        return pick(["Lockdown 🔒", "Nothing easy tonight.", ""], key, "defense")
    return ""


# ---------------------------------------------------------
# Comeback lines: only for a verified return from a real absence
# ---------------------------------------------------------

def verify_return(db, ctx, facts, cfg=None):
    """facts["return_from_absence"] for a player back from a real injury absence, or None.

    All of these must hold, or no comeback language is used:
      1. His game log is complete (it has tonight and every game he played this season).
      2. Right before tonight, his team played at least min_missed games (default 5) he didn't play in.
      3. During that stretch, Bluff's own injury reports (the game reports and status updates Bluff
         recorded from ESPN's injury feed) list him as out for at least two of those games, so the
         absence was an injury or illness, not a trade, a signing or a coach's decision.
      4. Tonight is his first, second or third game back.
    """
    from sqlalchemy import select
    from models import StoryEvent
    min_missed = int(((cfg or {}).get("availability") or {}).get("comeback_min_missed", 5))
    p = facts.get("player") or {}
    pid, team, game_id = str(p.get("id") or ""), (p.get("team") or (facts.get("team") or {}).get("abbr")), str(facts.get("game_id") or "")
    if not pid or not team or not game_id or ctx is None:
        return None
    log = ctx.game_log(pid)
    sched = ctx.schedule(team) or []
    if not log or not sched:
        return None
    games, gp = log
    played = {str(g.get("event_id")) for g in games or []}
    if game_id not in played or not gp or len(games) < int(gp):
        return None                                           # the log doesn't cover the season: can't tell
    ids = [str(g.get("id")) for g in sched if g.get("result") in ("W", "L") or str(g.get("id")) == game_id]
    if game_id not in ids:
        return None
    before = ids[:ids.index(game_id)]
    back_games, missed = 0, []
    i = len(before) - 1
    while i >= 0 and before[i] in played and back_games < 3:   # games already played since coming back
        back_games += 1
        i -= 1
    while i >= 0 and before[i] not in played:
        missed.append(before[i])
        i -= 1
    if back_games >= 3 or len(missed) < min_missed:
        return None
    listed_out = set()
    rows = db.scalars(select(StoryEvent).where(StoryEvent.game_id.in_(missed),
                                               StoryEvent.kind.in_(("matchup_injury_report", "player_status")))).all()
    for row in rows:
        f = json.loads(row.facts_json or "{}")
        if row.kind == "player_status":
            if str((f.get("player") or {}).get("id")) == pid and f.get("status") in ("out", "doubtful"):
                listed_out.add(row.game_id)
        else:
            for side in (f.get("away") or {}, f.get("home") or {}):
                for x in side.get("players") or []:
                    if str(x.get("id")) == pid and x.get("status") == "out":
                        listed_out.add(row.game_id)
    if len(listed_out) < 2:
        return None
    return {"verified": True, "games_missed": len(missed), "game_back": back_games + 1,
            "checked": "team schedule, game log and Bluff's injury reports"}


def annotate_returns(db, events, ctx, cfg=None):
    """Mark verified returns on final performance events (in place). Errors never block detection."""
    for e in events:
        f = e.get("facts") or {}
        if e.get("kind") in ("statline", "triple_double", "scoring", "breakout", "efficient", "big_double") and f.get("player"):
            try:
                back = verify_return(db, ctx, f, cfg)
            except Exception:   # noqa: BLE001
                back = None
            if back:
                f["return_from_absence"] = back
    return events
