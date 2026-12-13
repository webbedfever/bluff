"""Bluff — advanced stats computed from ESPN play-by-play (on/off, clutch, shot distances).

Everything here is counted from one game's real play-by-play: who was on the floor (starters plus
every "X enters the game for Y" substitution), each scoring play, and each possession-ending event.
Nothing is estimated from season averages. Where the play-by-play can't say something for sure,
the result says so (`complete: False`, `problems: [...]`) instead of guessing.

Input: an archived game as nba_data keeps it: {"header", "box", "plays"} (see nba_data.compact_game).

ESPN conventions this relies on (checked against a live ESPN summary, Dec 2026):
  * plays are in game order; clock "m:ss" above a minute, "26.0" (seconds) under one
  * substitution text "A enters the game for B", participants [A (in), B (out)]
  * shots: participants [shooter, assister] or, for a block, [shooter, blocker]
    ("Jayson Tatum blocks Ausar Thompson 's 7-foot driving floating jump shot")
  * turnovers: participants [player, stealer] ("… lost ball turnover (Derrick White steals)")
  * free throws: "makes free throw 2 of 2"; threes: "three point" in the text
  * team rebounds: "Celtics defensive team rebound" (no participants)
  * ESPN does NOT log substitutions made between quarters. Each period's five are worked out from
    who acts in the period before being subbed in (see _period_starters); a period where that leaves
    a team short is marked incomplete and left out of on/off.

Limits (also listed in the result's `notes`):
  * Possessions are counted from events (made shot, last free throw of a trip, defensive rebound,
    turnover). A possession still running when a period ends isn't counted, so ratings can sit a
    little above box-score estimates.
  * Free throws count for the five on the floor when they are shot (ESPN doesn't link them to the foul).
  * Lineups can't see a player who plays a whole period without any logged action after a quarter
    break; when that leaves a team with fewer than 5, the period is marked incomplete.
"""

import re


# =========================================================
# Reading plays
# =========================================================

def clock_seconds(clock):
    """Seconds left in the period: "10:51" -> 651, "26.0" -> 26.0. None if unreadable."""
    text = str(clock or "").strip()
    try:
        if ":" in text:
            minutes, seconds = text.split(":", 1)
            return int(minutes) * 60 + float(seconds or 0)
        return float(text) if text else None
    except ValueError:
        return None


def period_length(period):
    return 720 if period <= 4 else 300


def elapsed(period, clock):
    """Game seconds played when this play happened (OT periods are 5 minutes)."""
    left = clock_seconds(clock)
    if left is None:
        return None
    before = sum(period_length(p) for p in range(1, period))
    return before + period_length(period) - min(period_length(period), max(0.0, left))


_DISTANCE = re.compile(r"(\d+)-foot")
_FT_OF = re.compile(r"free throw (\d) of (\d)", re.I)


def is_three(low, made, points, distance, xy=None):
    """ESPN doesn't always write "three point": a made three can read "makes 25-foot running jump shot"
    (its score value is 3), a missed one "misses 26-foot running jump shot", a corner one "misses 23-foot
    jump shot". Checked against ESPN's own box scores (Dec 2026)."""
    if "three point" in low:
        return True
    if made and points is not None:
        return int(points) == 3
    if distance is None:
        return False
    if distance >= 24:                     # beyond the arc everywhere (23'9" at the top)
        return True
    if distance >= 22 and xy and xy[0] is not None and xy[1] is not None:
        x, y = float(xy[0]), float(xy[1])
        return (x <= 3 or x >= 47) and y <= 14         # the corners, where the line is 22 feet
    return False


