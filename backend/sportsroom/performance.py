"""Player performances: one explainable rating, the stats worth posting, and the post itself.

RATING (higher = more notable). Counting stats are weighted by how hard they are to pile up:

    base = PTS + 1.2 x REB + 1.5 x AST + 3 x STL + 3 x BLK - 0.5 x (turnovers above 3)

then adjusted for how the points were scored (only with enough shots to mean something):

    shooting   true shooting % vs. 57% (league-average-ish), x40, capped at -10 / +8 (FGA >= 8).
               TS% = PTS / (2 x (FGA + 0.44 x FTA)); inefficient volume loses points here.
    threes     39%+ from three on 4+ attempts: +2, plus +1 per three made (max +8)
    free throws 85%+ on 6+ attempts: +2
    field goals 55%+ on 12+ attempts: +2
    result     a win: +2

A performance is notable at rating >= performance.min_rating (48 by default: roughly 28-8-8, or 32
efficient points). 30+ points is always flagged for review, whatever the rating. The rating decides what
gets REVIEWED (and its order), never what gets published: categories and the Kill Switch decide that.

Examples (Dec 6, Rockets at Suns): Sengun 35-13-8 ~ 71, Brooks 32 on 14/24 with 3/6 threes ~ 53,
Booker 31 with 14/15 FT ~ 53. All notable.
"""

from datetime import timedelta

from models import utcnow

PERF_KINDS = ("statline", "duo", "live_statline", "triple_double", "scoring", "breakout", "efficient", "big_double")


def fresh_until(facts, cfg):
    """A final-game performance post is news for performance.fresh_hours after the game ended ("tonight").
    After that it's stale: never auto-published, flagged in the Studio."""
    from datetime import datetime
    end = facts.get("occurred_at")
    if not end:
        return None
    t = datetime.fromisoformat(str(end).replace("Z", ""))
    return (t + timedelta(hours=cfg["performance"]["fresh_hours"])).isoformat() + "Z"


def _n(v):
    return v if isinstance(v, (int, float)) else 0


def _pct(m, a):
    return (m / a) if a else None


def rating(line, won=None):
    """(rating, parts): parts explains every term, for the Studio and for tests."""
    pts, reb, ast, stl, blk, to = (_n(line.get(k)) for k in ("pts", "reb", "ast", "stl", "blk", "to"))
    fgm, fga, fg3m, fg3a, ftm, fta = (_n(line.get(k)) for k in ("fgm", "fga", "fg3m", "fg3a", "ftm", "fta"))
    parts = {"base": round(pts + 1.2 * reb + 1.5 * ast + 3 * stl + 3 * blk - 0.5 * max(0, to - 3), 1)}
    if fga >= 8:
        ts = pts / (2 * (fga + 0.44 * fta)) if (fga + fta) else 0
        parts["shooting"] = round(max(-10.0, min(8.0, 40 * (ts - 0.57))), 1)
    if fg3a >= 4 and fg3m / fg3a >= 0.39:
        parts["threes"] = min(8, 2 + fg3m)
    if fta >= 6 and ftm / fta >= 0.85:
        parts["free_throws"] = 2
    if fga >= 12 and fgm / fga >= 0.55:
        parts["field_goals"] = 2
    if won:
        parts["win"] = 2
    return round(sum(parts.values()), 1), parts


def notable(line, cfg, won=None):
    """(is_notable, rating, parts, flags)."""
    P = cfg["performance"]
    r, parts = rating(line, won)
    flags = []
    if _n(line.get("pts")) >= P["review_points"]:
        flags.append(f"{P['review_points']}+ points")
    return (r >= P["min_rating"] or bool(flags)), r, parts, flags


def priority(r, cfg, flagged=False):
    """Event score: the rating moved onto the 0-99 priority scale; a notable performance always clears min_score."""
    return int(max(cfg["min_score"], min(99, round(r) + 10))) if (r >= cfg["performance"]["min_rating"] or flagged) else int(min(99, round(r)))


# ---------------------------------------------------------
# The stats worth posting (not the whole line)
# ---------------------------------------------------------

ORDER = ("PTS", "REB", "AST", "STL", "BLK", "FG", "3P", "FT")
MIN_STATS = 2          # a performance post never shows a single stat


