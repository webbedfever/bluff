"""
NBA teams, players and stats for the team pages, player profiles, Stats hub
and search.

How it fetches (all from ESPN's free public endpoints, never because someone
opened a page):

    every 30 min   league-wide player stats (1 request), team stats (1), news (1)
    every 6 h      each team's roster and schedule (30 + 30, one per tick)
    once a day     the team list (1)
    rolling        each player's bio, season history and game log (3), about
                   once a day per player; players who just finished a game
                   are refreshed first
    once ever      a finished season's league table (kept for rankings)

One job runs per tick (every few seconds), so requests are spread out. Every
result is saved in the database (nba_cache), so restarts start warm, and the
pages read only from memory. Live box scores and play-by-play come from the
existing 7-second game cache, not from here.
"""

import base64
import json
import re
import zlib
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

import requests
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import db_quiet
import game_views
import moderation
import nba_parse as parse
import nba_rankings
import nba_teamstats
from accounts import StrictModel, current_user, iso
from db import get_db
from espn_provider import get_cached_espn_summary, normalize_abbreviation, summary_is_final
from models import AuthSession, Follow, NbaCacheEntry, PlayerNickname, SearchClick, StandoutPerformance, User, utcnow
from rate_limit import enforce
from security import hash_token

router = APIRouter(prefix="/api", tags=["nba"])

SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
WEB = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba"
CORE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

TEAMS_EVERY = 24 * 3600
LEAGUE_EVERY = 30 * 60
NEWS_EVERY = 10 * 60          # ESPN's NBA news: also Sportsroom's trade source (one free request per 10 minutes)
ROSTER_EVERY = 6 * 3600
SCHEDULE_EVERY = 6 * 3600
PLAYER_EVERY = 24 * 3600
PLAYER_STALE_PACE = 60          # seconds between routine player refreshes
PAST_SEASONS = 25               # oldest season table kept for rankings
AWARDS_EVERY = 7 * 24 * 3600
NEWS_KEEP_DAYS = 14

DEFAULT_POPULAR = ["3945274", "5104157", "3112335"]   # Luka Doncic, Victor Wembanyama, Nikola Jokic

_lock = threading.RLock()
_store = {}          # key -> {"data": ..., "at": epoch}
_priority = deque(maxlen=25)
_providers = {
    "games": lambda: [],
    "standings": lambda: [],
    "depth_charts": lambda: {},
}
_session_factory = None
_last_player_crawl = 0.0
_standouts_seen = set()
_backoff = {}        # job name -> epoch before which it isn't retried
_wanted = deque(maxlen=400)   # on-demand jobs: "game:<id>", "awards:<id>", "gamelog:<id>:<season>"
stats = {"requests": 0, "errors": 0}


def configure(games=None, standings=None, depth_charts=None, session_factory=None):
    global _session_factory
    if games:
        _providers["games"] = games
    if standings:
        _providers["standings"] = standings
    if depth_charts:
        _providers["depth_charts"] = depth_charts
    if session_factory:
        _session_factory = session_factory


# =========================================================
# Store (memory + database)
# =========================================================
#
# The database copy only lets Bluff start warm after a restart. It used to be read whole (~17 MB of JSON)
# at every start and rewritten on every refresh, which used up Neon's 5 GB/month network transfer and kept
# its compute awake. Now:
#   * rows are saved zlib-compressed ("z1:" + base64), several times smaller;
#   * at start only the small, always-needed rows are read; big historical rows (past seasons' league
#     tables, archived box scores, game logs) are read one by one the first time something asks for them;
#   * refreshes are saved in batches while the database is awake anyway (or every few hours, or at
#     shutdown), never read back before writing. If Bluff stops before a batch is saved, the next start
#     just refetches those entries from ESPN, as it would anyway.

LAZY_PREFIXES = ("league:", "game:", "gamelog:")
FLUSH_EVERY = 3 * 3600        # oldest unsaved refresh waits at most this long
FLUSH_BATCH = 60              # ...or until this many entries are waiting
_index = {}          # key -> epoch fetched: rows saved in the database, not read into memory yet
_dirty = {}          # key -> epoch first changed since the last save
_deleted = set()     # keys pruned from memory, to delete from the database at the next save
persist = {"saved": 0, "loaded": 0, "loaded_bytes": 0, "saved_bytes": 0, "flushes": 0, "lazy_loads": 0}


def encode(data):
    raw = json.dumps(data, separators=(",", ":")).encode()
    return "z1:" + base64.b64encode(zlib.compress(raw, 6)).decode()


def decode(text):
    if text.startswith("z1:"):
        return json.loads(zlib.decompress(base64.b64decode(text[3:])))
    return json.loads(text)


def _entry(key):
    with _lock:
        entry = _store.get(key)
        indexed = entry is None and key in _index
    if indexed:
        entry = _load_one(key)
    return entry


def _load_one(key):
    """Read one saved row the first time it's needed."""

    if _session_factory is None:
        return None
    try:
        with _session_factory() as db:
            row = db.get(NbaCacheEntry, key)
            if row is None:
                with _lock:
                    _index.pop(key, None)
                return None
            text, fetched = row.data, row.fetched_at
        entry = {"data": decode(text), "at": fetched.replace(tzinfo=timezone.utc).timestamp()}
    except Exception as error:  # noqa: BLE001  treated as missing: refetched from ESPN
        print(f"Bluff: couldn't read NBA cache entry {key}: {error}")
        with _lock:
            _index.pop(key, None)
        return None
    with _lock:
        _index.pop(key, None)
        _store.setdefault(key, entry)
        if not text.startswith("z1:"):
            _dirty.setdefault(key, time.time())     # saved compressed at the next save
        persist["lazy_loads"] += 1
        persist["loaded_bytes"] += len(text)
        return _store[key]


def has(key):
    """Is there data for this key (in memory or saved), without reading it?"""
    with _lock:
        return key in _store or key in _index


def get(key):
    entry = _entry(key)
    return entry["data"] if entry else None


def _at(key):
    with _lock:
        entry = _store.get(key)
        if entry:
            return entry["at"]
        return _index.get(key)


def age(key):
    at = _at(key)
    return time.time() - at if at is not None else None


def stamp(key):
    return _at(key)