def classify(play):
    """What happened, by ESPN's text and participants. Returns a dict with `kind` and the people in it."""
    text = " ".join(str(play.get("text") or "").split())
    low = text.lower()
    who = [str(a) for a in play.get("athletes") or []]
    first = who[0] if who else None
    second = who[1] if len(who) > 1 else None
    out = {"kind": "other", "text": text}
    if " enters the game for " in low:
        return {**out, "kind": "sub", "in": first, "out": second}
    if low.startswith("end of"):
        return {**out, "kind": "end"}
    if "free throw" in low:
        m = _FT_OF.search(low)
        technical = "technical" in low
        flagrant = "flagrant" in low
        n, of = (int(m.group(1)), int(m.group(2))) if m else (1, 1)
        return {**out, "kind": "ft", "player": first, "made": " makes " in f" {low} ",
                "last": (n == of) and not technical and not flagrant, "technical": technical, "flagrant": flagrant}
    if (" makes " in f" {low} " or " misses " in f" {low} ") and re.search(r"\bheave\b", low):
        # End-of-quarter heaves: ESPN's box score leaves them out of FGA and 3PA (checked on real games).
        return {**out, "kind": "heave", "player": first}
    if " blocks " in low or " makes " in f" {low} " or " misses " in f" {low} ":
        dist = _DISTANCE.search(low)
        d = int(dist.group(1)) if dist else None
        blocked = " blocks " in low
        made = not blocked and " makes " in f" {low} "
        return {**out, "kind": "fga", "player": first, "blocker": second if blocked else None, "made": made,
                "three": is_three(low, made, play.get("points"), d, play.get("xy")),
                "assister": second if made and "assists" in low else None, "distance": d}
    if "rebound" in low:
        return {**out, "kind": "reb", "player": None if "team rebound" in low else first,
                "offensive": "offensive" in low}
    if "turnover" in low:
        return {**out, "kind": "tov", "player": first, "stealer": second if "steals" in low else None}
    if "foul" in low:
        return {**out, "kind": "foul", "player": first, "technical": "technical" in low}
    return out


# =========================================================
# Rosters and the order of play
# =========================================================

def rosters(game):
    """{"home": {...}, "away": {...}}: abbr, player ids, starters, names."""
    header = game.get("header") or {}
    out = {}
    for side in ("home", "away"):
        abbr = (header.get(side) or {}).get("abbr")
        team = next((t for t in game.get("box") or [] if t.get("abbr") == abbr), None) or {}
        players = [p for p in team.get("players") or [] if not p.get("dnp")]
        out[side] = {"abbr": abbr, "ids": {p["id"] for p in players},
                     "starters": [p["id"] for p in players if p.get("starter")],
                     "names": {p["id"]: p.get("name") or p.get("short") or p["id"] for p in players}}
    return out


def _side_of(player, teams):
    for side in ("home", "away"):
        if player in teams[side]["ids"]:
            return side
    return None


def _team_side(abbr, teams):
    for side in ("home", "away"):
        if abbr and abbr == teams[side]["abbr"]:
            return side
    return None


def events(game):
    """Plays in order with their reading, period, elapsed time, offense side and the score before them."""
    teams = rosters(game)
    home, away = 0, 0
    out = []
    for seq, play in enumerate(game.get("plays") or []):
        period = int(play.get("period") or 0)
        if period < 1:
            continue
        ev = classify(play)
        ev.update({"seq": seq, "period": period, "clock": play.get("clock"),
                   "left": clock_seconds(play.get("clock")), "t": elapsed(period, play.get("clock")),
                   "before": (home, away)})
        actor = ev.get("player") or ev.get("in") or ev.get("out")
        ev["side"] = _side_of(actor, teams) if actor else _team_side(play.get("team"), teams)
        if ev["side"] is None:
            ev["side"] = _team_side(play.get("team"), teams)
        if play.get("home_score") is not None and play.get("away_score") is not None:
            home, away = int(play["home_score"]), int(play["away_score"])
        ev["after"] = (home, away)
        ev["scored"] = (home - ev["before"][0], away - ev["before"][1])
        out.append(ev)
    return out, teams


# =========================================================
# Who was on the floor
# =========================================================

_PRESENCE = {"fga", "ft", "reb", "tov", "foul"}


