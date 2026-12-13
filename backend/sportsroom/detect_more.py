"""More story types from data Bluff already has (no new provider, no extra requests):

  stretch      multi-game recap ("over his last 6 games"), from the player's cached game log,
               only when the run is genuinely unusual and only once a week per player.
  injury       a player newly listed on the injury report, with the line from the game he just
               played when there is one. The status and the body part are exactly what the
               injury report data says; nothing about severity or timelines is added.
  return       a player who was out and has now PLAYED (confirmed: he's in a final box score), or
               who has come off the injury report (stage "expected" — the story says only that).
  roster_move  a player who moved from one team's roster to another's, confirmed by both rosters.
               Bluff's data says THAT he moved, not how (trade / waiver / signing), so the story says
               only what the rosters show unless a credited news report adds more.

The roster comparisons keep a snapshot in sportsroom_settings ("roster_state"). The first scan
only takes the snapshot, so turning this on never floods the Studio with old news.
"""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from models import StoryEvent, utcnow
from sportsroom import config
from sportsroom.detect import _base_facts, _pct, _r1, game_date

ET = ZoneInfo("America/New_York")
LISTED = ("Out", "Doubtful", "Questionable", "Day-To-Day")


def _short_date(iso):
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(ET)
        return d.strftime("%b ") + str(d.day)
    except ValueError:
        return str(iso or "")[:10]


def _label(day):
    try:
        d = datetime.strptime(str(day)[:10], "%Y-%m-%d")
        return d.strftime("%b ") + str(d.day)
    except ValueError:
        return None


def _ppg(ctx, pid):
    avg = ctx.season_avg(pid) or {}
    return float(avg.get("pts") or 0), avg


# ---------------------------------------------------------
# Multi-game recaps
# ---------------------------------------------------------

def stretch_events(boxes, ctx, cfg, recent_stretch=lambda pid: False):
    """Multi-game posts: a player's last N games (N = stretch.games) when the run as a whole is notable.

    Each game is rated like a single performance (sportsroom/performance.py: points, 1.2x rebounds,
    1.5x assists, 3x steals and blocks, shooting efficiency, threes). The run qualifies when
      - it's consistently strong: average rating >= stretch.min_avg_rating and no game below
        stretch.min_floor (one dud breaks a run), or
      - it's a scoring run: stretch.min_avg_pts a night, or stretch.thirty_run straight 30-point games,
        or stretch.min_over_season above his season average (with every game at the floor).
    Only right after a game the log already includes, with every game's line complete; one per player
    per stretch.cooldown_days."""
    from sportsroom import performance
    S = cfg["stretch"]
    if not S["enabled"]:
        return []
    out = []
    n = max(3, min(10, int(S["games"])))
    for box in boxes:
        for team_abbr, players in box["teams"].items():
            for p in players:
                if (p["line"].get("pts") or 0) < 15 or recent_stretch(p["id"]):
                    continue
                found = ctx.game_log(p["id"])
                if not found:
                    continue
                games, _gp = found
                games = [g for g in games if not g.get("postseason") or box["postseason"]]
                if not games or str(games[0].get("event_id")) != str(box["game_id"]):
                    continue          # the log doesn't include tonight yet: never recap stale numbers
                last = games[:n]
                need = ("pts", "reb", "ast")
                if len(last) < n or any(any((g.get("stats") or {}).get(k) is None for k in need) or not g.get("opponent") for g in last):
                    continue          # a game with missing numbers or no opponent: no post
                ratings = [performance.rating(g["stats"], str(g.get("result") or "").upper().startswith("W"))[0] for g in last]
                pts = [int(g["stats"]["pts"]) for g in last]
                reb = [int(g["stats"].get("reb") or 0) for g in last]
                ast = [int(g["stats"].get("ast") or 0) for g in last]
                fgm = sum(int(g["stats"].get("fgm") or 0) for g in last)
                fga = sum(int(g["stats"].get("fga") or 0) for g in last)
                avg = round(sum(pts) / n, 1)
                avg_rating, floor = round(sum(ratings) / n, 1), min(ratings)
                run30 = 0
                for v in pts:
                    if v < 30:
                        break
                    run30 += 1
                season, _ = _ppg(ctx, p["id"])
                reasons = []
                if avg_rating >= S["min_avg_rating"] and floor >= S["min_floor"]:
                    reasons.append("consistent")
                if avg >= S["min_avg_pts"]:
                    reasons.append("avg")
                if run30 >= S["thirty_run"]:
                    reasons.append("run30")
                if season and avg >= season + S["min_over_season"] and avg >= 22 and floor >= S["min_floor"]:
                    reasons.append("above_season")
                if not reasons:
                    continue
                score = 50 + max(0, int((avg_rating - 38) * 1.5)) + run30 * 4 + (6 if "above_season" in reasons else 0)
                facts = _base_facts(box, team_abbr, ctx)
                facts.update({
                    "kind": "stretch", "n": n, "reasons": reasons, "thirty_run": run30 if run30 >= 2 else None, "run_threshold": 30,
                    "player": {"id": p["id"], "name": p["name"], "jersey": p.get("jersey"), "position": p.get("position"), "team": team_abbr},
                    "averages": {"pts": avg, "reb": _r1(sum(reb) / n), "ast": _r1(sum(ast) / n), "fg_pct": _pct(fgm, fga)},
                    "rating": {"avg": avg_rating, "floor": floor},
                    "season_avg": {"pts": _r1(season)} if season else None,
                    "games": [{"date_short": _short_date(g.get("date")), "opponent": g.get("opponent"),
                               "result": g.get("result"), "pts": int(g["stats"]["pts"]), "reb": int(g["stats"].get("reb") or 0),
                               "ast": int(g["stats"].get("ast") or 0)} for g in last],          # most recent first
                })
                facts["valid_until"] = performance.fresh_until(facts, cfg)
                out.append({"dedupe_key": f"stretch:{p['id']}:{box['game_id']}", "kind": "stretch", "score": min(95, int(score)),
                            "game_id": box["game_id"], "player_id": p["id"], "team_abbr": team_abbr, "facts": facts})
    return out