def highlights(line, limit=3):
    """The stats that make the night: points, then standout numbers (10+ REB, 7+ AST, 3+ STL/BLK,
    efficient shooting). When those leave the line thin, supporting stats fill it (5+ REB, 4+ AST,
    2+ STL/BLK, 50%+ FG on 5+ shots, 2+ threes at 40%, 4+ FT at 80%), so '18 PTS' alone becomes
    '18 PTS | 9 REB | 2 BLK | 7/9 FG'. Every stat in the line is considered; the result is shown in
    box-score order. Fewer than two stats means there's no post (see MIN_STATS)."""
    ln = {k: line.get(k) for k in line}
    out = []
    if _n(ln.get("pts")):
        out.append(f"{int(ln['pts'])} PTS")
    fgm, fga, fg3m, fg3a, ftm, fta = (_n(ln.get(k)) for k in ("fgm", "fga", "fg3m", "fg3a", "ftm", "fta"))
    counting = []
    for key, lab, bar in (("reb", "REB", 10), ("ast", "AST", 7), ("stl", "STL", 3), ("blk", "BLK", 3)):
        if _n(ln.get(key)) >= bar:
            counting.append((ln[key] / bar, f"{int(ln[key])} {lab}"))
    counting.sort(key=lambda x: (-(1 if float(x[1].split()[0]) >= 10 else 0), -x[0]))   # 10+ first (triple-doubles)
    out += [t for _, t in counting]
    eff = []
    if fga >= 10 and fgm / fga >= 0.55:
        eff.append((fgm / fga, f"{int(fgm)}/{int(fga)} FG"))
    if fg3m >= 5 or (fg3m >= 3 and fg3a and fg3m / fg3a >= 0.39):
        eff.append((fg3m / max(fg3a, 1) + fg3m / 10, f"{int(fg3m)}/{int(fg3a)} 3P"))
    if ftm >= 10 and fta and ftm / fta >= 0.85:
        eff.append((ftm / fta, f"{int(ftm)}/{int(fta)} FT"))
    eff.sort(key=lambda x: -x[0])
    out += [t for _, t in eff]
    chosen = out[:limit]
    extra = [t for t in out[limit:] if t.split()[-1] in ("STL", "BLK") and float(t.split()[0]) >= 5]
    chosen += extra[:1]                                       # a 5-steal or 5-block night always makes it
    if len(chosen) - (1 if chosen and chosen[0].endswith(" PTS") else 0) < 2:
        # Thin line: add the supporting numbers that explain the night, strongest first.
        have = {t.split()[-1] for t in chosen}
        support = []
        for key, lab, bar, scale in (("reb", "REB", 5, 10), ("ast", "AST", 4, 7), ("stl", "STL", 2, 3), ("blk", "BLK", 2, 3)):
            v = _n(ln.get(key))
            if lab not in have and v >= bar:
                support.append((v / scale, f"{int(v)} {lab}"))
        if "FG" not in have and fga >= 5 and fgm / fga >= 0.5:
            support.append((fgm / fga, f"{int(fgm)}/{int(fga)} FG"))
        if "3P" not in have and fg3m >= 2 and fg3a and fg3m / fg3a >= 0.4:
            support.append((fg3m / fg3a, f"{int(fg3m)}/{int(fg3a)} 3P"))
        if "FT" not in have and ftm >= 4 and fta and ftm / fta >= 0.8:
            support.append((ftm / fta * 0.8, f"{int(ftm)}/{int(fta)} FT"))
        support.sort(key=lambda x: -x[0])
        chosen += [t for _, t in support][: max(0, 4 - len(chosen))]
    return sorted(chosen, key=lambda t: ORDER.index(t.split()[-1]))


def complete(hl):
    return len(hl or []) >= MIN_STATS


# ---------------------------------------------------------
# Events
# ---------------------------------------------------------

LINE_KEYS = ("pts", "reb", "ast", "stl", "blk", "to", "min", "fgm", "fga", "fg3m", "fg3a", "ftm", "fta")