def _period_starters(period_events, side, teams, previous_end):
    """The five who began a period for one team, and whether that is certain.

    A player who acts (shot, rebound, foul…) or is subbed OUT before being subbed IN started the period.
    Quarter-break changes aren't logged, so if that finds fewer than 5, players from the end of the
    previous period who never appear in this one fill the gap, but only when exactly the right number
    are left (otherwise the period is incomplete)."""
    started, came_in = [], set()
    for ev in period_events:
        if ev["kind"] == "sub" and ev["side"] == side:
            if ev["out"] and ev["out"] not in came_in and ev["out"] not in started:
                started.append(ev["out"])
            if ev["in"]:
                came_in.add(ev["in"])
            continue
        if ev["kind"] not in _PRESENCE or ev.get("technical"):
            continue
        for key in ("player", "assister", "stealer", "blocker"):
            pid = ev.get(key)
            if pid and pid in teams[side]["ids"] and pid not in came_in and pid not in started:
                started.append(pid)
    if len(started) == 5:
        return started, True, None
    if len(started) > 5:
        return started[:5], False, f"{len(started)} players look like they started (expected 5)"
    seen = {pid for ev in period_events for pid in (ev.get("player"), ev.get("in"), ev.get("out"),
                                                    ev.get("assister"), ev.get("stealer"), ev.get("blocker")) if pid}
    quiet = [pid for pid in (previous_end or []) if pid not in started and pid not in seen]
    if len(started) + len(quiet) == 5:
        return started + quiet, True, None
    return started, False, f"only {len(started)} starters could be identified"


def stints(game):
    """The game cut into stretches with the same ten players, with what happened in each.

    Returns (stints, problems, events, teams). Each stint: period, start/end (elapsed seconds), the
    five per side, `complete`, and its events."""
    evs, teams = events(game)
    problems = []
    by_period = {}
    for ev in evs:
        by_period.setdefault(ev["period"], []).append(ev)
    out = []
    end_lineups = {"home": None, "away": None}
    for period in sorted(by_period):
        pevs = by_period[period]
        floor, complete = {}, True
        for side in ("home", "away"):
            if period == 1 and len(teams[side]["starters"]) == 5:
                floor[side] = list(teams[side]["starters"])
                continue
            five, sure, why = _period_starters(pevs, side, teams, end_lineups[side])
            floor[side] = five
            if not sure:
                complete = False
                problems.append(f"Period {period}, {teams[side]['abbr']}: {why}")
        start_t = sum(period_length(p) for p in range(1, period))
        current = {"period": period, "start": start_t, "home": list(floor["home"]), "away": list(floor["away"]),
                   "complete": complete, "events": []}
        for ev in pevs:
            if ev["kind"] == "sub" and ev["side"] in ("home", "away"):
                five = current[ev["side"]]
                if ev["out"] not in five or ev["in"] in five:
                    current["complete"] = False
                    problems.append(f"Period {period} {ev['clock']}: substitution doesn't match who was on the floor")
                t = ev["t"] if ev["t"] is not None else current["start"]
                current["end"] = t
                out.append(current)
                nxt = [p for p in five if p != ev["out"]] + ([ev["in"]] if ev["in"] and ev["in"] not in five else [])
                current = {"period": period, "start": t, "home": list(current["home"]), "away": list(current["away"]),
                           "complete": current["complete"], "events": []}
                current[ev["side"]] = nxt
                continue
            current["events"].append(ev)
        current["end"] = start_t + period_length(period)
        out.append(current)
        end_lineups = {"home": current["home"], "away": current["away"]}
        for s in out:
            if s["period"] == period and not complete:
                s["complete"] = False
    for s in out:
        for side in ("home", "away"):
            if len(s[side]) != 5:
                s["complete"] = False
    return [s for s in out if s["end"] > s["start"] or s["events"]], problems, evs, teams


# =========================================================
# Possessions and points
# =========================================================

def possession_ends(evs):
    """Which events end a possession, and for which side (the team that had the ball)."""
    ends = {}
    for i, ev in enumerate(evs):
        side = ev["side"]
        if side not in ("home", "away"):
            continue
        if ev["kind"] == "fga" and ev["made"]:
            # And-one: the free throw that follows ends it instead.
            follow = next((x for x in evs[i + 1:i + 6] if x["kind"] == "ft" and x["side"] == side
                           and x["t"] == ev["t"] and not x["technical"]), None)
            if not (follow and "1 of 1" in follow["text"].lower()):
                ends[ev["seq"]] = side
        elif ev["kind"] == "ft" and ev["last"] and ev["made"]:
            ends[ev["seq"]] = side
        elif ev["kind"] == "reb" and not ev["offensive"]:
            ends[ev["seq"]] = "away" if side == "home" else "home"      # the other team's possession ended
        elif ev["kind"] == "tov":
            ends[ev["seq"]] = side
    return ends


