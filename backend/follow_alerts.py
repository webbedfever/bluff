"""
Alerts for followed teams and players.

Following never sends anything by itself. Each follow has its own list of
alerts the person turned on with the bell on that team or player (Follow.alerts),
and each alert kind is also a notification category in Settings (inbox and
email can be switched off there). An alert goes out only when both say yes.

Everything here reads data Bluff already keeps fresh (the 7-second games
cache, cached box scores, rosters, the news archive, standout performances):
no extra API requests. Each alert has a dedupe key, so restarts and repeated
passes never send one twice, and only fresh moments are announced (no
"game started" during the 4th quarter after a restart).
"""

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

import game_updates
import nba_data
import notify as notify_module
from espn_provider import get_cached_espn_summary
from models import Follow, Notification, StandoutPerformance, utcnow
from settlement import player_stats

FRESH = timedelta(hours=3)
_injuries = {}          # athlete id -> last injury status seen (first pass only learns)
_learned = {"injuries": False}


def _followers(db):
    """{(kind, target): [(user_id, set(alerts))]} for follows with any alert on."""

    out = {}
    for f in db.scalars(select(Follow).where(Follow.alerts.is_not(None))).all():
        try:
            alerts = set(json.loads(f.alerts or "[]"))
        except ValueError:
            continue
        if alerts:
            out.setdefault((f.kind, f.target_id), []).append((f.user_id, alerts))
    return out


_this_run = set()


def _send(db, user_id, category, title, body, link, key, image=None):
    if key in _this_run or db.scalar(select(Notification.id).where(Notification.dedupe_key == key)):
        return False
    _this_run.add(key)
    notify_module.notify(db, user_id, category, title, body, link=link, dedupe_key=key, kind=f"alert_{category}", image=image)
    return True


def _https(url):
    url = str(url or "")
    return url if url.startswith("https://") and len(url) <= 300 else None