def updated_at(key):
    at = _at(key)
    if at is None:
        return None
    return datetime.fromtimestamp(at, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def put(key, data, at=None):
    at = at or time.time()
    with _lock:
        _store[key] = {"data": data, "at": at}
        _index.pop(key, None)
        _deleted.discard(key)
        if _session_factory is not None:
            _dirty.setdefault(key, time.time())


def flush_due(now=None):
    """Save now? Only if something waits and the database is awake anyway, or the wait got long."""

    now = now or time.time()
    with _lock:
        if not _dirty and not _deleted:
            return False
        oldest = min(_dirty.values()) if _dirty else now
        waiting = len(_dirty) + len(_deleted)
    return db_quiet.user_recent() or db_quiet.any_recent(60) or now - oldest >= FLUSH_EVERY or waiting >= FLUSH_BATCH


def flush(force=False):
    """Save changed entries (compressed) in one transaction. Never reads the old rows."""

    if _session_factory is None or not (force or flush_due()):
        return 0
    with _lock:
        keys = list(_dirty)
        rows = []
        for key in keys:
            entry = _store.get(key)
            if entry is not None:
                rows.append((key, entry["data"], entry["at"]))
        gone = list(_deleted)
    if not rows and not gone:
        return 0
    encoded = [(key, encode(data), datetime.fromtimestamp(at, timezone.utc).replace(tzinfo=None)) for key, data, at in rows]
    try:
        with _session_factory() as db:
            for key, text, when in encoded:
                done = db.execute(update(NbaCacheEntry).where(NbaCacheEntry.key == key)
                                  .values(data=text, fetched_at=when)).rowcount
                if not done:
                    db.add(NbaCacheEntry(key=key, data=text, fetched_at=when))
                    db.flush()
            if gone:
                db.execute(delete(NbaCacheEntry).where(NbaCacheEntry.key.in_(gone)))
            db.commit()
    except Exception as error:  # noqa: BLE001  memory copy still serves; retried at the next save
        print(f"Bluff: couldn't save NBA cache: {error}")
        return 0
    with _lock:
        for key in keys:
            _dirty.pop(key, None)
        _deleted.difference_update(gone)
        persist["saved"] += len(encoded)
        persist["saved_bytes"] += sum(len(t) for _, t, _ in encoded)
        persist["flushes"] += 1
    return len(encoded)


def load_from_db(session_factory):
    """Start warm: read the small, always-needed saved entries; note the rest for reading on demand."""

    global _session_factory
    _session_factory = _session_factory or session_factory
    lazy = or_(*[NbaCacheEntry.key.like(p + "%") for p in LAZY_PREFIXES])
    loaded, index, plain, size = {}, {}, [], 0
    with session_factory() as db:
        for key, fetched in db.execute(select(NbaCacheEntry.key, NbaCacheEntry.fetched_at).where(lazy)).all():
            index[key] = fetched.replace(tzinfo=timezone.utc).timestamp()
        for key, text, fetched in db.execute(select(NbaCacheEntry.key, NbaCacheEntry.data, NbaCacheEntry.fetched_at)
                                             .where(~lazy)).all():
            try:
                loaded[key] = {"data": decode(text), "at": fetched.replace(tzinfo=timezone.utc).timestamp()}
            except (ValueError, TypeError, zlib.error):
                continue
            size += len(text)
            if not text.startswith("z1:"):
                plain.append(key)
    now = time.time()
    with _lock:
        for key, at in index.items():
            if key not in _store:
                _index[key] = at
        for key, entry in loaded.items():
            _store.setdefault(key, entry)
        for key in plain:
            _dirty.setdefault(key, now)       # saved again compressed at the next save (no extra reads)
        persist["loaded"] += len(loaded)
        persist["loaded_bytes"] += size
    return len(loaded) + len(index)


def persistence_stats():
    with _lock:
        return {**persist, "in_memory": len(_store), "on_demand": len(_index), "unsaved": len(_dirty),
                "oldest_unsaved_s": int(time.time() - min(_dirty.values())) if _dirty else 0}


def reset():
    """For tests."""
    with _lock:
        _store.clear()
        _index.clear()
        _dirty.clear()
        _deleted.clear()
    _priority.clear()
    _standouts_seen.clear()
    _top_cache.update(at=0.0, data=None)
    _backoff.clear()
    _wanted.clear()
    stats.update(requests=0, errors=0)


# =========================================================
# Fetching (background only)
# =========================================================

def _get(url, params=None):
    stats["requests"] += 1
    response = requests.get(url, headers=HEADERS, params=params, timeout=20)
    response.raise_for_status()
    return response.json()


def teams():
    return get("teams") or []


def team_by_abbr(abbr):
    abbr = normalize_abbreviation(str(abbr or "").upper())
    return next((t for t in teams() if t["abbr"] == abbr), None)


def current_season():
    meta = get("league:current") or {}
    return meta.get("season")


def job_teams():
    put("teams", parse.parse_teams(_get(f"{SITE}/teams")))


def job_league(season=None):
    params = {"region": "us", "lang": "en", "contentorigin": "espn", "isqualified": "false",
              "page": 1, "limit": 1000, "sort": "offensive.avgPoints:desc"}
    if season:
        params.update(season=season, seasontype=2)
    rows, year = parse.parse_league_players(_get(f"{WEB}/statistics/byathlete", params))
    year = year or season
    if not year:
        return
    put(f"league:{year}", {"season": year, "players": rows})
    if season is None:
        put("league:current", {"season": year})


def job_team_stats():
    data = _get(f"{WEB}/statistics/byteam", {"region": "us", "lang": "en", "contentorigin": "espn", "limit": 30})
    put("teamstats", parse.parse_team_stats(data))


def job_news():
    """Latest 100 NBA stories, merged into a two-week archive (so players get more than today's)."""

    ids = {t["id"]: t["abbr"] for t in teams()}
    fresh = parse.parse_news(_get(f"{SITE}/news", {"limit": 100}), ids)
    merged = {a["id"]: a for a in get("news") or []}
    merged.update({a["id"]: a for a in fresh})
    cutoff = (datetime.now(timezone.utc) - timedelta(days=NEWS_KEEP_DAYS)).isoformat()[:19]
    keep = [a for a in merged.values() if str(a.get("published") or "")[:19] >= cutoff]
    keep.sort(key=lambda a: a.get("published") or "", reverse=True)
    put("news", keep[:600])


def job_roster(team):
    put(f"roster:{team['abbr']}", parse.parse_roster(_get(f"{SITE}/teams/{team['id']}/roster")))


def job_schedule(team):
    put(f"schedule:{team['abbr']}", parse.parse_schedule(_get(f"{SITE}/teams/{team['id']}/schedule"), team["abbr"]))


def job_player(player_id):
    bio = parse.parse_bio(_get(f"{WEB}/athletes/{player_id}"))
    history = parse.parse_player_stats(_get(f"{WEB}/athletes/{player_id}/stats"))
    games = parse.parse_gamelog(_get(f"{WEB}/athletes/{player_id}/gamelog"))   # this season, every game
    put(f"player:{player_id}", {"bio": bio, "history": history, "games": games})


def game_header(summary):
    """Score, teams and status from an ESPN game summary."""

    try:
        competition = summary["header"]["competitions"][0]
    except (KeyError, IndexError, TypeError):
        return None
    teams_by_side = {}
    for c in competition.get("competitors") or []:
        team = c.get("team") or {}
        teams_by_side[c.get("homeAway")] = {
            "abbr": normalize_abbreviation(str(team.get("abbreviation") or "").upper()),
            "name": team.get("displayName") or team.get("name"),
            "score": parse._score(c.get("score")),
            "winner": c.get("winner"),
            "linescores": [int(parse._num(l.get("displayValue") if isinstance(l, dict) else l) or 0) for l in c.get("linescores") or []],
        }
    status = (competition.get("status") or {}).get("type") or {}
    return {"date": competition.get("date"), "state": status.get("state"), "completed": bool(status.get("completed")),
            "detail": status.get("shortDetail") or status.get("detail"), "period": (competition.get("status") or {}).get("period"),
            "home": teams_by_side.get("home") or {}, "away": teams_by_side.get("away") or {},
            "postseason": ((summary.get("header") or {}).get("season") or {}).get("type") == 3}


def compact_game(summary):
    """What Bluff keeps of a finished game for good: header, box score, play-by-play."""

    return {"header": game_header(summary), "box": game_views.box_score(summary),
            "plays": game_views.compact_plays(summary), "final": summary_is_final(summary)}


def job_game(game_id):
    archive_game(game_id, _get(f"{SITE}/summary", {"event": game_id}))


def job_awards(player_id):
    put(f"awards:{player_id}", parse.parse_awards(_get(f"{CORE}/athletes/{player_id}/awards", {"limit": 200})))


def job_gamelog(player_id, season):
    data = _get(f"{WEB}/athletes/{player_id}/gamelog", {"season": season})
    put(f"gamelog:{player_id}:{season}", parse.parse_gamelog(data))


def want(name):
    """Ask for an on-demand job (a game's box score, a player's awards, an old game log).
    It's fetched once in the background and kept; nothing is fetched while a page waits."""

    if name not in _wanted and get(name) is None:
        _wanted.append(name)


def _wanted_job(name):
    kind, _, rest = name.partition(":")
    if kind == "game":
        return lambda: job_game(rest)
    if kind == "awards":
        return lambda: job_awards(rest)
    if kind == "gamelog":
        player_id, _, season = rest.partition(":")
        return lambda: job_gamelog(player_id, int(season))
    return None


GAME_ARCHIVE_MAX = 300   # finished games kept (~90 KB each), oldest dropped first


def archive_game(game_id, summary):
    put(f"game:{game_id}", compact_game(summary))
    prune("game:", GAME_ARCHIVE_MAX)


def prune(prefix, keep):
    """Drop the oldest cached entries with this prefix beyond `keep` (memory now, database at the next save)."""

    with _lock:
        stamps = {k: v["at"] for k, v in _store.items() if k.startswith(prefix)}
        stamps.update({k: at for k, at in _index.items() if k.startswith(prefix)})
        keys = sorted(stamps, key=stamps.get)
        extra = keys[:-keep] if len(keys) > keep else []
        for key in extra:
            _store.pop(key, None)
            _index.pop(key, None)
            _dirty.pop(key, None)
            if _session_factory is not None:
                _deleted.add(key)


def known_player_ids():
    ids = []
    for team in teams():
        roster = get(f"roster:{team['abbr']}") or {}
        ids.extend(p["id"] for p in roster.get("players") or [])
    season = current_season()
    if season:
        for athlete_id in (get(f"league:{season}") or {}).get("players", {}):
            if athlete_id not in ids:
                ids.append(athlete_id)
    return ids


def _players_due_after_games():
    """Players whose game finished after their profile was last refreshed."""

    due = []
    for game in _providers["games"]():
        if str(game.get("status_state")) != "final":
            continue
        try:
            start = datetime.fromisoformat(str(game.get("scheduled_start")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        finished = start + 3 * 3600
        if time.time() < finished:
            continue
        for abbr in (game.get("home_abbreviation"), game.get("visitor_abbreviation")):
            for player in (get(f"roster:{abbr}") or {}).get("players") or []:
                when = age(f"player:{player['id']}")
                if when is not None and time.time() - when < finished:
                    due.append(player["id"])
    return due


def _candidates(now):
    """Jobs in priority order (most useful first)."""

    global _last_player_crawl

    def stale(key, every):
        a = age(key)
        return a is None or a > every

    if stale("teams", TEAMS_EVERY):
        yield ("teams", job_teams)
    if not teams():
        return
    if stale("league:current", LEAGUE_EVERY):
        yield ("league:current", job_league)
    if stale("teamstats", LEAGUE_EVERY):
        yield ("teamstats", job_team_stats)
    if stale("news", NEWS_EVERY):
        yield ("news", job_news)
    for team in sorted(teams(), key=lambda t: age(f"roster:{t['abbr']}") or 1e12, reverse=True):
        if stale(f"roster:{team['abbr']}", ROSTER_EVERY):
            yield (f"roster:{team['abbr']}", lambda t=team: job_roster(t))
    for team in sorted(teams(), key=lambda t: age(f"schedule:{t['abbr']}") or 1e12, reverse=True):
        if stale(f"schedule:{team['abbr']}", SCHEDULE_EVERY):
            yield (f"schedule:{team['abbr']}", lambda t=team: job_schedule(t))

    for player_id in list(_priority):
        if stale(f"player:{player_id}", 15 * 60):
            yield (f"player:{player_id}", lambda p=player_id: job_player(p))
        else:
            try:
                _priority.remove(player_id)
            except ValueError:
                pass

    for name in list(_wanted):
        if has(name) and not (name.startswith("awards:") and (age(name) or 0) > AWARDS_EVERY):
            try:
                _wanted.remove(name)
            except ValueError:
                pass
            continue
        run = _wanted_job(name)
        if run:
            yield (name, run)

    ids = known_player_ids()
    for player_id in ids:
        if not has(f"player:{player_id}"):
            yield (f"player:{player_id}", lambda p=player_id: job_player(p))

    if now - _last_player_crawl >= PLAYER_STALE_PACE:
        due = _players_due_after_games()
        due += [p for p in sorted(ids, key=lambda p: age(f"player:{p}") or 1e12, reverse=True)
                if stale(f"player:{p}", PLAYER_EVERY)][:3]
        for player_id in due:
            yield (f"player:{player_id}", lambda p=player_id: job_player(p))

    season = current_season()
    if season:
        for year in needed_seasons():
            if year != season and not has(f"league:{year}"):
                yield (f"league:{year}", lambda y=year: job_league(y))


def next_job(now=None):
    """The single most useful fetch to do now, or None. Recently failed jobs wait 10 minutes."""

    now = now or time.time()
    for name, run in _candidates(now):
        if _backoff.get(name, 0) > now:
            continue
        return name, run
    return None


def needed_seasons():
    season = current_season() or 0
    years = set()
    for key in list(_store):
        if key.startswith("player:"):
            for row in ((get(key) or {}).get("history") or {}).get("seasons") or []:
                if row.get("year") and season - PAST_SEASONS <= row["year"] < season:
                    years.add(row["year"])
    return sorted(years, reverse=True)


ON_DEMAND = ("game:", "awards:", "gamelog:")
ON_DEMAND_PER_TICK = 3   # someone is waiting on these (a comparison, a box score), so up to 3 per tick


def tick():
    """Run one background fetch (up to three when people are waiting on on-demand data)."""

    name = _tick_once()
    runs = 1
    while name and name.startswith(ON_DEMAND) and runs < ON_DEMAND_PER_TICK:
        job = next_job()
        if job is None or not job[0].startswith(ON_DEMAND):
            break
        name = _tick_once()
        runs += 1
    return name


def _tick_once():
    job = next_job()
    if job is None:
        return None
    global _last_player_crawl
    name, run = job
    if name.startswith("player:") and has(name):
        _last_player_crawl = time.time()   # routine refreshes are paced
    try:
        run()
        _backoff.pop(name, None)
        try:
            _wanted.remove(name)
        except ValueError:
            pass
        if name.startswith("player:"):
            try:
                _priority.remove(name.split(":", 1)[1])
            except ValueError:
                pass
    except Exception as error:  # noqa: BLE001  keep the cached copy and move on
        stats["errors"] += 1
        _backoff[name] = time.time() + 600
        print(f"Bluff: NBA data job {name} failed: {error}")
    return name


def request_player(player_id):
    """A profile was opened before its data arrived: fetch it next (no extra requests overall)."""

    if player_id not in _priority:
        _priority.append(player_id)


# =========================================================
# Derived data
# =========================================================

def standings_row(abbr):
    for row in _providers["standings"]() or []:
        team = row.get("team") or {}
        if normalize_abbreviation(team.get("abbreviation")) == abbr:
            return row
    return None


def division_from(standing):
    match = re.search(r"in (?:the )?([A-Za-z]+) Division", str(standing or ""))
    return match.group(1) if match else None


def positions_by_player():
    result = {}
    for _abbr, chart in (_providers["depth_charts"]() or {}).items():
        result.update(parse.parse_depth_positions(chart))
    return result


def roster_entry(player_id):
    for team in teams():
        for player in (get(f"roster:{team['abbr']}") or {}).get("players") or []:
            if player["id"] == player_id:
                return player, team
    return None, None


def league_row(player_id, season=None):
    season = season or current_season()
    return ((get(f"league:{season}") or {}).get("players") or {}).get(player_id)


def season_ranks(season):
    table = (get(f"league:{season}") or {}).get("players") or {}
    key = f"ranks:{season}:{stamp(f'league:{season}')}"
    cached = get(key)
    if cached is None and table:
        cached = nba_rankings.rank_table(table)
        with _lock:
            for old in [k for k in _store if k.startswith(f"ranks:{season}:")]:
                _store.pop(old, None)
            _store[key] = {"data": cached, "at": time.time()}
    return cached or {}


def career_ranks():
    """Active players' career averages, ranked, once most of the league is cached."""

    ids = known_player_ids()
    careers = {}
    for player_id in ids:
        career = ((get(f"player:{player_id}") or {}).get("history") or {}).get("career")
        if career:
            careers[player_id] = career
    coverage = len(careers) / len(ids) if ids else 0
    if coverage < 0.9:
        return {}, coverage
    signature = f"career-ranks:{len(careers)}:{int(time.time() // 3600)}"
    cached = get(signature)
    if cached is None:
        cached = nba_rankings.rank_careers(careers)
        with _lock:
            for old in [k for k in _store if k.startswith("career-ranks:")]:
                _store.pop(old, None)
            _store[signature] = {"data": cached, "at": time.time()}
    return cached, coverage


def team_table():
    """Every team's stats with league ranks, computed once per team-stats refresh."""

    key = f"teamtable:{stamp('teamstats')}"
    cached = get(key)
    if cached is None:
        cached = nba_teamstats.league_table(get("teamstats") or {})
        with _lock:
            for old in [k for k in _store if k.startswith("teamtable:")]:
                _store.pop(old, None)
            _store[key] = {"data": cached, "at": time.time()}
    return cached


def team_schedule(abbr):
    """The whole season for one team, merged with the live 7-second game cache."""

    schedule = (get(f"schedule:{abbr}") or {}).get("events") or []
    live = {}
    for game in _providers["games"]():
        if abbr in (game.get("home_abbreviation"), game.get("visitor_abbreviation")):
            live[str(game["id"])] = game
    events = []
    for event in schedule:
        game = live.get(event["id"])
        merged = dict(event)
        if game:
            state = {"in_progress": "in", "final": "post", "scheduled": "pre"}.get(game.get("status_state"), event["state"])
            merged.update(home_score=game.get("home_team_score"), away_score=game.get("visitor_team_score"),
                          state=state, period=game.get("period"), clock=game.get("time"), special=game.get("special"),
                          completed=state == "post" or event.get("completed"))
        mine = merged.get("home_score") if merged.get("at_home") else merged.get("away_score")
        theirs = merged.get("away_score") if merged.get("at_home") else merged.get("home_score")
        if merged.get("state") == "post" and merged.get("completed") and mine is not None and theirs is not None:
            merged["won"] = mine > theirs
            merged["result"] = "W" if mine > theirs else "L"
        else:
            merged["result"] = None
        merged["winner"] = (merged["home"] if (merged.get("home_score") or 0) > (merged.get("away_score") or 0) else merged["away"]) \
            if merged["result"] else None
        events.append(merged)
    return events


def team_card(team):
    roster = get(f"roster:{team['abbr']}") or {}
    standing = standings_row(team["abbr"]) or {}
    return {
        **team,
        "conference": standing.get("conference"),
        "conference_rank": standing.get("conference_rank"),
        "wins": standing.get("wins"),
        "losses": standing.get("losses"),
        "record": roster.get("record") or (f"{standing['wins']}-{standing['losses']}" if standing.get("wins") is not None else None),
        "division": division_from(roster.get("standing")),
        "standing": roster.get("standing"),
    }


def compact_player(player, team=None, positions=None):
    row = league_row(player["id"]) or {}
    return {
        "id": player["id"],
        "name": player["name"],
        "jersey": player.get("jersey"),
        "positions": positions or ([player["position"]] if player.get("position") else []),
        "team": team["abbr"] if team else player.get("team"),
        "age": player.get("age"),
        "height": player.get("height"),
        "weight": player.get("weight"),
        "college": player.get("college"),
        "experience": player.get("experience"),
        "year": parse.season_year(None, player.get("experience")),
        "injury": player.get("injury"),
        "season": {k: row.get(k) for k in ("gp", "min", "pts", "reb", "ast", "stl", "blk", "fg_pct", "fg3_pct", "ft_pct", "ts_pct")} if row else None,
    }


# =========================================================
# Standout performances (from final box scores already cached)
# =========================================================

def _n(value):
    try:
        return float(str(value).split("-")[0]) if value not in (None, "", "--") else None
    except ValueError:
        return None


def judge(stats):
    """(score, headline) for a box-score line, or None if it isn't remarkable."""

    pts, reb, ast = _n(stats.get("PTS")) or 0, _n(stats.get("REB")) or 0, _n(stats.get("AST")) or 0
    stl, blk = _n(stats.get("STL")) or 0, _n(stats.get("BLK")) or 0
    fg = str(stats.get("FG") or "")
    ft = str(stats.get("FT") or "")
    three = str(stats.get("3PT") or "")
    try:
        fgm, fga = (int(x) for x in fg.split("-"))
        ftm, fta = (int(x) for x in ft.split("-"))
    except ValueError:
        fgm = fga = ftm = fta = 0
    try:
        tpm = int(three.split("-")[0])
    except ValueError:
        tpm = 0
    ts = pts / (2 * (fga + 0.44 * fta)) if (fga + fta) else 0
    doubles = sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10)

    options = []
    if pts >= 40:
        options.append((pts / 40, f"{int(pts)}-point night"))
    if pts >= 30 and fga >= 12 and ts >= 0.70:
        options.append((pts / 40 + ts, f"{int(pts)} points on {fgm}-{fga} shooting"))
    if reb >= 18:
        options.append((reb / 18, f"{int(reb)} rebounds"))
    if ast >= 14:
        options.append((ast / 14, f"{int(ast)} assists"))
    if doubles >= 3:
        options.append((1.2 + (pts + reb + ast) / 100, "Triple-double"))
    if stl >= 6:
        options.append((stl / 6, f"{int(stl)} steals"))
    if blk >= 6:
        options.append((blk / 6, f"{int(blk)} blocks"))
    if tpm >= 9:
        options.append((tpm / 9, f"{tpm} threes"))
    if not options:
        return None
    score, headline = max(options)
    return int(score * 1000), headline


def statline(stats):
    """'40 PTS, 12 REB, 97% TS' / '8 BLK, 14 REB' / '15 AST, 0 TO': the numbers that made the night."""

    pts, reb, ast = _n(stats.get("PTS")) or 0, _n(stats.get("REB")) or 0, _n(stats.get("AST")) or 0
    stl, blk, to = _n(stats.get("STL")) or 0, _n(stats.get("BLK")) or 0, _n(stats.get("TO"))
    try:
        fgm, fga = (int(x) for x in str(stats.get("FG") or "").split("-"))
        ftm, fta = (int(x) for x in str(stats.get("FT") or "").split("-"))
    except ValueError:
        fga = fta = 0
    tpm = _n(stats.get("3PT")) or 0
    ts = pts / (2 * (fga + 0.44 * fta)) if (fga + fta) else None
    items = []   # (importance, text)
    if pts:
        items.append((pts / 30, f"{int(pts)} PTS"))
    if reb >= 8:
        items.append((reb / 12, f"{int(reb)} REB"))
    if ast >= 6:
        items.append((ast / 10, f"{int(ast)} AST"))
    if stl >= 3:
        items.append((stl / 4, f"{int(stl)} STL"))
    if blk >= 3:
        items.append((blk / 4, f"{int(blk)} BLK"))
    if tpm >= 6:
        items.append((tpm / 7, f"{int(tpm)} 3PM"))
    if ts is not None and pts >= 20 and fga >= 10 and ts >= 0.62:
        items.append((ts * 1.2, f"{round(ts * 100)}% TS"))
    if to == 0 and ast >= 8:
        items.append((0.9, "0 TO"))
    items.sort(key=lambda item: -item[0])
    return ", ".join(text for _score, text in items[:4])


# =========================================================
# Today's Top Players (Stats hub): the 3 best lines of the current NBA day
# =========================================================
#
# Score = Hollinger's Game Score, a published all-around measure that rewards production and punishes
# inefficiency on the same scale as points:
#     PTS + 0.4*FGM - 0.7*FGA - 0.4*(FTA-FTM) + 0.7*OREB + 0.3*DREB + STL + 0.7*AST + 0.7*BLK - 0.4*PF - TO
# Missed shots and turnovers cost points, so 30 on 11-15 outranks 30 on 10-25; steals and blocks count as
# much as points or assists, so a defensive night can rank. On top of it, small bonuses for rare all-around
# or specialist feats that Game Score undervalues (triple-double, 7+ stocks, 7+ threes at 45%+), each capped.
# Live games count with their current numbers (the card says Live), so the list moves as games progress.
# Only the current NBA day's games: tip-off date in US Eastern time, rolling over at 6 a.m. ET so last
# night's late games still count after midnight. Data: the box scores Bluff already keeps in memory for the
# scoreboard (live ones refresh every 7 seconds); no extra ESPN requests and no database queries.

TOP_ROLLOVER_HOURS = 6


def _made_att(value):
    try:
        made, att = (int(x) for x in str(value or "").split("-"))
        return made, att
    except ValueError:
        return 0, 0


def impact(stats):
    """{"score", "game_score", "bonus", ...} for one box-score line."""

    n = lambda k: _n(stats.get(k)) or 0   # noqa: E731
    pts, ast, stl, blk, to, pf = n("PTS"), n("AST"), n("STL"), n("BLK"), n("TO"), n("PF")
    oreb, dreb, reb = n("OREB"), n("DREB"), n("REB")
    if not (oreb or dreb) and reb:
        dreb = reb                         # no split in the data: count all as defensive (the smaller weight)
    fgm, fga = _made_att(stats.get("FG"))
    ftm, fta = _made_att(stats.get("FT"))
    tpm, tpa = _made_att(stats.get("3PT"))
    gmsc = pts + 0.4 * fgm - 0.7 * fga - 0.4 * (fta - ftm) + 0.7 * oreb + 0.3 * dreb + stl + 0.7 * ast + 0.7 * blk - 0.4 * pf - to
    tens = sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10)
    bonus = 0.0
    if tens >= 3:
        bonus += 3 + (tens - 3) * 3                     # triple-double (quadruple: more)
    stocks = stl + blk
    if stocks >= 7:
        bonus += min(4.5, (stocks - 6) * 1.5)
    if tpm >= 7 and tpa and tpm / tpa >= 0.45:
        bonus += min(3, tpm - 6)
    ts = pts / (2 * (fga + 0.44 * fta)) if (fga + fta) else None
    return {"score": round(gmsc + bonus, 1), "game_score": round(gmsc, 1), "bonus": round(bonus, 1),
            "ts": round(ts, 3) if ts is not None else None, "fgm": fgm, "fga": fga, "tpm": tpm, "tens": tens}


def headline_for(stats):
    """The one phrase that sums the night up (Standout wording when it qualifies)."""

    verdict = judge(stats)
    if verdict:
        return verdict[1]
    n = lambda k: int(_n(stats.get(k)) or 0)   # noqa: E731
    pts, reb, ast, stl, blk = n("PTS"), n("REB"), n("AST"), n("STL"), n("BLK")
    fgm, fga = _made_att(stats.get("FG"))
    ftm, fta = _made_att(stats.get("FT"))
    ts = pts / (2 * (fga + 0.44 * fta)) if (fga + fta) else 0
    if stl + blk >= 6:
        return f"{stl} steals, {blk} blocks"
    if pts >= 20 and fga and ts >= 0.65:
        return f"{pts} points on {fgm}-{fga} shooting"
    doubles = [(v, w) for v, w in ((pts, "points"), (reb, "rebounds"), (ast, "assists")) if v >= 10]
    if len(doubles) >= 2:
        return ", ".join(f"{v} {w}" for v, w in doubles[:2])
    return f"{pts} points"


def nba_day(now=None):
    from zoneinfo import ZoneInfo
    now = now or datetime.now(timezone.utc)
    return (now.astimezone(ZoneInfo("America/New_York")) - timedelta(hours=TOP_ROLLOVER_HOURS)).date()


def _game_day(game):
    from zoneinfo import ZoneInfo
    try:
        start = datetime.fromisoformat(str(game.get("scheduled_start")).replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return start.astimezone(ZoneInfo("America/New_York")).date()


def top_players(n=3, now=None, summary_for=None):
    summary_for = summary_for or get_cached_espn_summary
    day = nba_day(now)
    games = [g for g in _providers["games"]() if _game_day(g) == day]
    started = [g for g in games if str(g.get("status_state")) in ("in_progress", "final")]
    best = {}
    for game in started:
        summary = summary_for(str(game.get("id")))
        if not summary:
            continue
        state = str(game.get("status_state"))
        for team in game_views.box_score(summary):
            other = game.get("visitor_abbreviation") if team["team"] == game.get("home_abbreviation") else game.get("home_abbreviation")
            for player in team["players"]:
                if player.get("dnp") or not player.get("id"):
                    continue
                stats = player["stats"]
                if not (_n(stats.get("MIN")) or 0) and not (_n(stats.get("PTS")) or 0):
                    continue
                rank = impact(stats)
                pid = str(player["id"])
                if pid in best and best[pid]["impact"]["score"] >= rank["score"]:
                    continue
                best[pid] = {
                    "player_id": pid, "name": player.get("name"), "team": team["team"] or "", "opponent": other or "",
                    "game_id": str(game.get("id")), "date": day.isoformat(), "live": state == "in_progress",
                    "clock": f"Q{game.get('period')} {game.get('time') or ''}".strip() if state == "in_progress" else "Final",
                    "headline": headline_for(stats), "statline": statline(stats), "impact": rank,
                }
    ranked = sorted(best.values(), key=lambda r: (-r["impact"]["score"], -r["impact"]["game_score"], r["name"] or ""))
    return {"date": day.isoformat(), "games_today": len(games), "games_started": len(started),
            "games_final": sum(1 for g in games if str(g.get("status_state")) == "final"),
            "players": ranked[:n]}


def scan_standouts(session_factory, summary_for=None):
    summary_for = summary_for or get_cached_espn_summary
    found = 0
    for game in _providers["games"]():
        game_id = str(game.get("id"))
        if str(game.get("status_state")) != "final" or game_id in _standouts_seen:
            continue
        summary = summary_for(game_id)
        if not summary or not summary_is_final(summary):
            continue
        _standouts_seen.add(game_id)
        rows = []
        for team in game_views.box_score(summary):
            other = game.get("visitor_abbreviation") if team["team"] == game.get("home_abbreviation") else game.get("home_abbreviation")
            for player in team["players"]:
                if player["dnp"]:
                    continue
                verdict = judge(player["stats"])
                if verdict:
                    rows.append(StandoutPerformance(
                        espn_game_id=game_id, athlete_id=player["id"], name=player["name"][:80],
                        team=team["team"] or "", opponent=other or "", game_date=str(game.get("date") or "")[:10],
                        headline=verdict[1][:120], statline=statline(player["stats"])[:160], score=verdict[0],
                    ))
        if not rows:
            continue
        if not has(f"game:{game_id}"):
            archive_game(game_id, summary)   # standout cards open this game's box score later
        with session_factory() as db:
            for row in rows:
                db.add(row)
                try:
                    db.commit()
                    found += 1
                except IntegrityError:
                    db.rollback()   # already recorded: no duplicates
    return found


# =========================================================
# Live: from the existing 7-second game cache
# =========================================================

def live_for(player_id, team_abbr):
    for game in _providers["games"]():
        if str(game.get("status_state")) != "in_progress":
            continue
        if team_abbr not in (game.get("home_abbreviation"), game.get("visitor_abbreviation")):
            continue
        summary = get_cached_espn_summary(str(game["id"]))
        header = {
            "game_id": str(game["id"]), "home": game.get("home_abbreviation"), "away": game.get("visitor_abbreviation"),
            "home_score": game.get("home_team_score"), "away_score": game.get("visitor_team_score"),
            "period": game.get("period"), "clock": game.get("time"),
        }
        if not summary:
            return {**header, "state": "no_data", "stats": None, "plays": []}
        line = None
        for team in game_views.box_score(summary):
            for player in team["players"]:
                if player["id"] == player_id:
                    line = player
        plays = [p for p in game_views.compact_plays(summary) if player_id in (p.get("athletes") or [])]
        minutes = _n((line or {}).get("stats", {}).get("MIN")) if line else None
        if line and not line["dnp"] and (minutes or any(_n(v) for k, v in line["stats"].items() if k != "MIN")):
            state = "playing"
        elif line and line["dnp"]:
            state = "dnp"
        else:
            state = "bench"
        return {**header, "state": state, "stats": line["stats"] if line else None,
                "dnp_reason": line.get("reason") if line else None,
                "plays": list(reversed(plays))[:80]}
    return None


# =========================================================
# API
# =========================================================

def _optional_user(authorization, db):
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    session = db.get(AuthSession, hash_token(authorization[7:].strip()))
    if session is None or session.expires_at <= utcnow():
        return None
    return db.get(User, session.user_id)


@router.get("/nba/status")
def status():
    return {
        "provider_requests": stats["requests"], "errors": stats["errors"],
        "teams": len(teams()), "season": current_season(),
        "players_cached": sum(1 for k in list(_store) + list(_index) if k.startswith("player:")),
        "players_known": len(known_player_ids()),
        "updated": {k: updated_at(k) for k in ("teams", "league:current", "teamstats", "news")},
    }


@router.get("/nba/teams")
def list_teams():
    cards = [team_card(t) for t in teams()]
    return {"teams": cards, "updated": updated_at("teams")}


@router.get("/nba/teams/{abbr}")
def team_page(abbr: str):
    team = team_by_abbr(abbr)
    if team is None:
        raise HTTPException(status_code=404, detail="That team isn't in Bluff's NBA list.")
    card = team_card(team)
    roster = get(f"roster:{team['abbr']}") or {}
    positions = positions_by_player()
    players = [compact_player(p, team, positions.get(p["id"])) for p in roster.get("players") or []]
    players.sort(key=lambda p: -((p["season"] or {}).get("min") or 0))

    def leader(stat):
        pool = [p for p in players if p["season"] and (p["season"].get("gp") or 0) >= 3 and p["season"].get(stat) is not None]
        if not pool:
            return None
        best = max(pool, key=lambda p: p["season"][stat])
        return {"id": best["id"], "name": best["name"], "value": best["season"][stat]}

    recent, upcoming = [], []
    for merged in team_schedule(team["abbr"]):
        if merged["state"] == "post" and merged.get("completed", True):
            recent.append(merged)
        else:
            upcoming.append(merged)
    news = [a for a in get("news") or [] if team["abbr"] in a.get("teams", [])][:6]
    return {
        "team": card,
        "roster": players,
        "leaders": {"pts": leader("pts"), "reb": leader("reb"), "ast": leader("ast")},
        "recent": recent[-5:][::-1],
        "upcoming": upcoming[:5],
        "team_stats": nba_teamstats.as_list(team_table().get(team["abbr"])),
        "team_stats_note": "Advanced stats marked ✱ are calculated by Bluff from ESPN season totals with the standard formulas; "
                           "the NBA's official ratings use tracked possessions, so they can differ slightly.",
        "schedule_total": len(recent) + len(upcoming),
        "news": news,
        "coach": roster.get("coach"),
        "updated": {"roster": updated_at(f"roster:{team['abbr']}"), "schedule": updated_at(f"schedule:{team['abbr']}"),
                    "team_stats": updated_at("teamstats"), "news": updated_at("news")},
    }


@router.get("/nba/teams/{abbr}/schedule")
def full_schedule(abbr: str):
    team = team_by_abbr(abbr)
    if team is None:
        raise HTTPException(status_code=404, detail="That team isn't in Bluff's NBA list.")
    events = team_schedule(team["abbr"])
    wins = sum(1 for e in events if e["result"] == "W")
    losses = sum(1 for e in events if e["result"] == "L")
    return {"team": team_card(team), "events": events, "wins": wins, "losses": losses,
            "updated": updated_at(f"schedule:{team['abbr']}")}


def game_data_for(game_id):
    """A game's header, box score and plays: live from the 7-second cache, or Bluff's archive.
    None while an old game is still being fetched in the background."""

    game_id = str(game_id)
    summary = get_cached_espn_summary(game_id)
    if summary:
        return compact_game(summary)
    archived = get(f"game:{game_id}")
    if archived:
        return archived
    want(f"game:{game_id}")
    return None


def _ranks_or_none(ranks):
    """Every league rank the player qualifies for (trophies are drawn for the top 3 only)."""
    return {k: v for k, v in (ranks or {}).items() if v} or None


@router.get("/nba/players/{player_id}")
def player_page(player_id: str):
    player_id = str(player_id)
    if not player_id.isdigit():
        raise HTTPException(status_code=404, detail="Player not found.")
    entry, team = roster_entry(player_id)
    cached = get(f"player:{player_id}")
    league = league_row(player_id)
    if entry is None and cached is None and league is None:
        raise HTTPException(status_code=404, detail="That player isn't on a current NBA roster.")
    if cached is None:
        request_player(player_id)
    bio = (cached or {}).get("bio") or {}
    history = (cached or {}).get("history") or {"seasons": [], "career": None}
    games = (cached or {}).get("games") or []
    if team is None and (bio.get("team") or (league or {}).get("team")):
        team = team_by_abbr(bio.get("team") or league.get("team"))
    positions = positions_by_player().get(player_id)
    base = entry or {}

    season = current_season()
    season_rows = [s for s in history["seasons"] if s.get("year") == season]
    current_stats = dict(league or {})
    if season_rows:
        current_stats.update({k: v for k, v in season_rows[-1]["stats"].items() if v is not None})
    current = {"label": next((s["label"] for s in season_rows), None) or (f"{season - 1}-{str(season)[2:]}" if season else "Current season"),
               "year": season, "stats": current_stats or None,
               "ranks": _ranks_or_none(season_ranks(season).get(player_id)) if season else None,
               "team": team["abbr"] if team else None}

    seasons = []
    for row in history["seasons"]:
        table_ready = get(f"league:{row['year']}") is not None
        seasons.append({**row, "ranks": _ranks_or_none(season_ranks(row["year"]).get(player_id)) if table_ready else None,
                        "ranks_ready": table_ready})
    careers, coverage = career_ranks()
    last5 = games[:5]
    want(f"awards:{player_id}")
    full_name = (bio.get("name") or base.get("name") or "").lower()
    news = [a for a in get("news") or []
            if player_id in (a.get("athletes") or []) or (full_name and full_name in str(a.get("headline") or "").lower())][:6]
    last_game = games[0] if games else None
    if last_game and last_game.get("event_id"):
        if get_cached_espn_summary(last_game["event_id"]) is None:
            want(f"game:{last_game['event_id']}")
    return {
        "id": player_id,
        "name": bio.get("name") or base.get("name") or (league or {}).get("name"),
        "first": bio.get("first") or base.get("first"),
        "last": bio.get("last") or base.get("last"),
        "jersey": base.get("jersey") or bio.get("jersey"),
        "positions": positions or ([base["position"]] if base.get("position") else ([bio["position"]] if bio.get("position") else [])),
        "positions_from_depth_chart": bool(positions),
        "headshot": base.get("headshot") or bio.get("headshot") or f"https://a.espncdn.com/i/headshots/nba/players/full/{player_id}.png",
        "team": team_card(team) if team else None,
        "bio": {**{k: (bio.get(k) or base.get(k)) for k in ("height", "weight", "age", "dob", "birthplace", "college", "college_id")},
                "experience": parse.season_year(bio.get("experience"), base.get("experience"))},
        "birth": parse.birth_for(bio.get("name") or base.get("name"), bio.get("birth") or parse.birth_info(bio.get("birthplace"))),
        "college_logo": college_logo(bio.get("college_id") or base.get("college_id")),
        "news": news,
        "news_updated": updated_at("news"),
        "awards": get(f"awards:{player_id}"),
        "last_game": last_game,
        "draft": bio.get("draft"),
        "draft_listed": bio.get("draft_listed"),
        "injury": base.get("injury"),
        "views": {
            "current": current,
            "seasons": seasons,
            "career": {"stats": history.get("career"),
                       "ranks": _ranks_or_none(careers.get(player_id)) if careers else None,
                       "ranks_ready": bool(careers), "coverage": round(coverage, 2)},
            "last5": {"stats": parse.average_games(last5), "games": last5},
            "last10": {"stats": parse.average_games(games[:10]), "games": games[:10]},
            # The "Last" filter: the player's most recent 2 to 20 games (as many as his game log has),
            # averaged the same way as Last 5 / Last 10, so Last 5 here is exactly the old Last 5.
            "last": {"min": 2, "max": min(20, len(games)), "default": 5, "games": games[:20],
                     "by_count": {str(n): parse.average_games(games[:n]) for n in range(2, min(20, len(games)) + 1)}},
        },
        "profile_ready": cached is not None and not (cached or {}).get("error"),
        "updated": {"profile": updated_at(f"player:{player_id}"), "league": updated_at(f"league:{season}") if season else None},
        "live": live_for(player_id, team["abbr"]) if team else None,
    }


def college_logo(college_id):
    """ESPN hosts NCAA logos by college id; the page shows the school name if it doesn't load."""
    return f"https://a.espncdn.com/i/teamlogos/ncaa/500/{college_id}.png" if college_id and str(college_id).isdigit() else None


@router.get("/nba/players/{player_id}/games/{game_id}")
def player_game(player_id: str, game_id: str):
    """One game for one player: the full box score plus every play the player was in."""

    if not str(player_id).isdigit() or not str(game_id).isdigit():
        raise HTTPException(status_code=404, detail="Game not found.")
    data = game_data_for(game_id)
    if data is None:
        return {"pending": True, "game_id": str(game_id)}
    line, side = None, None
    for team in data.get("box") or []:
        for player in team.get("players") or []:
            if str(player.get("id")) == str(player_id):
                line, side = player, team.get("team")
    plays = [p for p in data.get("plays") or [] if str(player_id) in [str(a) for a in p.get("athletes") or []]]
    header = dict(data.get("header") or {})
    for game in _providers["games"]():
        if str(game.get("id")) == str(game_id):   # the 7-second game cache has the freshest score and clock
            state = {"in_progress": "in", "final": "post", "scheduled": "pre"}.get(game.get("status_state"), header.get("state"))
            header.update(state=state, date=header.get("date") or game.get("scheduled_start"), period=game.get("period"),
                          detail=game.get("time") if state == "in" else header.get("detail"),
                          home={**(header.get("home") or {}), "abbr": game.get("home_abbreviation"), "score": game.get("home_team_score")},
                          away={**(header.get("away") or {}), "abbr": game.get("visitor_abbreviation"), "score": game.get("visitor_team_score")})
    return {"pending": False, "game_id": str(game_id), "header": header, "box": data.get("box"),
            "line": line, "team": side, "plays": plays, "final": data.get("final")}


@router.get("/nba/players/{player_id}/live")
def player_live(player_id: str):
    entry, team = roster_entry(str(player_id))
    if team is None:
        league = league_row(str(player_id)) or {}
        team = team_by_abbr(league.get("team"))
    return {"live": live_for(str(player_id), team["abbr"]) if team else None}


_top_cache = {"at": 0.0, "data": None}


@router.get("/nba/top-players")
def todays_top_players(response: Response):
    """Today's Top Players: computed from in-memory box scores (no database, no extra ESPN requests).
    Shared for 10 seconds (live box scores refresh every 7), so 250 people polling cost one computation."""
    response.headers["Cache-Control"] = "public, max-age=20"
    now = time.time()
    if _top_cache["data"] is None or now - _top_cache["at"] >= 10:
        _top_cache.update(at=now, data=top_players())
    return _top_cache["data"]


@router.get("/nba/standouts")
def standouts(db: Session = Depends(get_db), days: int = 3):
    since = (utcnow() - timedelta(days=max(1, min(days, 14)))).date().isoformat()
    rows = db.scalars(select(StandoutPerformance).where(StandoutPerformance.game_date >= since)
                      .order_by(StandoutPerformance.score.desc()).limit(3)).all()
    return {"standouts": [{
        "id": r.id, "game_id": r.espn_game_id, "player_id": r.athlete_id, "name": r.name, "team": r.team,
        "opponent": r.opponent, "date": r.game_date, "headline": r.headline, "statline": r.statline,
    } for r in rows]}


@router.get("/nba/popular-players")
def popular_players(db: Session = Depends(get_db)):
    since = (utcnow() - timedelta(days=30)).date().isoformat()
    rows = db.execute(
        select(SearchClick.target_id, func.sum(SearchClick.count).label("n"))
        .where(SearchClick.kind == "player", SearchClick.day >= since)
        .group_by(SearchClick.target_id).order_by(func.sum(SearchClick.count).desc()).limit(3)
    ).all()
    chosen = [r[0] for r in rows if (r[1] or 0) >= 5]
    source = "searches" if len(chosen) == 3 else "default"
    if len(chosen) < 3:
        chosen += [p for p in DEFAULT_POPULAR if p not in chosen]
    result = []
    for player_id in chosen[:3]:
        entry, team = roster_entry(player_id)
        league = league_row(player_id) or {}
        result.append({
            "id": player_id, "name": (entry or {}).get("name") or league.get("name"),
            "team": team_card(team) if team else (team_card(team_by_abbr(league.get("team"))) if team_by_abbr(league.get("team")) else None),
            "positions": positions_by_player().get(player_id) or ([(entry or {}).get("position")] if (entry or {}).get("position") else []),
            "season": {k: league.get(k) for k in ("gp", "pts", "reb", "ast", "fg_pct", "ts_pct")} if league else None,
        })
    return {"players": [p for p in result if p["name"]], "source": source}


@router.get("/search/index")
def search_index(db: Session = Depends(get_db)):
    """
    Everything search needs, in one small response the browser caches.
    Player rows: [id, name, team, positions, popularity]. Popularity (0-100)
    blends Bluff searches in the last 30 days with scoring this season, so
    "Luka" finds Doncic before Garza.
    """

    since = (utcnow() - timedelta(days=30)).date().isoformat()
    clicks = dict(db.execute(
        select(SearchClick.target_id, func.sum(SearchClick.count))
        .where(SearchClick.kind == "player", SearchClick.day >= since).group_by(SearchClick.target_id)
    ).all())
    table = (get(f"league:{current_season()}") or {}).get("players") or {}

    def popularity(player_id):
        row = table.get(player_id) or {}
        scoring = min(1.0, (row.get("pts") or 0) / 30) * 60 + min(1.0, (row.get("min") or 0) / 36) * 15
        searched = min(25, (clicks.get(player_id) or 0) ** 0.5 * 5)
        bonus = 10 if player_id in DEFAULT_POPULAR else 0
        return int(min(100, scoring + searched + bonus))

    positions = positions_by_player()
    players = []
    seen = set()
    for team in teams():
        for player in (get(f"roster:{team['abbr']}") or {}).get("players") or []:
            if player["id"] in seen:
                continue
            seen.add(player["id"])
            pos = positions.get(player["id"]) or ([player["position"]] if player.get("position") else [])
            players.append([player["id"], player["name"], team["abbr"], "/".join(pos), popularity(player["id"])])
    team_rows = [[t["abbr"], t["name"], t["location"], t["nickname"], t["color"]] for t in teams()]
    stamp = max([age(f"roster:{t['abbr']}") or 0 for t in teams()] + [0])
    return {"version": f"{len(players)}-{int(time.time() - stamp) // 3600 if stamp else 0}-{int(time.time() // 21600)}",
            "teams": team_rows, "players": players}


class ClickBody(StrictModel):
    kind: str = Field(pattern="^(team|player)$")
    target_id: str = Field(min_length=1, max_length=20)


@router.post("/search/click", status_code=204)
def search_click(body: ClickBody, request: Request, db: Session = Depends(get_db)):
    enforce(request, "search-click", limit=60, window_seconds=600)
    if body.kind == "player" and not (roster_entry(body.target_id)[0] or league_row(body.target_id)):
        return None
    if body.kind == "team" and not team_by_abbr(body.target_id):
        return None
    day = utcnow().date().isoformat()
    row = db.scalar(select(SearchClick).where(SearchClick.kind == body.kind, SearchClick.target_id == body.target_id, SearchClick.day == day))
    if row is None:
        db.add(SearchClick(kind=body.kind, target_id=body.target_id, day=day, count=1))
    else:
        row.count += 1
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return None


# ---------- Following and nicknames ----------

class FollowBody(StrictModel):
    kind: str = Field(pattern="^(team|player)$")
    target_id: str = Field(min_length=1, max_length=20)
    on: bool


class NicknameBody(StrictModel):
    nickname: str = Field(min_length=1, max_length=80)


def _follows_payload(db, user):
    follows = db.scalars(select(Follow).where(Follow.user_id == user.id).order_by(Follow.created_at)).all()
    nicknames = {n.player_id: n.nickname for n in db.scalars(select(PlayerNickname).where(PlayerNickname.user_id == user.id)).all()}
    items = []
    for f in follows:
        meta = {"alerts": _alerts(f), "visits": f.visits or 0, "followed_at": iso(f.created_at),
                "last_visit_at": iso(f.last_visit_at)}
        if f.kind == "team":
            team = team_by_abbr(f.target_id)
            card = team_card(team) if team else {}
            items.append({"kind": "team", "id": f.target_id, "name": team["name"] if team else f.target_id,
                          "short": team["short"] if team else f.target_id, "record": card.get("record"),
                          "conference": card.get("conference"), "conference_rank": card.get("conference_rank"), **meta})
        else:
            entry, team = roster_entry(f.target_id)
            league = league_row(f.target_id) or {}
            items.append({"kind": "player", "id": f.target_id,
                          "name": (entry or {}).get("name") or league.get("name") or f.target_id,
                          "team": team["abbr"] if team else league.get("team"),
                          "position": (entry or {}).get("position"),
                          "line": {k: league.get(k) for k in ("pts", "reb", "ast")} if league else None,
                          "nickname": nicknames.get(f.target_id), **meta})
    return {"follows": items, "nicknames": nicknames,
            "alert_options": {"team": list(TEAM_ALERT_KEYS), "player": list(PLAYER_ALERT_KEYS)}}


TEAM_ALERT_KEYS = ("game_start", "quarter_scores", "final_scores", "team_news")
PLAYER_ALERT_KEYS = ("game_start", "impressive_statlines", "final_statlines", "injuries", "player_news")


def _alerts(follow):
    try:
        return [a for a in json.loads(follow.alerts or "[]") if isinstance(a, str)]
    except ValueError:
        return []


class AlertsBody(BaseModel):
    alerts: list[str] = Field(default_factory=list, max_length=10)


class VisitBody(BaseModel):
    kind: str = Field(pattern="^(team|player)$")
    target_id: str = Field(min_length=1, max_length=20)


def top_teams(db, user_id, limit=3):
    """The followed teams someone visits most (then the most recently followed)."""
    rows = db.scalars(select(Follow).where(Follow.user_id == user_id, Follow.kind == "team")).all()
    rows.sort(key=lambda f: (-(f.visits or 0), -(f.last_visit_at or f.created_at).timestamp(), -f.created_at.timestamp()))
    return rows[:limit], len(rows)


@router.put("/follows/{kind}/{target_id}/alerts")
def set_alerts(kind: str, target_id: str, body: AlertsBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Turn on only the updates someone picks for one followed team or player. Following alone sends nothing."""
    allowed = TEAM_ALERT_KEYS if kind == "team" else PLAYER_ALERT_KEYS if kind == "player" else ()
    target = target_id.upper() if kind == "team" else target_id
    row = db.scalar(select(Follow).where(Follow.user_id == user.id, Follow.kind == kind, Follow.target_id == target))
    if row is None:
        raise HTTPException(status_code=409, detail="Follow first, then choose alerts.")
    chosen = [a for a in dict.fromkeys(body.alerts) if a in allowed]
    row.alerts = json.dumps(chosen) if chosen else None
    db.commit()
    return _follows_payload(db, user)


@router.post("/follows/visit", status_code=204)
def visit(body: VisitBody, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Counts visits to a followed team's or player's page (for the Home page's Your Teams card)."""
    enforce(request, "follow-visit", limit=120, window_seconds=600, extra=user.id)
    target = body.target_id.upper() if body.kind == "team" else body.target_id
    db.execute(update(Follow).where(Follow.user_id == user.id, Follow.kind == body.kind, Follow.target_id == target)
               .values(visits=Follow.visits + 1, last_visit_at=utcnow()))
    db.commit()
    return Response(status_code=204)


@router.get("/follows/top-teams")
def my_top_teams(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows, total = top_teams(db, user.id)
    out = []
    for f in rows:
        team = team_by_abbr(f.target_id)
        if not team:
            continue
        card = team_card(team)
        last = nxt = None
        for game in team_schedule(team["abbr"]):
            done = game.get("state") == "post" and game.get("completed", True)
            if done:
                last = game
            elif nxt is None:
                nxt = game
        brief = lambda g: g and {k: g.get(k) for k in ("id", "date", "opponent", "at_home", "state", "detail",
                                                         "home_score", "away_score", "result", "period", "clock")}
        card["last_game"] = brief(last)
        card["next_game"] = brief(nxt)
        out.append(card)
    return {"teams": out, "total": total}


@router.get("/follows")
def my_follows(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _follows_payload(db, user)


@router.put("/follows")
def set_follow(body: FollowBody, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    enforce(request, "follow", limit=60, window_seconds=60, extra=user.id)
    target = body.target_id.upper() if body.kind == "team" else body.target_id
    if body.kind == "team":
        team = team_by_abbr(target)
        if team is None:
            raise HTTPException(status_code=404, detail="That team isn't in Bluff's NBA list.")
        target = team["abbr"]
    elif not (roster_entry(target)[0] or league_row(target) or get(f"player:{target}")):
        raise HTTPException(status_code=404, detail="Player not found.")
    existing = db.scalar(select(Follow).where(Follow.user_id == user.id, Follow.kind == body.kind, Follow.target_id == target))
    if body.on and existing is None:
        count = db.scalar(select(func.count()).select_from(Follow).where(Follow.user_id == user.id)) or 0
        if count >= 60:
            raise HTTPException(status_code=409, detail="You can follow up to 60 teams and players.")
        db.add(Follow(user_id=user.id, kind=body.kind, target_id=target))
    elif not body.on and existing is not None:
        db.delete(existing)
        if body.kind == "player":
            # The nickname belongs with the follow.
            nick = db.scalar(select(PlayerNickname).where(PlayerNickname.user_id == user.id, PlayerNickname.player_id == target))
            if nick is not None:
                db.delete(nick)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return _follows_payload(db, user)


@router.put("/nicknames/{player_id}")
def set_nickname(player_id: str, body: NicknameBody, request: Request, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    enforce(request, "nickname", limit=20, window_seconds=300, extra=user.id)
    if not db.scalar(select(Follow.id).where(Follow.user_id == user.id, Follow.kind == "player", Follow.target_id == player_id)):
        raise HTTPException(status_code=409, detail="Follow this player first, then give them a nickname.")
    try:
        nickname = moderation.clean(body.nickname)
    except moderation.NicknameError as error:
        raise HTTPException(status_code=422, detail=str(error))
    row = db.scalar(select(PlayerNickname).where(PlayerNickname.user_id == user.id, PlayerNickname.player_id == player_id))
    if row is None:
        db.add(PlayerNickname(user_id=user.id, player_id=player_id, nickname=nickname))
    else:
        row.nickname = nickname
        row.updated_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return _follows_payload(db, user)


@router.delete("/nicknames/{player_id}")
def clear_nickname(player_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    row = db.scalar(select(PlayerNickname).where(PlayerNickname.user_id == user.id, PlayerNickname.player_id == player_id))
    if row is not None:
        db.delete(row)
        db.commit()
    return _follows_payload(db, user)


__all__ = ["router", "configure", "tick", "load_from_db", "scan_standouts", "iso", "Header"]


@router.get("/nba/leaders")
def leaders(stat: str = "pts", position: str = "", healthy: bool = False, limit: int = 10):
    """League leaders for the Stats page filters (qualified players, current season)."""

    if stat not in nba_rankings.RANKED:
        raise HTTPException(status_code=422, detail="Unknown stat.")
    season = current_season()
    table = (get(f"league:{season}") or {}).get("players") or {}
    ranks = season_ranks(season) if season else {}
    positions = positions_by_player()
    injured = set()
    roster_pos = {}
    for team in teams():
        for player in (get(f"roster:{team['abbr']}") or {}).get("players") or []:
            roster_pos[player["id"]] = player.get("position")
            if (player.get("injury") or {}).get("status") in ("Out", "Day-To-Day", "Doubtful", "Questionable"):
                injured.add(player["id"])
    rows = []
    for athlete_id, rank in ranks.items():
        if stat not in rank:
            continue
        row = table.get(athlete_id) or {}
        pos = positions.get(athlete_id) or ([roster_pos[athlete_id]] if roster_pos.get(athlete_id) else [])
        if position:
            wanted = position.upper()
            groups = {"G": {"PG", "SG", "G"}, "F": {"SF", "PF", "F"}, "C": {"C"}}
            if not set(pos) & groups.get(wanted, {wanted}):
                continue
        if healthy and athlete_id in injured:
            continue
        rows.append({"id": athlete_id, "name": row.get("name"), "team": row.get("team"), "positions": pos,
                     "value": row.get(stat), "rank": rank[stat]["rank"], "gp": row.get("gp"),
                     "injured": athlete_id in injured})
    rows.sort(key=lambda r: (r["rank"], r["name"] or ""))
    return {"stat": stat, "season": season, "leaders": rows[:max(1, min(limit, 25))],
            "updated": updated_at(f"league:{season}") if season else None}