def _other(side):
    return "away" if side == "home" else "home"


# =========================================================
# On/off
# =========================================================

def _blank():
    return {"seconds": 0.0, "pts_for": 0, "pts_against": 0, "poss_for": 0, "poss_against": 0}


def _ratings(row):
    out = {"minutes": round(row["seconds"] / 60, 1), "pts_for": row["pts_for"], "pts_against": row["pts_against"],
           "poss_for": row["poss_for"], "poss_against": row["poss_against"]}
    out["ortg"] = round(100 * row["pts_for"] / row["poss_for"], 1) if row["poss_for"] else None
    out["drtg"] = round(100 * row["pts_against"] / row["poss_against"], 1) if row["poss_against"] else None
    out["net"] = round(out["ortg"] - out["drtg"], 1) if out["ortg"] is not None and out["drtg"] is not None else None
    return out


def on_off_counts(game):
    """Raw on/off sums per player for one game (add these up over games; don't average ratings).

    Only complete stints count, for both on and off, so on + off always equals the team's counted total."""
    lineup_stints, problems, evs, teams = stints(game)
    ends = possession_ends(evs)
    team_rows = {"home": _blank(), "away": _blank()}
    stint_rows = []
    for s in lineup_stints:
        if not s["complete"]:
            continue
        row = {side: _blank() for side in ("home", "away")}
        for side in ("home", "away"):
            row[side]["seconds"] = s["end"] - s["start"]
        for ev in s["events"]:
            h, a = ev["scored"]
            row["home"]["pts_for"] += h; row["home"]["pts_against"] += a
            row["away"]["pts_for"] += a; row["away"]["pts_against"] += h
            if ev["seq"] in ends:
                off = ends[ev["seq"]]
                row[off]["poss_for"] += 1
                row[_other(off)]["poss_against"] += 1
        stint_rows.append((s, row))
        for side in ("home", "away"):
            for k in team_rows[side]:
                team_rows[side][k] += row[side][k]
    players = {}
    for side in ("home", "away"):
        for pid in teams[side]["ids"]:
            on = _blank()
            for s, row in stint_rows:
                if pid in s[side]:
                    for k in on:
                        on[k] += row[side][k]
            off = {k: team_rows[side][k] - on[k] for k in on}
            players[pid] = {"side": side, "team": teams[side]["abbr"], "name": teams[side]["names"].get(pid, pid),
                            "on": on, "off": off}
    covered = sum(s["end"] - s["start"] for s, _ in stint_rows)
    total = sum(period_length(p) for p in {s["period"] for s in lineup_stints}) if lineup_stints else 0
    return {"players": players, "teams": team_rows, "problems": problems,
            "covered_seconds": covered, "game_seconds": total}


def on_off(games):
    """On/off ratings per player over one or more games: sums first, then ratings."""
    sums, problems, covered, total = {}, [], 0.0, 0.0
    for game in games:
        counts = on_off_counts(game)
        problems += counts["problems"]
        covered += counts["covered_seconds"]; total += counts["game_seconds"]
        for pid, row in counts["players"].items():
            mine = sums.setdefault(pid, {"name": row["name"], "team": row["team"], "on": _blank(), "off": _blank(), "games": 0})
            mine["games"] += 1
            for part in ("on", "off"):
                for k in mine[part]:
                    mine[part][k] += row[part][k]
    players = []
    for pid, row in sums.items():
        on, off = _ratings(row["on"]), _ratings(row["off"])
        diff = {k: (round(on[k] - off[k], 1) if on[k] is not None and off[k] is not None else None)
                for k in ("ortg", "drtg", "net")}
        players.append({"id": pid, "name": row["name"], "team": row["team"], "games": row["games"],
                        "on": on, "off": off, "on_minus_off": diff})
    players.sort(key=lambda p: -p["on"]["minutes"])
    return {"players": players, "coverage": round(covered / total, 3) if total else 0.0, "problems": problems,
            "notes": NOTES_ON_OFF}