def _start(game):
    try:
        return datetime.fromisoformat(str(game.get("scheduled_start")).replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def _players_in_game(game):
    """Followed-player lookup needs who's on each team: ESPN athlete ids from the cached rosters."""
    ids = {}
    for side in ("home_abbreviation", "visitor_abbreviation"):
        abbr = game.get(side)
        for p in (nba_data.get(f"roster:{abbr}") or {}).get("players") or []:
            ids[str(p["id"])] = (abbr, p.get("name"))
    return ids


def game_alerts(db, games, follows, now):
    sent = 0
    for game in games:
        state = str(game.get("status_state") or "")
        if state not in ("in_progress", "final"):
            continue
        gid = str(game["id"])
        home, away = game.get("home_abbreviation"), game.get("visitor_abbreviation")
        matchup = f"{away} @ {home}"
        start = _start(game)
        if start is None or now - start > timedelta(hours=6):
            continue
        roster = _players_in_game(game)

        # Tipoff: only early in the 1st quarter.
        left = game_updates.seconds_left(game.get("time"))
        if state == "in_progress" and int(game.get("period") or 0) == 1 and (left is None or left >= 9 * 60):
            for abbr in (home, away):
                for user_id, alerts in follows.get(("team", abbr), []):
                    if "game_start" in alerts:
                        sent += _send(db, user_id, "game_start", f"{matchup} has tipped off", f"Follow along live on Bluff.",
                                      f"#scores/{gid}", f"alert:start:{gid}:{user_id}", f"team:{abbr}")
            for athlete, (abbr, name) in roster.items():
                for user_id, alerts in follows.get(("player", athlete), []):
                    if "game_start" in alerts:
                        sent += _send(db, user_id, "game_start", f"{name} and {abbr} are underway", matchup,
                                      f"#players/{athlete}", f"alert:start:{gid}:{user_id}:{athlete}", f"player:{athlete}")

        # Quarter ends, overtime and finals: the same moments as the game bell.
        for key, home_score, away_score, deliver in game_updates.events_for(game, now):
            if not deliver:
                continue
            category = "final_scores" if key == "final" else "quarter_scores"
            event = type("E", (), {"home_name": game.get("home_team"), "away_name": game.get("visitor_team"),
                                   "home_abbr": home, "away_abbr": away, "home_score": home_score,
                                   "away_score": away_score, "event_key": key})()
            subject, _headline, sentence = game_updates.describe(event)
            for abbr in (home, away):
                for user_id, alerts in follows.get(("team", abbr), []):
                    if category in alerts:
                        sent += _send(db, user_id, category, subject, sentence, f"#scores/{gid}", f"alert:{key}:{gid}:{user_id}", f"team:{abbr}")

        # Final statlines for followed players, from the final box score.
        if state == "final":
            summary = get_cached_espn_summary(gid)
            if summary:
                stats = player_stats(summary)
                for athlete, (abbr, name) in roster.items():
                    line = stats.get(athlete)
                    if not line:
                        continue
                    for user_id, alerts in follows.get(("player", athlete), []):
                        if "final_statlines" in alerts:
                            text = ", ".join(f"{line.get(k)} {k}" for k in ("PTS", "REB", "AST") if line.get(k) not in (None, ""))
                            sent += _send(db, user_id, "final_statlines", f"Final: {name} — {text}", f"{matchup} · {line.get('MIN', '')} min",
                                          f"#players/{athlete}/last-game/{gid}", f"alert:final_line:{gid}:{athlete}:{user_id}", f"player:{athlete}")
    return sent


def standout_alerts(db, follows, now):
    sent = 0
    rows = db.scalars(select(StandoutPerformance).where(StandoutPerformance.created_at >= now - FRESH)).all()
    for row in rows:
        for user_id, alerts in follows.get(("player", str(row.athlete_id)), []):
            if "impressive_statlines" in alerts:
                sent += _send(db, user_id, "impressive_statlines", f"{row.name}: {row.statline}", row.headline,
                              f"#players/{row.athlete_id}/last-game/{row.espn_game_id}", f"alert:standout:{row.id}:{user_id}", f"player:{row.athlete_id}")
    return sent


def injury_alerts(db, follows, now):
    sent = 0
    current = {}
    for team in nba_data.teams():
        for p in (nba_data.get(f"roster:{team['abbr']}") or {}).get("players") or []:
            current[str(p["id"])] = ((p.get("injury") or {}).get("status") or "Active", p.get("name"), team["abbr"])
    if not _learned["injuries"]:
        _injuries.update({k: v[0] for k, v in current.items()})
        _learned["injuries"] = bool(current)
        return 0
    day = now.date().isoformat()
    for athlete, (status, name, abbr) in current.items():
        before = _injuries.get(athlete)
        _injuries[athlete] = status
        if before is None or before == status:
            continue
        for user_id, alerts in follows.get(("player", athlete), []):
            if "injuries" in alerts:
                sent += _send(db, user_id, "injuries", f"{name}: {status}", f"Was {before}. ({abbr})",
                              f"#players/{athlete}", f"alert:injury:{athlete}:{status}:{day}:{user_id}", f"player:{athlete}")
    return sent


def news_alerts(db, follows, now):
    sent = 0
    cutoff = (now - FRESH).isoformat()[:19]
    for article in nba_data.get("news") or []:
        if str(article.get("published") or "")[:19] < cutoff:
            continue
        link = article.get("url") or "#stats"
        targets = [("player", a, "player_news") for a in article.get("athletes") or []] + \
                  [("team", t, "team_news") for t in article.get("teams") or []]
        told = set()
        for kind, target, category in targets:
            for user_id, alerts in follows.get((kind, str(target)), []):
                if category in alerts and user_id not in told:
                    told.add(user_id)
                    sent += _send(db, user_id, category, article.get("headline") or "News", article.get("description") or "",
                                  link, f"alert:news:{article.get('id')}:{user_id}",
                                  _https(article.get("image")) or (f"{kind}:{target}"))
    return sent


def input_signature():
    """What the non-game alerts read (news, injury report, standouts), summarized from memory. When it
    hasn't changed and no game is on, a pass would find nothing new, so main.py skips the database."""

    injuries = []
    for team in nba_data.teams():
        for p in (nba_data.get(f"roster:{team['abbr']}") or {}).get("players") or []:
            status = (p.get("injury") or {}).get("status")
            if status:
                injuries.append((str(p["id"]), status))
    return (nba_data.stamp("news"), hash(tuple(sorted(injuries))), len(nba_data._standouts_seen))


def run(session_factory, games):
    now = utcnow()
    _this_run.clear()
    with session_factory() as db:
        follows = _followers(db)
        if not follows:
            return 0
        sent = game_alerts(db, games, follows, now) + standout_alerts(db, follows, now) \
            + injury_alerts(db, follows, now) + news_alerts(db, follows, now)
        db.commit()
        return sent