# ---------------------------------------------------------
# Roster-based: injuries, returns, moves
# ---------------------------------------------------------

def _player_line_tonight(boxes, pid):
    for box in boxes:
        for abbr, players in box["teams"].items():
            for p in players:
                if p["id"] == pid and (p["line"].get("min") or 0) > 0:
                    return box, abbr, p
    return None


def roster_events(rosters, previous, boxes, ctx, cfg, now=None, missed_counter=None, status_feed=False):
    """rosters: {abbr: {"players": [...], "updated_at": iso}} (fresh caches only).
    previous: the last snapshot {pid: {...}}. Returns (events, new_snapshot)."""
    A = cfg["availability"]
    now = now or utcnow()
    today = now.strftime("%Y-%m-%d")
    snap = {k: dict(v) for k, v in (previous or {}).items()}
    events = []
    seen_now = {}
    for abbr, roster in rosters.items():
        for p in roster.get("players") or []:
            seen_now[p["id"]] = (abbr, p)
    for pid, (abbr, p) in seen_now.items():
        inj = p.get("injury") or {}
        status = inj.get("status") if inj.get("status") in LISTED else None
        before = snap.get(pid)
        ppg, avg = _ppg(ctx, pid)
        entry = {"team": abbr, "jersey": p.get("jersey"), "name": p.get("name"), "status": status,
                 "detail": inj.get("detail") if status else None, "since": (before or {}).get("since"),
                 "last_out": (before or {}).get("last_out")}
        if before is None:        # first time Bluff sees him on a roster: snapshot only, never "news"
            entry["since"] = (inj.get("date") or today)[:10] if status else None
            snap[pid] = entry
            continue
        if not A["enabled"]:
            snap[pid] = entry
            continue
        # Moved teams: confirmed only when the old team's roster (also current) no longer lists him.
        if before and before.get("team") and before["team"] != abbr and before["team"] in rosters \
                and pid not in {x["id"] for x in rosters[before["team"]].get("players") or []} and ppg >= A["min_ppg"] * 0.6:
            facts = {"kind": "roster_move", "final": True, "date": now.isoformat() + "Z",
                     "player": {"id": pid, "name": p.get("name"), "jersey": p.get("jersey"), "position": p.get("position"), "team": abbr},
                     "from_team": ctx.team_info(before["team"]), "to_team": ctx.team_info(abbr), "team": ctx.team_info(abbr),
                     "season_avg": {"pts": _r1(ppg), "reb": _r1(avg.get("reb")), "ast": _r1(avg.get("ast"))} if avg else None,
                     "jersey_changed": bool(before.get("jersey") and p.get("jersey") and str(before["jersey"]) != str(p["jersey"])),
                     "_review": [{"text": "Confirmed by both team rosters. Bluff's data doesn't say how he moved (trade, waiver, "
                                          "signing): keep the wording to 'joins / is now on the roster' unless a credited report says more.",
                                  "blocking": False}]}
            events.append({"dedupe_key": f"move:{pid}:{before['team']}:{abbr}", "kind": "roster_move", "score": int(58 + ppg * 1.5),
                           "game_id": None, "player_id": pid, "team_abbr": abbr, "facts": facts})
        # Newly listed on the injury report.
        if status and not (before or {}).get("status"):
            entry["since"] = (inj.get("date") or today)[:10]
            played_tonight = _player_line_tonight(boxes, pid) if A["injury_with_game"] else None
            # With game-day status updates on, the plain "newly listed" case is covered there; the roster
            # story is kept for the injury that comes with tonight's game line.
            if ppg >= A["min_ppg"] and (played_tonight or not status_feed):
                facts = {"kind": "injury", "final": True, "date": now.isoformat() + "Z", "status": status,
                         "detail": inj.get("detail"), "status_date": (inj.get("date") or "")[:10] or None,
                         "source_line": "INJURY REPORT",
                         "player": {"id": pid, "name": p.get("name"), "jersey": p.get("jersey"), "position": p.get("position"), "team": abbr},
                         "team": ctx.team_info(abbr), "season_avg": {"pts": _r1(ppg)}}
                score = 50 + int(ppg) + (8 if status == "Out" else 0)
                game_id = None
                played = _player_line_tonight(boxes, pid) if A["injury_with_game"] else None
                if played:
                    box, team_abbr, bp = played
                    base = _base_facts(box, team_abbr, ctx)
                    facts["last_game"] = {"game_id": box["game_id"], "opponent": base["opponent"], "result": base["result"],
                                          "score": base["score"], "line": {k: bp["line"].get(k) for k in ("pts", "reb", "ast", "min")}}
                    game_id = box["game_id"]
                    score += 6
                events.append({"dedupe_key": f"injury:{pid}:{entry['since']}", "kind": "injury", "score": score,
                               "game_id": game_id, "player_id": pid, "team_abbr": abbr, "facts": facts})
        # Came off the report: remember when, so a game in the next days counts as the return.
        if (before or {}).get("status") and not status:
            entry["last_out"] = {"since": before.get("since"), "cleared": today, "status": before.get("status")}
            entry["since"] = None
            if before.get("status") == "Out" and ppg >= A["min_ppg"] * 1.3 and not _player_line_tonight(boxes, pid) and not status_feed:
                events.append({"dedupe_key": f"return-expected:{pid}:{before.get('since')}", "kind": "return", "score": int(38 + ppg),
                               "game_id": None, "player_id": pid, "team_abbr": abbr,
                               "facts": {"kind": "return", "stage": "expected", "final": True, "date": now.isoformat() + "Z",
                                         "player": {"id": pid, "name": p.get("name"), "jersey": p.get("jersey"), "team": abbr},
                                         "team": ctx.team_info(abbr), "out_since": before.get("since"),
                                         "out_since_label": _label(before.get("since")), "season_avg": {"pts": _r1(ppg)}}})
        # Confirmed return: he was out and he just played.
        # (Only an absence that began before this game counts; being listed Out after playing tonight is an injury.)
        out_info = entry.get("last_out") or ({"since": before.get("since"), "status": "Out"} if (before or {}).get("status") == "Out" else None)
        played = _player_line_tonight(boxes, pid)
        if out_info and out_info.get("since") and out_info.get("status") == "Out" and played \
                and game_date(played[0]["date"]) > str(out_info["since"])[:10]:
            box, team_abbr, bp = played
            missed = missed_counter(team_abbr, out_info["since"], box["game_id"]) if missed_counter else None
            if (missed or 0) >= A["return_min_missed"] or (missed is None and ppg >= A["min_ppg"] * 1.3):
                facts = _base_facts(box, team_abbr, ctx)
                facts.update({"kind": "return", "stage": "confirmed", "out_since": out_info["since"], "missed_games": missed,
                              "out_since_label": _label(out_info["since"]),
                              "player": {"id": pid, "name": bp["name"], "jersey": bp.get("jersey"), "position": bp.get("position"), "team": team_abbr},
                              "line": {k: bp["line"].get(k) for k in ("pts", "reb", "ast", "stl", "blk", "min", "fgm", "fga")},
                              "season_avg": {"pts": _r1(ppg)}})
                events.append({"dedupe_key": f"return:{pid}:{box['game_id']}", "kind": "return",
                               "score": int(52 + ppg + min(missed or 0, 20)), "game_id": box["game_id"], "player_id": pid,
                               "team_abbr": team_abbr, "facts": facts})
            entry["last_out"] = None
        snap[pid] = entry
    return events, snap