NOTES_ON_OFF = [
    "Counted from play-by-play: real lineups, points and possessions; nothing from season averages.",
    "Possessions end on a made shot, a final free throw, a defensive rebound or a turnover; a possession still "
    "running when a period ends isn't counted.",
    "Free throws count for the players on the floor when they're shot.",
    "Stretches where the five on the floor can't be identified for sure are left out of both on and off "
    "(see coverage and problems).",
]


# =========================================================
# Box stats from plays (clutch, and the check against the box score)
# =========================================================

STAT_KEYS = ("PTS", "REB", "OREB", "DREB", "AST", "STL", "BLK", "TOV", "FGM", "FGA", "3PM", "3PA", "FTM", "FTA")


def _add_box(box, ev):
    def p(pid):
        return box.setdefault(pid, {k: 0 for k in STAT_KEYS})
    k = ev["kind"]
    if k == "fga" and ev.get("player"):
        row = p(ev["player"])
        row["FGA"] += 1
        if ev["three"]:
            row["3PA"] += 1
        if ev["made"]:
            row["FGM"] += 1
            row["PTS"] += 3 if ev["three"] else 2
            if ev["three"]:
                row["3PM"] += 1
            if ev.get("assister"):
                p(ev["assister"])["AST"] += 1
        if ev.get("blocker"):
            p(ev["blocker"])["BLK"] += 1
    elif k == "ft" and ev.get("player"):
        row = p(ev["player"])
        row["FTA"] += 1
        if ev["made"]:
            row["FTM"] += 1
            row["PTS"] += 1
    elif k == "reb" and ev.get("player"):
        row = p(ev["player"])
        row["REB"] += 1
        row["OREB" if ev["offensive"] else "DREB"] += 1
    elif k == "tov":
        if ev.get("player"):
            p(ev["player"])["TOV"] += 1
        if ev.get("stealer"):
            p(ev["stealer"])["STL"] += 1


def _pct(made, att):
    return round(100 * made / att, 1) if att else None


def _finish(row):
    out = dict(row)
    out["FG%"] = _pct(row["FGM"], row["FGA"]); out["3P%"] = _pct(row["3PM"], row["3PA"]); out["FT%"] = _pct(row["FTM"], row["FTA"])
    out["AST/TO"] = round(row["AST"] / row["TOV"], 2) if row.get("TOV") else None      # undefined with no turnovers
    return out


def box_from_plays(evs):
    box = {}
    for ev in evs:
        _add_box(box, ev)
    return box


def validate(game):
    """Play-by-play totals vs ESPN's box score, per player. An empty list means they agree."""
    evs, teams = events(game)
    mine = box_from_plays(evs)
    keys = {"PTS": "PTS", "REB": "REB", "AST": "AST", "STL": "STL", "BLK": "BLK", "TO": "TOV"}
    issues = []
    for team in game.get("box") or []:
        for p in team.get("players") or []:
            if p.get("dnp"):
                continue
            ours = mine.get(p["id"], {k: 0 for k in STAT_KEYS})
            stats = p.get("stats") or {}
            for theirs, key in keys.items():
                try:
                    value = int(float(stats.get(theirs)))
                except (TypeError, ValueError):
                    continue
                if value != ours[key]:
                    issues.append({"player": p.get("name"), "stat": key, "box": value, "plays": ours[key]})
            for theirs, (m, a) in {"FG": ("FGM", "FGA"), "3PT": ("3PM", "3PA"), "FT": ("FTM", "FTA")}.items():
                raw = str(stats.get(theirs) or "")
                if "-" in raw:
                    bm, ba = (int(x) for x in raw.split("-", 1))
                    if (bm, ba) != (ours[m], ours[a]):
                        issues.append({"player": p.get("name"), "stat": theirs, "box": raw, "plays": f"{ours[m]}-{ours[a]}"})
    return issues


# =========================================================
# Clutch
# =========================================================

CLUTCH_SECONDS = 300
CLUTCH_MARGIN = 5


def _is_clutch_moment(period, left, score):
    return period >= 4 and left is not None and left <= CLUTCH_SECONDS and abs(score[0] - score[1]) <= CLUTCH_MARGIN