def _angle(line, avg, P):
    """The older story angles, kept as the story kind when one applies (triple-double, 40-point night...)."""
    pts, reb, ast, stl, blk = (_n(line.get(k)) for k in ("pts", "reb", "ast", "stl", "blk"))
    if sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10) >= 3:
        return "triple_double"
    if pts >= P["scoring_abs"]:
        return "scoring"
    if pts >= P["big_double_pts"] and reb >= P["big_double_reb"]:
        return "big_double"
    if avg and avg.get("pts") is not None and (avg.get("gp") or 0) >= P["breakout_min_gp"] and pts >= P["breakout_min"] \
            and pts >= avg["pts"] + P["breakout_over_avg"]:
        return "breakout"
    fga = _n(line.get("fga"))
    if fga >= P["efficient_fga"] and _n(line.get("fgm")) * 100 / fga >= P["efficient_fg_pct"] and pts >= P["efficient_pts"]:
        return "efficient"
    return "statline"


def _player_facts(box, team_abbr, p, ctx, cfg, base_facts, extras):
    ln = {k: p["line"].get(k) for k in LINE_KEYS}
    won = base_facts["result"] == "W"
    ok, r, parts, flags = notable(ln, cfg, won)
    return ok, r, parts, flags, ln


def final_events(box, ctx, cfg, base_facts, extras):
    """Every notable player in a final box. Two teammates who both qualify on their own share one story
    (the stronger pair); each still has its own event, recorded as covered so it never posts twice."""
    from sportsroom.detect import _season_high, _team_highs, _season_counts
    P = cfg["player"]
    out = []
    for team_abbr, players in box["teams"].items():
        notables = []
        for p in players:
            if p["line"].get("pts") is None:
                continue
            facts = base_facts(box, team_abbr, ctx)
            ok, r, parts, flags, ln = _player_facts(box, team_abbr, p, ctx, cfg, facts, extras)
            if not ok or not complete(highlights(ln)):
                continue                                     # never a one-stat post
            avg = ctx.season_avg(p["id"]) or {}
            high = _season_high(ctx, p["id"], box["game_id"], ln.get("pts") or 0)
            kind = _angle(ln, avg, P)
            facts.update({
                "kind": kind, "player": {"id": p["id"], "name": p["name"], "jersey": p.get("jersey"), "position": p.get("position"),
                                         "team": team_abbr},
                "line": ln, "rating": r, "rating_parts": parts, "review_flags": flags, "highlights": highlights(ln),
                "fg_pct": round(_n(ln.get("fgm")) * 100 / ln["fga"]) if _n(ln.get("fga")) else None,
                "season_avg": {"pts": round(avg["pts"], 1) if avg.get("pts") is not None else None,
                               "gp": int(avg["gp"]) if avg.get("gp") else None} if avg else None,
                "season_high": high if high and high["is_high"] else None,
                "team_highs": _team_highs(box, team_abbr, p["id"]),
                "season_counts": None if box["postseason"] else _season_counts(ctx, p["id"], box["game_id"], kind == "triple_double", ln.get("pts")),
                "verified": True,
                "valid_until": fresh_until(facts, cfg),
            })
            score = priority(r, cfg, bool(flags)) + (10 if facts["season_high"] and (ln.get("pts") or 0) >= 25 else 0)
            notables.append({"dedupe_key": f"perf:{box['game_id']}:{p['id']}", "kind": kind, "score": min(99, score),
                             "game_id": box["game_id"], "player_id": p["id"], "team_abbr": team_abbr, "facts": facts})
        notables.sort(key=lambda e: -e["facts"]["rating"])
        if len(notables) >= 2 and cfg["performance"].get("duos", True):
            a, b = notables[0], notables[1]
            fa, fb = a["facts"], b["facts"]
            duo = {k: fa.get(k) for k in ("game_id", "date", "occurred_at", "valid_until", "final", "postseason", "team", "opponent", "home", "result", "score")}
            duo.update({"kind": "duo", "players": [{"player": f["player"], "line": f["line"], "rating": f["rating"],
                                                    "highlights": f["highlights"]} for f in (fa, fb)],
                        "combined_pts": _n(fa["line"].get("pts")) + _n(fb["line"].get("pts")), "verified": True})
            pair = ":".join(sorted((str(a["player_id"]), str(b["player_id"]))))       # same pair = same story, whoever rated higher
            out.append({"dedupe_key": f"perf_duo:{box['game_id']}:{pair}", "kind": "duo",
                        "score": min(99, max(a["score"], b["score"]) + 3), "game_id": box["game_id"], "player_id": a["player_id"],
                        "team_abbr": team_abbr, "facts": duo})
            for e in (a, b):
                e["covered_by"] = "the two-player story"
        out += notables
    return out