def missed_games_counter(ctx):
    """Team games played after `since` and before this game (what he missed), from the cached schedule."""
    def count(abbr, since, game_id):
        games = ctx.schedule(abbr)
        if not games:
            return None
        n = 0
        for g in games:
            if str(g.get("id")) == str(game_id):
                return n
            if g.get("result") in ("W", "L") and game_date(g.get("date")) >= since:
                n += 1
        return None
    return count


def live_rosters():
    import nba_data
    out = {}
    for team in nba_data.teams():
        cached = nba_data.get(f"roster:{team['abbr']}")
        if cached and cached.get("players"):
            out[team["abbr"]] = cached
    return out


def traded_recently(db, days=21):
    """Player ids in a trade story from the last few weeks (their roster change is that trade, not news)."""
    import json as _json
    since = utcnow() - timedelta(days=days)
    out = set()
    for facts in db.scalars(select(StoryEvent.facts_json).where(StoryEvent.kind == "trade", StoryEvent.detected_at >= since)).all():
        out |= {str(p["id"]) for p in (_json.loads(facts or "{}").get("players") or []) if p.get("id")}
    return out


def extra_events(db, boxes, ctx, cfg, rosters=None, games=None, articles=None, directory=None):
    """All the new kinds for this scan; keeps the roster snapshot up to date."""
    week = utcnow() - timedelta(days=cfg["stretch"]["cooldown_days"])
    recent = set(db.scalars(select(StoryEvent.player_id).where(StoryEvent.kind == "stretch", StoryEvent.detected_at >= week)).all())
    events = stretch_events(boxes, ctx, cfg, lambda pid: pid in recent)
    traded = traded_recently(db)
    # Trades from ESPN's NBA news (already downloaded for the homepage): sportsroom/trades.py.
    try:
        from sportsroom import news, trades
        if articles is None:
            import nba_data
            articles = nba_data.get("news") or []
        found = trades.trade_events(db, articles, directory or news.live_directory(), cfg, recent_trade_players=traded)
        events += found
        traded |= {str(p["id"]) for e in found for p in e["facts"]["players"] if p.get("id")}
    except Exception as error:   # noqa: BLE001  never let one article stop game stories
        print(f"Sportsroom trades error: {error}")
    rosters = live_rosters() if rosters is None else rosters
    if rosters:
        previous = config.get_setting(db, "roster_state", {}) or {}
        more, snap = roster_events(rosters, previous, boxes, ctx, cfg, missed_counter=missed_games_counter(ctx),
                                   status_feed=cfg["player_status"]["enabled"])
        config.put_setting(db, "roster_state", snap)
        # A player whose move is a trade story already: his roster change isn't a second story.
        events += [e for e in more if not (e["kind"] == "roster_move" and str(e.get("player_id")) in traded)]
    return events