def clutch(game):
    """Clutch stats for one game.

    The game turns clutch the first time it is in the last 5:00 of the 4th quarter or any overtime with
    the margin at 5 or fewer, and stays clutch for the rest of the game (even if the margin grows).
    Overtime counts the same way (a game tied late in the 4th is already clutch when OT starts)."""
    evs, teams = events(game)
    start, moment = None, None
    for i, ev in enumerate(evs):
        if _is_clutch_moment(ev["period"], ev["left"], ev["before"]):
            start, moment = i, (ev["period"], ev["clock"], ev["before"], ev["t"])
            break
        if ev["kind"] != "end" and _is_clutch_moment(ev["period"], ev["left"], ev["after"]):
            start, moment = i + 1, (ev["period"], ev["clock"], ev["after"], ev["t"])   # from right after this play
            break
    header = game.get("header") or {}
    out = {"clutch": start is not None, "definition": "Last 5:00 of the 4th or OT with the margin 5 or fewer; "
           "once reached, the rest of the game counts.", "teams": {}, "players": []}
    if start is None:
        return out
    part = evs[start:]
    period, clock, score, begin_t = moment
    out["started"] = {"period": period, "clock": clock, "score": {"home": score[0], "away": score[1]}}
    game_end = max((ev["t"] or 0) for ev in evs) if evs else 0
    begin_t = begin_t if begin_t is not None else game_end
    out["minutes"] = round(max(0.0, game_end - begin_t) / 60, 1)
    box = box_from_plays(part)
    ends = possession_ends(evs)
    poss = {"home": 0, "away": 0}
    pts = {"home": 0, "away": 0}
    for ev in part:
        h, a = ev["scored"]
        pts["home"] += h; pts["away"] += a
        if ev["seq"] in ends:
            poss[ends[ev["seq"]]] += 1
    final = evs[-1]["after"] if evs else (0, 0)
    for side in ("home", "away"):
        team_box = {k: 0 for k in STAT_KEYS}
        for pid in teams[side]["ids"]:
            for k in STAT_KEYS:
                team_box[k] += box.get(pid, {}).get(k, 0)
        team_box["PTS"] = pts[side]          # includes team points the play text can't tie to a player
        row = _finish(team_box)
        mine, theirs = (final[0], final[1]) if side == "home" else (final[1], final[0])
        complete = bool((header.get("state") == "post") or (game.get("final")))
        row.update({"abbr": teams[side]["abbr"], "possessions": poss[side],
                    "result": ("W" if mine > theirs else "L") if complete and mine != theirs else None})
        row["ORTG"] = round(100 * pts[side] / poss[side], 1) if poss[side] else None
        row["DRTG"] = round(100 * pts[_other(side)] / poss[_other(side)], 1) if poss[_other(side)] else None
        row["NET"] = round(row["ORTG"] - row["DRTG"], 1) if row["ORTG"] is not None and row["DRTG"] is not None else None
        out["teams"][side] = row
    for pid, row in box.items():
        side = _side_of(pid, teams)
        if side:
            out["players"].append({"id": pid, "name": teams[side]["names"].get(pid, pid), "team": teams[side]["abbr"], **_finish(row)})
    out["players"].sort(key=lambda r: (-r["PTS"], r["name"]))
    return out


# =========================================================
# Shot distances (from ESPN's "23-foot" text; no zones are invented)
# =========================================================

BUCKETS = (("0-4 ft", 0, 4), ("5-9 ft", 5, 9), ("10-15 ft", 10, 15), ("16 ft-3PT line", 16, 99))