LIVE_TIERS = (("50pt", lambda ln: _n(ln.get("pts")) >= 50), ("40pt", lambda ln: _n(ln.get("pts")) >= 40),
              ("triple_double", lambda ln: sum(1 for k in ("pts", "reb", "ast", "stl", "blk") if _n(ln.get(k)) >= 10) >= 3))
TIER_RANK = {"triple_double": 1, "40pt": 2, "50pt": 3}
PHASE_TEXT = {"q1": "in the first quarter", "half": "at the half"}
SECOND_POST_GAIN = 15          # a halftime follow-up to a first-quarter post: a higher milestone, or 15+ more points


def live_phase(box):
    """When a live post may go out: "q1" during the first quarter (and at the end of it), "half" at halftime.
    Nothing during the second quarter (halftime comes first) and nothing from the third quarter on:
    after that, only the final post once the game ends."""
    period = int(_n(box.get("period")))
    detail = str(box.get("detail") or "").lower()
    if period == 2 and ("half" in detail or "end of 2" in detail):
        return "half"
    if period == 1:
        return "q1"
    return None


def live_events(box, ctx, cfg, base_facts, now=None):
    """In-game milestones only (40 points, 50 points, a triple-double: the same bar as before), and only in
    the first quarter or at halftime. One live post per player per game; a second only when a first-quarter
    post is followed by a much bigger half (see live_covered). From the third quarter on: no live posts."""
    if not cfg["performance"].get("live", True) or box.get("final"):
        return []
    phase = live_phase(box)
    if not phase:
        return []
    now = now or utcnow()
    out = []
    for team_abbr, players in box["teams"].items():
        for p in players:
            ln = {k: p["line"].get(k) for k in LINE_KEYS}
            for tier, hit in LIVE_TIERS:
                if not hit(ln) or not complete(highlights(ln)):
                    continue
                facts = base_facts(box, team_abbr, ctx)
                facts.update({"kind": "live_statline", "final": False, "tier": tier, "phase": phase, "period": box.get("period"),
                              "player": {"id": p["id"], "name": p["name"], "team": team_abbr}, "line": ln,
                              "highlights": highlights(ln), "date": now.isoformat() + "Z", "occurred_at": now.isoformat() + "Z",
                              "valid_until": (now + timedelta(minutes=cfg["performance"]["live_valid_minutes"])).isoformat() + "Z",
                              "verified": True})
                out.append({"dedupe_key": f"perf_live:{box['game_id']}:{p['id']}:{phase}", "kind": "live_statline",
                            "score": 90 if tier != "triple_double" else 85, "game_id": box["game_id"], "player_id": p["id"],
                            "team_abbr": team_abbr, "facts": facts})
                break                                        # the highest milestone reached
    return out


def live_covered(db, e):
    """Why this live post must not go out (None = it may). Kept in the database, so restarts and repeated
    scans can't post again: at most one live post per player per game, and a second only when the first came
    in the first quarter and halftime brings a higher milestone or SECOND_POST_GAIN more points. Never three."""
    import json
    from sqlalchemy import select
    from models import StoryEvent
    pid = str(e.get("player_id"))
    rows = [r for r in db.scalars(select(StoryEvent).where(StoryEvent.game_id == str(e["game_id"]),
                                                           StoryEvent.kind == "live_statline")).all()
            if str(r.player_id) == pid and r.dedupe_key != e["dedupe_key"] and r.status in ("new", "drafted")]
    if not rows:
        return None
    if len(rows) >= 2:
        return "Already two live posts for him in this game"
    first = json.loads(rows[0].facts_json or "{}")
    mine = e["facts"]
    if first.get("phase") == "q1" and mine.get("phase") == "half":
        bigger = TIER_RANK.get(mine.get("tier"), 0) > TIER_RANK.get(first.get("tier"), 0)
        more = _n((mine.get("line") or {}).get("pts")) >= _n((first.get("line") or {}).get("pts")) + SECOND_POST_GAIN
        if bigger or more:
            return None
        return "Already a live post for him in this game (the half didn't add enough)"
    return "Already a live post for him in this game"


# ---------------------------------------------------------
# Writing
# ---------------------------------------------------------

def _ordinal(n):
    n = int(n)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _nick(t):
    return (t or {}).get("short") or (t or {}).get("name") or ""