def shot_profile(games, player_id=None):
    """Makes/attempts by distance for twos, threes and free throws kept separate. Distance is ESPN's.

    These are distance bands, not court zones: ESPN's text gives distance, not where on the floor
    (paint vs. not), so "paint" isn't claimed here."""
    rows = {name: {"FGM": 0, "FGA": 0} for name, _, _ in BUCKETS}
    rows["Unknown distance (2PT)"] = {"FGM": 0, "FGA": 0}
    threes = {"FGM": 0, "FGA": 0}
    fts = {"FTM": 0, "FTA": 0}
    for game in games:
        evs, _ = events(game)
        for ev in evs:
            if player_id and ev.get("player") != str(player_id):
                continue
            if ev["kind"] == "ft" and ev.get("player"):
                fts["FTA"] += 1; fts["FTM"] += 1 if ev["made"] else 0
                continue
            if ev["kind"] != "fga" or not ev.get("player"):
                continue
            target = threes if ev["three"] else None
            if target is None:
                d = ev.get("distance")
                name = next((n for n, lo, hi in BUCKETS if d is not None and lo <= d <= hi), "Unknown distance (2PT)")
                target = rows[name]
            target["FGA"] += 1
            target["FGM"] += 1 if ev["made"] else 0
    out = [{"band": name, **v, "FG%": _pct(v["FGM"], v["FGA"])} for name, v in rows.items()]
    out.append({"band": "3PT", **threes, "FG%": _pct(threes["FGM"], threes["FGA"])})
    return {"bands": out, "free_throws": {**fts, "FT%": _pct(fts["FTM"], fts["FTA"])},
            "points": sum(v["FGM"] * 2 for v in rows.values()) + threes["FGM"] * 3 + fts["FTM"]}


# =========================================================
# Lineups (actual, from play-by-play) — and what a "mock" lineup can honestly say
# =========================================================

def lineup_ratings(games, min_possessions=0):
    """Every five-man unit that actually played: minutes, points and possessions both ways, ratings."""
    units = {}
    for game in games:
        lineup_stints, _, evs, teams = stints(game)
        ends = possession_ends(evs)
        for s in lineup_stints:
            if not s["complete"]:
                continue
            for side in ("home", "away"):
                key = (teams[side]["abbr"], tuple(sorted(s[side])))
                row = units.setdefault(key, _blank())
                row["seconds"] += s["end"] - s["start"]
                for ev in s["events"]:
                    h, a = ev["scored"]
                    mine, theirs = (h, a) if side == "home" else (a, h)
                    row["pts_for"] += mine; row["pts_against"] += theirs
                    if ev["seq"] in ends:
                        if ends[ev["seq"]] == side:
                            row["poss_for"] += 1
                        else:
                            row["poss_against"] += 1
                units.setdefault(("names",), {}).update({pid: teams[side]["names"].get(pid, pid) for pid in s[side]})
    names = units.pop(("names",), {})
    out = []
    for (abbr, five), row in units.items():
        if row["poss_for"] + row["poss_against"] < min_possessions:
            continue
        out.append({"team": abbr, "players": [{"id": p, "name": names.get(p, p)} for p in five], **_ratings(row)})
    out.sort(key=lambda r: -r["minutes"])
    return out


# =========================================================
# Quarter by quarter (team and players), from the same play-by-play
# =========================================================

def quarter_splits(game):
    """Per period: each team's points, possessions and ratings, and each player's box line."""
    evs, teams = events(game)
    ends = possession_ends(evs)
    periods = {}
    for ev in evs:
        p = periods.setdefault(ev["period"], {"evs": [], "pts": {"home": 0, "away": 0}, "poss": {"home": 0, "away": 0}})
        p["evs"].append(ev)
        h, a = ev["scored"]
        p["pts"]["home"] += h; p["pts"]["away"] += a
        if ev["seq"] in ends:
            p["poss"][ends[ev["seq"]]] += 1
    out = []
    for period in sorted(periods):
        p = periods[period]
        box = box_from_plays(p["evs"])
        row = {"period": period, "label": f"Q{period}" if period <= 4 else f"OT{period - 4}", "teams": {}, "players": []}
        for side in ("home", "away"):
            mine, theirs = p["pts"][side], p["pts"][_other(side)]
            pf, pa = p["poss"][side], p["poss"][_other(side)]
            ortg = round(100 * mine / pf, 1) if pf else None
            drtg = round(100 * theirs / pa, 1) if pa else None
            row["teams"][side] = {"abbr": teams[side]["abbr"], "PTS": mine, "possessions": pf, "ORTG": ortg, "DRTG": drtg,
                                  "NET": round(ortg - drtg, 1) if ortg is not None and drtg is not None else None}
        for pid, line in box.items():
            side = _side_of(pid, teams)
            if side:
                row["players"].append({"id": pid, "name": teams[side]["names"].get(pid, pid), "team": teams[side]["abbr"], **_finish(line)})
        row["players"].sort(key=lambda r: -r["PTS"])
        out.append(row)
    return out


# =========================================================
# Passing that play-by-play can show: assists, assist points created, assisted vs. unassisted makes
# =========================================================

def passing(games, player_id=None):
    """Assist points created = points on made shots this player assisted (2 or 3 each). ESPN's play-by-play
    can't see free-throw assists, potential assists, passes or touches (those need player tracking)."""
    rows = {}
    for game in games:
        evs, teams = events(game)
        for ev in evs:
            if ev["kind"] == "tov" and ev.get("player"):
                rows.setdefault(ev["player"], _pass_row())["TOV"] += 1
            if ev["kind"] != "fga" or not ev["made"] or not ev.get("player"):
                continue
            pts = 3 if ev["three"] else 2
            shooter = rows.setdefault(ev["player"], _pass_row())
            if ev.get("assister"):
                a = rows.setdefault(ev["assister"], _pass_row())
                a["AST"] += 1
                a["AST_PTS"] += pts
                a["AST_3"] += 1 if ev["three"] else 0
                shooter["FGM_assisted"] += 1
            else:
                shooter["FGM_unassisted"] += 1
        names = {**teams["home"]["names"], **teams["away"]["names"]}
        for pid in rows:
            rows[pid].setdefault("name", names.get(pid, pid))
    out = []
    for pid, r in rows.items():
        if player_id and pid != str(player_id):
            continue
        made = r["FGM_assisted"] + r["FGM_unassisted"]
        out.append({"id": pid, **r, "AST/TO": round(r["AST"] / r["TOV"], 2) if r["TOV"] else None,
                    "assisted_pct": round(100 * r["FGM_assisted"] / made, 1) if made else None})
    out.sort(key=lambda r: -r["AST_PTS"])
    return out


def _pass_row():
    return {"AST": 0, "AST_PTS": 0, "AST_3": 0, "TOV": 0, "FGM_assisted": 0, "FGM_unassisted": 0}


# =========================================================
# Mock lineups: what the data can honestly say about five players together
# =========================================================

def mock_lineup(player_ids, games):
    """For any five players (teammates or not): each one's real on-court numbers, side by side, and the
    minutes and ratings of any part of the group that really played together. There is deliberately no
    combined "lineup rating": adding or averaging five players' numbers isn't how a lineup plays, so the
    result says so instead of inventing one."""
    ids = [str(p) for p in player_ids][:5]
    onoff = {p["id"]: p for p in on_off(games)["players"]}
    together = {"seconds": 0.0, "pts_for": 0, "pts_against": 0, "poss_for": 0, "poss_against": 0}
    pairs = {}
    for game in games:
        lineup_stints, _, evs, teams = stints(game)
        ends = possession_ends(evs)
        for s in lineup_stints:
            if not s["complete"]:
                continue
            for side in ("home", "away"):
                on = [p for p in ids if p in s[side]]
                for i in range(len(on)):
                    for j in range(i + 1, len(on)):
                        key = tuple(sorted((on[i], on[j])))
                        pairs[key] = pairs.get(key, 0.0) + s["end"] - s["start"]
                if len(on) == len(ids) == 5:
                    together["seconds"] += s["end"] - s["start"]
                    for ev in s["events"]:
                        h, a = ev["scored"]
                        mine, theirs = (h, a) if side == "home" else (a, h)
                        together["pts_for"] += mine; together["pts_against"] += theirs
                        if ev["seq"] in ends:
                            together["poss_for" if ends[ev["seq"]] == side else "poss_against"] += 1
    actual = _ratings(together) if together["seconds"] else None
    return {
        "players": [{"id": p, **({k: onoff[p][k] for k in ("name", "team", "on", "off", "on_minus_off")} if p in onoff else {"name": p, "on": None})}
                    for p in ids],
        "played_together": actual,                                   # real, only if all five shared the floor
        "pairs_minutes": [{"players": list(k), "minutes": round(v / 60, 1)} for k, v in sorted(pairs.items(), key=lambda kv: -kv[1])],
        "projection": None,
        "notes": ["Each player's numbers are his own, from the games given; they are not combined into a lineup rating.",
                  "'played_together' exists only when all five were on the floor at the same time in these games."],
    }