def _last(name):
    parts = str(name).split()
    return parts[-1] if parts and parts[-1].rstrip(".").lower() not in ("jr", "sr", "ii", "iii", "iv") else " ".join(parts[-2:])


def _headline(f, key):
    """A headline built from what stands out, not the same line every time."""
    p, ln, opp = f["player"], f["line"], _nick(f.get("opponent"))
    name, pts = p["name"], int(_n(ln.get("pts")))
    hl = f.get("highlights") or []
    if f.get("kind") == "triple_double":
        tri = [str(int(ln[k])) for k in ("pts", "reb", "ast", "stl", "blk") if _n(ln.get(k)) >= 10]
        return f"Triple-double for {name}: {'-'.join(tri)} vs. the {opp}"
    if f.get("season_high"):
        return f"Season-high {pts} for {name} vs. the {opp}"
    if any(h.endswith(" REB") for h in hl) and any(h.endswith(" AST") for h in hl):
        return f"{_last(name)}'s {pts}-{int(ln['reb'])}-{int(ln['ast'])} night vs. the {opp}"
    if any(h.endswith(" FG") for h in hl):
        return f"{name} scores {pts} on {int(ln['fgm'])}-of-{int(ln['fga'])} shooting"
    if any(h.endswith(" FT") for h in hl):
        return f"{name} scores {pts}, goes {int(ln['ftm'])}-for-{int(ln['fta'])} at the line"
    if any(h.endswith(" 3P") for h in hl):
        return f"{name} drops {pts} with {int(ln['fg3m'])} threes vs. the {opp}"
    if any(h.endswith(" REB") for h in hl):
        return f"{pts} and {int(ln['reb'])} for {name} vs. the {opp}"
    return f"{pts} points for {name} vs. the {opp}"


def write(facts, key=""):
    """'Alperen Sengun tonight vs. the Suns:\\n\\n35 PTS | 13 REB | 8 AST' (and the two-player and live forms)."""
    opp = _nick(facts.get("opponent"))
    if facts["kind"] == "duo":
        a, b = facts["players"]
        names = f"{a['player']['name']} and {b['player']['name']}"
        caption = (f"{names} tonight against the {opp}:\n\n"
                   + "\n\n".join(f"{x['player']['name']}: {' | '.join(x['highlights'])}" for x in (a, b)))
        from sportsroom import voice
        tail = voice.duo_closer(facts, key)
        if tail:
            caption += f"\n\n{tail}"
        head = f"{_last(a['player']['name'])} and {_last(b['player']['name'])} combine for {int(facts['combined_pts'])} vs. the {opp}"
        desc = f"{names} led the {_nick(facts.get('team'))} against the {opp}: " + "; ".join(
            f"{x['player']['name']} {', '.join(x['highlights'])}" for x in (a, b)) + "."
        return {"headline": head, "description": desc, "caption": caption, "hashtags": []}
    p = facts["player"]
    stats = " | ".join(facts.get("highlights") or [])
    if facts["kind"] == "live_statline":
        from sportsroom import voice
        when = PHASE_TEXT.get(facts.get("phase"), "")
        caption = f"Live: {p['name']} vs. the {opp}:\n\n{stats}"
        tail = voice.live_closer(facts, key)
        if tail:
            caption += f"\n\n{tail}"
        return {"headline": f"Live: {p['name']} has {int(_n(facts['line'].get('pts')))} {when} vs. the {opp}".replace("  ", " "),
                "description": f"Live, in progress: {p['name']} has {', '.join(facts.get('highlights') or [])} against the {opp} {when}.".replace("  ", " ").replace(" .", "."),
                "caption": caption, "hashtags": []}
    caption = f"{p['name']} tonight vs. the {opp}:\n\n{stats}"
    sc = facts.get("season_counts") or {}
    if facts["kind"] == "triple_double" and sc.get("triple_doubles"):
        caption += f"\n\n{_ordinal(sc['triple_doubles'])} triple-double this season."
    elif sc.get("forty") and _n(facts["line"].get("pts")) >= 40:
        caption += f"\n\n{_ordinal(sc['forty'])} 40-point game this season."
    from sportsroom import voice
    tail = voice.performance_closer(facts, key)
    if tail:
        caption += f"\n\n{tail}"
    return {"headline": _headline(facts, key), "description": f"{p['name']} finished with {', '.join(facts.get('highlights') or [])} against the {opp}.",
            "caption": caption, "hashtags": []}
