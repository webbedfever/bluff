import asyncio
import os
import re
import threading
import time
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
from fastapi import FastAPI, HTTPException, Request, Response
from dotenv import load_dotenv
from contextlib import asynccontextmanager
from fastapi.middleware.cors import CORSMiddleware
from accounts import admin_user, router as accounts_router
from fastapi import Depends as _Depends
from account_jobs import account_jobs_loop
from db import SessionLocal, init_db
import game_data
import settlement
from groups import advance_due_drafts, router as groups_router
from predictions import router as predictions_router
import game_updates
import game_views
import follow_alerts
import headshots
import promos
import slips
from sportsroom import api as sportsroom_api, service as sportsroom_service
import social
import nba_compare
import nba_data
import user_settings
import db_quiet
import resource_usage
from espn_provider import (
    fetch_espn_games,
    fetch_espn_standings,
    get_cached_espn_summary,
    store_summary,
    summary_is_final,
    get_espn_summary_last_updated,
    get_summary_cache_status,
    extract_espn_plays,
    extract_espn_player_stats,
    normalize_abbreviation
)


load_dotenv()


# =========================================================
# Refresh Settings (in seconds)
# =========================================================

GAMES_REFRESH_SECONDS = 7
STANDINGS_REFRESH_SECONDS = 300
PLAYERS_REFRESH_SECONDS = 86400
LINEUPS_REFRESH_SECONDS = 900
PLAYER_PROPS_REFRESH_SECONDS = 900

# ESPN depth charts and injury reports
DEPTH_CHART_REFRESH_SECONDS = 5400       # 90 minutes
PREGAME_REFRESH_SECONDS = 300            # 5 minutes
PREGAME_REFRESH_WINDOW_MINUTES = 40

# Recent player minutes
PLAYER_MINUTES_CACHE_SECONDS = 86400     # 24 hours
PLAYER_MINUTES_RETRY_SECONDS = 900       # retry failed PropLine requests after 15 minutes
PROPLINE_MAX_WORKERS = 3                 # simultaneous PropLine game-log requests

# Groups rotations
ROTATION_RETRY_SECONDS = 300             # rebuild incomplete rotations after 5 minutes


# =========================================================
# API Credentials
# =========================================================

api_sports_key = os.getenv("API_SPORTS_KEY")
api_sports_base_url = "https://v2.nba.api-sports.io"

api_sports_headers = {
    "x-apisports-key": api_sports_key
}

propline_api_key = os.getenv("PROPLINE_API_KEY")
propline_base_url = "https://api.prop-line.com/v1"

propline_headers = {
    "X-API-Key": propline_api_key
}


# =========================================================
# Caches
# =========================================================

games_cache = []
games_last_updated = None

standings_cache = []
standings_last_updated = None

players_cache = []
players_last_updated = None

player_stats_cache = {}
player_stats_last_updated = {}

lineups_cache = []
lineups_last_updated = None
player_props_cache = []
player_props_last_updated = None

# ESPN depth charts
depth_charts_cache = {}
depth_charts_last_updated = {}

# ESPN injury report
injury_report_cache = {}
injury_report_last_updated = None

# Prevent duplicate player-minutes requests
player_minutes_cache = {}
player_minutes_last_updated = {}

# PropLine directory indexed by ESPN athlete ID
players_by_espn_id = {}
players_by_espn_id_source = None

# Groups rotations per team
rotation_cache = {}
rotation_locks = {}
rotation_locks_guard = threading.Lock()


# =========================================================
# Fetch and Cache Data
# =========================================================

def fetch_player_props(force_refresh=False):
    """Fetch DraftKings NBA player prop odds from PropLine, cached for 15 minutes."""

    global player_props_cache, player_props_last_updated

    # Reuse cached odds unless a refresh is requested or the cache is stale.
    if player_props_cache and player_props_last_updated and not force_refresh:
        last_updated_time = datetime.fromisoformat(
            player_props_last_updated
        )

        age = (
            datetime.now(timezone.utc) - last_updated_time
        ).total_seconds()

        if age < PLAYER_PROPS_REFRESH_SECONDS:
            return player_props_cache

    if not propline_api_key:
        raise ValueError("PROPLINE_API_KEY is missing from the environment.")

    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/odds",
        headers=propline_headers,
        params={
            # Player props plus the game moneyline (h2h), in one request.
            "markets": ",".join(PLAYER_PROP_MARKETS + (MONEYLINE_MARKET,)),
            "bookmakers": "draftkings",
            "includeBookIds": "true"
        },
        timeout=30
    )

    try:
        response.raise_for_status()

    except requests.exceptions.HTTPError:
        print("PropLine Player Props Error")
        print(f"Status Code: {response.status_code}")
        print(f"Response: {response.text[:1000]}")
        raise

    props_data = response.json()

    if not isinstance(props_data, (list, dict)):
        raise ValueError("Unexpected PropLine player props response format.")

    player_props_cache = props_data
    player_props_last_updated = datetime.now(
        timezone.utc
    ).isoformat()

    print(
        f"Bluff: cached player props at "
        f"{player_props_last_updated}"
    )

    return player_props_cache


def fetch_games():
    global games_last_updated

    games = fetch_espn_games()

    # Replace in one step so requests never see an empty list mid-refresh.
    games_cache[:] = games
    _games_json["stale"] = True

    games_last_updated = datetime.now().isoformat()

    return games_cache


def fetch_standings():
    global standings_last_updated

    standings = fetch_espn_standings()

    standings_cache.clear()
    standings_cache.extend(standings)

    standings_last_updated = datetime.now().isoformat()

    return standings_cache


def fetch_players():
    global players_last_updated

    if not propline_api_key:
        raise ValueError("PROPLINE_API_KEY is missing from the environment.")

    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/players/ids",
        headers=propline_headers,
        timeout=20
    )

    response.raise_for_status()

    players_data = response.json()
    players = players_data.get("players")

    if not isinstance(players, list):
        raise ValueError("Invalid player directory response from PropLine.")

    # Replace in one step so requests never see an empty list mid-refresh.
    players_cache[:] = players

    players_last_updated = datetime.now().isoformat()

    return players_cache


def fetch_lineups():
    global lineups_last_updated

    if not propline_api_key:
        raise ValueError("PROPLINE_API_KEY is missing from the environment.")

    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/lineups",
        headers=propline_headers,
        timeout=20
    )

    response.raise_for_status()

    lineups_data = response.json()
    games = lineups_data.get("games")

    if not isinstance(games, list):
        raise ValueError("Invalid lineup response from PropLine.")

    lineups_cache.clear()
    lineups_cache.extend(games)

    lineups_last_updated = datetime.now().isoformat()

    return lineups_cache

# =========================================================
# ESPN Depth Charts and Injury Reports
# =========================================================
ESPN_TEAM_SLUGS = {
    "GSW": "gs",
    "GS": "gs",
    "NYK": "ny",
    "NY": "ny",
    "NOP": "no",
    "NO": "no",
    "SAS": "sa",
    "SA": "sa",
    "WAS": "wsh",
    "WSH": "wsh",
    "UTA": "utah"
}

NBA_TEAM_ABBREVIATIONS = [
    "ATL", "BOS", "BKN", "CHA", "CHI",
    "CLE", "DAL", "DEN", "DET", "GSW",
    "HOU", "IND", "LAC", "LAL", "MEM",
    "MIA", "MIL", "MIN", "NOP", "NYK",
    "OKC", "ORL", "PHI", "PHX", "POR",
    "SAC", "SAS", "TOR", "UTA", "WAS"
]

ESPN_DEPTH_CHART_URL = (
    "https://site.api.espn.com/apis/site/v2/"
    "sports/basketball/nba/teams/{}/depthcharts"
)

ESPN_INJURIES_URL = (
    "https://site.api.espn.com/apis/site/v2/"
    "sports/basketball/nba/injuries"
)

DEPTH_CHART_POSITION_ORDER = ["pg", "sg", "sf", "pf", "c"]

# Statuses that remove a player from Groups eligibility.
# Day-To-Day players stay eligible.
EXCLUDED_INJURY_STATUSES = {"out", "suspension", "suspended"}

# ESPN's injury report has no athlete "id" field; the ID is in the links.
ESPN_ATHLETE_ID_PATTERNS = (
    re.compile(r"/id/(\d+)"),
    re.compile(r"~a:(\d+)")
)


def fetch_espn_depth_chart(team_abbr, force=False):
    """
    Fetch and cache one team's ESPN depth chart.

    Normal refreshes respect the 90-minute cache interval.
    Pregame refreshes can bypass the cache using force=True.
    """

    team_abbr = team_abbr.upper()

    team_slug = ESPN_TEAM_SLUGS.get(
        team_abbr,
        team_abbr.lower()
    )

    cached_chart = depth_charts_cache.get(team_abbr)
    last_updated = depth_charts_last_updated.get(team_abbr)

    if cached_chart and last_updated and not force:
        age = time.time() - last_updated

        if age < DEPTH_CHART_REFRESH_SECONDS:
            return cached_chart

    try:
        response = requests.get(
            ESPN_DEPTH_CHART_URL.format(team_slug),
            timeout=10
        )
        response.raise_for_status()

        data = response.json()
        depth_chart = data.get("depthchart", [])

        if not depth_chart:
            print(f"No ESPN depth chart found for {team_abbr}")
            return cached_chart

        depth_charts_cache[team_abbr] = data
        depth_charts_last_updated[team_abbr] = time.time()

        return data

    except (requests.exceptions.RequestException, ValueError) as error:
        print(
            f"Failed to retrieve ESPN depth chart for "
            f"{team_abbr}: {error}"
        )
        return cached_chart


def fetch_espn_injury_report():
    """
    Fetch and cache ESPN's league-wide injury report.
    """
    global injury_report_cache, injury_report_last_updated

    try:
        response = requests.get(
            ESPN_INJURIES_URL,
            timeout=10
        )
        response.raise_for_status()

        data = response.json()

        injury_report_cache = data
        injury_report_last_updated = time.time()

        return data

    except (requests.exceptions.RequestException, ValueError) as error:
        print(f"Failed to retrieve ESPN injury report: {error}")
        return injury_report_cache


def sportsroom_injury_feed(max_age_seconds=900):
    """(ESPN injury report, when it was fetched) for the Sportsroom. Refetches a report older than
    max_age_seconds so game-day posts never carry forward an old status; ESPN's feed is free."""
    if not injury_report_last_updated or time.time() - injury_report_last_updated > max_age_seconds:
        fetch_espn_injury_report()
    return injury_report_cache, injury_report_last_updated


def extract_espn_athlete_id(athlete):
    """Return an ESPN athlete ID from an athlete object's id, uid or links."""

    if not isinstance(athlete, dict):
        return None

    athlete_id = athlete.get("id")

    if athlete_id not in (None, ""):
        return str(athlete_id)

    match = ESPN_ATHLETE_ID_PATTERNS[1].search(str(athlete.get("uid") or ""))

    if match:
        return match.group(1)

    for link in athlete.get("links") or []:
        if not isinstance(link, dict):
            continue

        href = str(link.get("href") or "")

        for pattern in ESPN_ATHLETE_ID_PATTERNS:
            match = pattern.search(href)

            if match:
                return match.group(1)

    return None


def is_excluded_injury_status(status):
    """Out and Suspension exclude a player; Day-To-Day does not."""

    value = str(status or "").strip().lower()

    return (
        value in EXCLUDED_INJURY_STATUSES
        or value.startswith("out ")
        or "suspen" in value
    )


def get_injury_statuses():
    """
    Return {espn_athlete_id: status} for players listed as Out or
    Suspension in ESPN's league-wide injury report.
    """

    statuses = {}

    for team in injury_report_cache.get("injuries", []) or []:
        for injury in team.get("injuries", []) or []:
            status = (
                injury.get("status")
                or (injury.get("type") or {}).get("description")
            )

            if not is_excluded_injury_status(status):
                continue

            athlete_id = extract_espn_athlete_id(injury.get("athlete"))

            if athlete_id:
                statuses[athlete_id] = status

    return statuses


def get_injured_player_ids():
    """
    Return ESPN athlete IDs for players listed as Out or Suspension.
    Day-To-Day players remain eligible.
    """

    return set(get_injury_statuses())


def collect_espn_depth_chart(team_abbr):
    """
    Read a team's cached ESPN depth chart.

    Each athlete appears once, with every position they are listed at,
    their best (lowest) depth rank, and starter=True if they are first
    at any position. Returns None if no depth chart is cached.
    """

    team_abbr = team_abbr.upper()
    data = depth_charts_cache.get(team_abbr)

    if not data or not data.get("depthchart"):
        return None

    positions = data["depthchart"][0].get("positions") or {}

    ordered_positions = [
        position for position in DEPTH_CHART_POSITION_ORDER
        if position in positions
    ] + [
        position for position in positions
        if position not in DEPTH_CHART_POSITION_ORDER
    ]

    league_injuries = get_injury_statuses()
    players = {}

    for position in ordered_positions:
        athletes = (positions.get(position) or {}).get("athletes") or []

        for rank, athlete in enumerate(athletes, start=1):
            athlete_id = extract_espn_athlete_id(athlete)

            if not athlete_id:
                continue

            player = players.get(athlete_id)

            if player is None:
                player = {
                    "espn_athlete_id": athlete_id,
                    "name": athlete.get("displayName"),
                    "position": position,
                    "positions": {},
                    "depth_rank": rank,
                    "starter": False,
                    "injury_status": None
                }
                players[athlete_id] = player

            player["positions"].setdefault(position, rank)

            if rank < player["depth_rank"]:
                player["depth_rank"] = rank
                player["position"] = position

            if rank == 1:
                player["starter"] = True

            injury_status = league_injuries.get(athlete_id)

            if not injury_status:
                for injury in athlete.get("injuries") or []:
                    if (
                        isinstance(injury, dict)
                        and is_excluded_injury_status(injury.get("status"))
                    ):
                        injury_status = injury.get("status")
                        break

            if injury_status:
                player["injury_status"] = injury_status

    all_players = list(players.values())

    return {
        "positions": ordered_positions,
        "players": [p for p in all_players if not p["injury_status"]],
        "injured": [p for p in all_players if p["injury_status"]]
    }


def get_espn_depth_chart_players(team_abbr):
    """
    Extract unique players from a team's ESPN depth chart.

    Returns players in depth-chart order, with their ESPN athlete IDs.
    Players listed as Out or Suspension are excluded.
    """

    chart = collect_espn_depth_chart(team_abbr)

    return chart["players"] if chart else []


def get_espn_starters(team_abbr, candidates=None):
    """
    Select five unique starters from the team's depth chart.

    1. Each position's first-listed player.
    2. Positions still open take their next available player.
    3. Any remaining spots go to the best-ranked remaining players.
    """

    if candidates is None:
        candidates = get_espn_depth_chart_players(team_abbr)

    positions = DEPTH_CHART_POSITION_ORDER + sorted({
        position
        for player in candidates
        for position in player["positions"]
        if position not in DEPTH_CHART_POSITION_ORDER
    })

    starters = []
    chosen_ids = set()
    open_positions = []

    for position in positions:
        listed = [
            player for player in candidates
            if player["positions"].get(position) == 1
            and player["espn_athlete_id"] not in chosen_ids
        ]

        if listed and len(starters) < 5:
            starters.append(listed[0])
            chosen_ids.add(listed[0]["espn_athlete_id"])
        else:
            open_positions.append(position)

    for position in open_positions:
        if len(starters) >= 5:
            break

        options = [
            player for player in candidates
            if position in player["positions"]
            and player["espn_athlete_id"] not in chosen_ids
        ]

        if options:
            best = min(options, key=lambda player: player["positions"][position])
            starters.append(best)
            chosen_ids.add(best["espn_athlete_id"])

    for player in sorted(candidates, key=lambda player: player["depth_rank"]):
        if len(starters) >= 5:
            break

        if player["espn_athlete_id"] not in chosen_ids:
            starters.append(player)
            chosen_ids.add(player["espn_athlete_id"])

    return starters[:5]


def get_propline_player_by_espn_id(espn_athlete_id):
    """Look up a PropLine directory player by ESPN athlete ID."""

    global players_by_espn_id, players_by_espn_id_source

    source = (players_last_updated, len(players_cache))

    if players_by_espn_id_source != source:
        players_by_espn_id = {
            str(player.get("espn_athlete_id")): player
            for player in players_cache
            if player.get("espn_athlete_id") not in (None, "")
            and player.get("player_id")
        }
        players_by_espn_id_source = source

    return players_by_espn_id.get(str(espn_athlete_id))


def get_minutes_for_players(player_ids):
    """Look up recent minutes for several players, a few PropLine requests at a time."""

    if not player_ids:
        return {}

    with ThreadPoolExecutor(max_workers=PROPLINE_MAX_WORKERS) as executor:
        results = executor.map(get_player_minutes_by_player_id, player_ids)

        return dict(zip(player_ids, results))


def build_team_rotation(team_abbr):
    """
    Build a team's Groups rotation: five ESPN depth-chart starters and
    three bench players ranked by average minutes over their last five
    completed games.

    Only players with a PropLine player_id can be picked, so ID matching
    happens before selection. Returns (rotation, diagnostics).
    """

    team_abbr = team_abbr.upper()

    diagnostics = {
        "team_abbr": team_abbr,
        "depth_chart_available": False,
        "depth_chart_players": 0,
        "injured_excluded": [],
        "no_propline_match": [],
        "no_minutes_data": [],
        "starters_found": 0,
        "bench_found": 0,
        "complete": False
    }

    chart = collect_espn_depth_chart(team_abbr)

    if chart is None:
        diagnostics["reason"] = "depth_chart_unavailable"
        return [], diagnostics

    diagnostics["depth_chart_available"] = True
    diagnostics["depth_chart_players"] = (
        len(chart["players"]) + len(chart["injured"])
    )
    diagnostics["injured_excluded"] = [
        {
            "name": player["name"],
            "espn_athlete_id": player["espn_athlete_id"],
            "status": player["injury_status"]
        }
        for player in chart["injured"]
    ]

    matched = []

    for player in chart["players"]:
        propline_player = get_propline_player_by_espn_id(
            player["espn_athlete_id"]
        )

        if not propline_player:
            diagnostics["no_propline_match"].append({
                "name": player["name"],
                "espn_athlete_id": player["espn_athlete_id"],
                "depth_rank": player["depth_rank"]
            })
            continue

        matched.append({
            **player,
            "player_id": propline_player["player_id"]
        })

    starters = get_espn_starters(team_abbr, matched)
    starter_ids = {player["espn_athlete_id"] for player in starters}

    bench_candidates = [
        player for player in matched
        if player["espn_athlete_id"] not in starter_ids
    ]

    minutes = get_minutes_for_players(
        [player["player_id"] for player in bench_candidates]
    )

    bench = []

    for player in bench_candidates:
        result = minutes.get(player["player_id"]) or {
            "minutes": None,
            "status": "request_failed"
        }
        average_minutes = result.get("minutes")

        if average_minutes is None or average_minutes <= 0:
            diagnostics["no_minutes_data"].append({
                "name": player["name"],
                "player_id": player["player_id"],
                "reason": (
                    "zero_minutes"
                    if average_minutes is not None
                    else result.get("status")
                )
            })
            continue

        bench.append({**player, "average_minutes": average_minutes})

    bench.sort(
        key=lambda player: (-player["average_minutes"], player["depth_rank"])
    )
    bench = bench[:3]

    rotation = (
        [{**player, "role": "starter"} for player in starters]
        + [{**player, "role": "bench"} for player in bench]
    )

    diagnostics["starters_found"] = len(starters)
    diagnostics["bench_found"] = len(bench)
    diagnostics["complete"] = len(starters) == 5 and len(bench) == 3

    if not diagnostics["complete"]:
        print(
            f"Incomplete Groups rotation for {team_abbr}: "
            f"{len(starters)} starters, {len(bench)} bench "
            f"(injured {len(chart['injured'])}, "
            f"unmatched {len(diagnostics['no_propline_match'])}, "
            f"no minutes {len(diagnostics['no_minutes_data'])})"
        )

    return rotation, diagnostics


def get_cached_team_rotation(team_abbr):
    """
    Return (rotation, diagnostics) for a team, rebuilding only when its
    depth chart, the injury report or the PropLine directory changed.
    Incomplete rotations are retried after ROTATION_RETRY_SECONDS.
    """

    team_abbr = team_abbr.upper()

    with rotation_locks_guard:
        lock = rotation_locks.setdefault(team_abbr, threading.Lock())

    with lock:
        key = (
            depth_charts_last_updated.get(team_abbr),
            injury_report_last_updated,
            players_last_updated
        )

        cached = rotation_cache.get(team_abbr)

        if cached and cached["key"] == key:
            age = time.time() - cached["built_at"]

            if cached["diagnostics"]["complete"] or age < ROTATION_RETRY_SECONDS:
                return cached["rotation"], cached["diagnostics"]

        rotation, diagnostics = build_team_rotation(team_abbr)

        rotation_cache[team_abbr] = {
            "key": key,
            "built_at": time.time(),
            "rotation": rotation,
            "diagnostics": diagnostics
        }

        return rotation, diagnostics


def get_espn_eight_player_rotation(team_abbr):
    """
    Return five ESPN depth-chart starters and three rotation players.

    The three additional players are selected by average minutes
    across their last five completed games.
    """

    rotation, _ = get_cached_team_rotation(team_abbr)

    return rotation


def game_in_pick_window(game, now=None):
    """Picks open four hours before tipoff and close three minutes after."""

    if game.get("postponed") or game.get("status_state") == "final":
        return False

    scheduled_start = game.get("scheduled_start")

    if not scheduled_start:
        return False

    try:
        game_start = datetime.fromisoformat(
            scheduled_start.replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        return False

    if game_start.tzinfo is None:
        game_start = game_start.replace(tzinfo=timezone.utc)

    now = now or datetime.now(timezone.utc)

    return (
        game_start - timedelta(hours=4)
        <= now
        <= game_start + timedelta(minutes=3)
    )


def warm_group_rotations():
    """Build rotations for teams in the pick window so the endpoint stays fast."""

    teams = set()

    for game in list(games_cache):
        if game_in_pick_window(game):
            for team_abbr in (
                game.get("home_abbreviation"),
                game.get("visitor_abbreviation")
            ):
                if team_abbr:
                    teams.add(team_abbr)

    for team_abbr in sorted(teams):
        try:
            get_cached_team_rotation(team_abbr)
        except Exception as error:
            print(f"Failed to build Groups rotation for {team_abbr}: {error}")


def get_game_eligible_players(game, now=None, ignore_window=False):
    """
    The Groups eligible-player pool for one ESPN game: each team's ESPN
    eight-player rotation, only while the game is in the pick window
    (unless ignore_window, used for the before-lines preview).
    Used by the eligible-players endpoint, the preview and the player props.
    Returns (players, team_diagnostics).
    """

    if not ignore_window and not game_in_pick_window(game, now):
        return [], []

    players = []
    team_diagnostics = []
    seen_player_ids = set()

    game_teams = [
        {
            "team": game.get("home_team"),
            "team_abbr": game.get("home_abbreviation")
        },
        {
            "team": game.get("visitor_team"),
            "team_abbr": game.get("visitor_abbreviation")
        }
    ]

    for team in game_teams:
        team_abbr = team.get("team_abbr")

        if not team_abbr:
            continue

        rotation, diagnostics = get_cached_team_rotation(team_abbr)

        team_diagnostics.append({
            "game_id": game.get("id"),
            **diagnostics
        })

        for player in rotation:
            player_key = str(player["player_id"])

            if player_key in seen_player_ids:
                continue

            seen_player_ids.add(player_key)

            players.append({
                "player_id": player["player_id"],
                "espn_athlete_id": player["espn_athlete_id"],
                "player_name": player.get("name"),
                "position": (player.get("position") or "").upper(),
                "role": player.get("role"),
                "status": "expected",
                "average_minutes": player.get("average_minutes"),
                "team": team.get("team"),
                "team_abbr": team_abbr,
                "game_id": game.get("id"),
                "scheduled_start": game.get("scheduled_start"),
                "home_team": game.get("home_team"),
                "visitor_team": game.get("visitor_team")
            })

    return players, team_diagnostics


# =========================================================
# PropLine Event to ESPN Game Matching
# =========================================================

# Every name, nickname and abbreviation PropLine or ESPN might use for a team.
NBA_TEAM_ALIASES = {
    "ATL": ["Atlanta Hawks", "Hawks"],
    "BOS": ["Boston Celtics", "Celtics"],
    "BKN": ["Brooklyn Nets", "Nets", "BRK"],
    "CHA": ["Charlotte Hornets", "Hornets", "CHO"],
    "CHI": ["Chicago Bulls", "Bulls"],
    "CLE": ["Cleveland Cavaliers", "Cavaliers", "Cavs"],
    "DAL": ["Dallas Mavericks", "Mavericks", "Mavs"],
    "DEN": ["Denver Nuggets", "Nuggets"],
    "DET": ["Detroit Pistons", "Pistons"],
    "GSW": ["Golden State Warriors", "Warriors", "GS"],
    "HOU": ["Houston Rockets", "Rockets"],
    "IND": ["Indiana Pacers", "Pacers"],
    "LAC": ["LA Clippers", "Los Angeles Clippers", "Clippers"],
    "LAL": ["Los Angeles Lakers", "LA Lakers", "Lakers"],
    "MEM": ["Memphis Grizzlies", "Grizzlies"],
    "MIA": ["Miami Heat", "Heat"],
    "MIL": ["Milwaukee Bucks", "Bucks"],
    "MIN": ["Minnesota Timberwolves", "Timberwolves", "Wolves"],
    "NOP": ["New Orleans Pelicans", "Pelicans", "NO", "NOR"],
    "NYK": ["New York Knicks", "Knicks", "NY"],
    "OKC": ["Oklahoma City Thunder", "Thunder"],
    "ORL": ["Orlando Magic", "Magic"],
    "PHI": ["Philadelphia 76ers", "76ers", "Sixers"],
    "PHX": ["Phoenix Suns", "Suns", "PHO"],
    "POR": ["Portland Trail Blazers", "Trail Blazers", "Blazers"],
    "SAC": ["Sacramento Kings", "Kings"],
    "SAS": ["San Antonio Spurs", "Spurs", "SA"],
    "TOR": ["Toronto Raptors", "Raptors"],
    "UTA": ["Utah Jazz", "Jazz", "UTAH"],
    "WAS": ["Washington Wizards", "Wizards", "WSH"]
}

# A PropLine event and an ESPN game must start within this many minutes.
EVENT_MATCH_TOLERANCE_MINUTES = 180

# The draftable markets live in game_data.PROP_MARKETS (one place to change).
PLAYER_PROP_MARKETS = tuple(game_data.PROP_MARKETS)
MONEYLINE_MARKET = "h2h"


def normalize_team_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


TEAM_KEY_TO_ABBR = {}

for _abbr, _aliases in NBA_TEAM_ALIASES.items():
    for _alias in [_abbr] + _aliases:
        TEAM_KEY_TO_ABBR[normalize_team_key(_alias)] = _abbr

# Longest first, so "hornets" is checked before "nets".
TEAM_NICKNAME_KEYS = sorted(
    (key for key in TEAM_KEY_TO_ABBR if len(key) >= 4),
    key=len,
    reverse=True
)

logged_unmatched_events = set()


def resolve_team_abbr(value):
    """
    Return a team's standard abbreviation (e.g. "LAC") from a full name,
    nickname or abbreviation, or None if it can't be identified.
    """

    if isinstance(value, dict):
        value = (
            value.get("abbreviation")
            or value.get("abbr")
            or value.get("name")
            or value.get("full_name")
            or value.get("displayName")
        )

    if not value:
        return None

    text = str(value).strip()
    abbreviation = normalize_abbreviation(text.upper())

    if abbreviation in NBA_TEAM_ALIASES:
        return abbreviation

    key = normalize_team_key(text)

    if key in TEAM_KEY_TO_ABBR:
        return TEAM_KEY_TO_ABBR[key]

    for nickname in TEAM_NICKNAME_KEYS:
        if key.endswith(nickname):
            return TEAM_KEY_TO_ABBR[nickname]

    return None


def parse_utc_datetime(value):
    """Parse ISO timestamps (with or without Z, seconds or milliseconds) or epoch values as UTC."""

    if value in (None, ""):
        return None

    try:
        if isinstance(value, (int, float)):
            seconds = value / 1000 if value > 100_000_000_000 else value
            return datetime.fromtimestamp(seconds, tz=timezone.utc)

        text = str(value).strip().replace("Z", "+00:00")

        if "T" not in text and " " in text:
            text = text.replace(" ", "T", 1)

        parsed = datetime.fromisoformat(text)

    except (TypeError, ValueError, OverflowError, OSError):
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc)


def match_propline_event_to_espn_game(event, games=None):
    """
    Find the ESPN game for a PropLine odds event.

    Both teams must match (by standard abbreviation) and the start times
    must be within EVENT_MATCH_TOLERANCE_MINUTES. Returns (game, status);
    game is None when no single game matches reliably.
    """

    games = list(games_cache) if games is None else games

    home_abbr = resolve_team_abbr(
        event.get("home_team_abbr") or event.get("home_team")
    )
    away_abbr = resolve_team_abbr(
        event.get("away_team_abbr") or event.get("away_team")
    )

    if not home_abbr or not away_abbr or home_abbr == away_abbr:
        return None, "unrecognized_team"

    event_start = parse_utc_datetime(event.get("commence_time"))

    if event_start is None:
        return None, "missing_start_time"

    candidates = []

    for game in games:
        if game.get("postponed"):
            continue

        game_teams = {
            game.get("home_abbreviation"),
            game.get("visitor_abbreviation")
        }

        if game_teams != {home_abbr, away_abbr}:
            continue

        game_start = parse_utc_datetime(game.get("scheduled_start"))

        if game_start is None:
            continue

        difference = abs((game_start - event_start).total_seconds()) / 60

        if difference <= EVENT_MATCH_TOLERANCE_MINUTES:
            candidates.append((difference, game))

    if not candidates:
        return None, "no_espn_game"

    candidates.sort(key=lambda candidate: candidate[0])

    if len(candidates) > 1 and candidates[1][0] - candidates[0][0] < 60:
        return None, "ambiguous"

    game = candidates[0][1]

    if game.get("home_abbreviation") == home_abbr:
        return game, "matched"

    return game, "matched_home_away_swapped"


def get_propline_events(props_data):
    """Return the list of odds events from PropLine's response."""

    if isinstance(props_data, list):
        return props_data

    if isinstance(props_data, dict):
        for key in ("events", "data", "odds", "games"):
            if isinstance(props_data.get(key), list):
                return props_data[key]

        if "bookmakers" in props_data:
            return [props_data]

    return []


def log_unmatched_event(event, status):
    """Log each unmatched PropLine event once per odds refresh."""

    key = (str(event.get("id")), status, player_props_last_updated)

    if key in logged_unmatched_events:
        return

    logged_unmatched_events.add(key)

    print(
        f"PropLine event {event.get('id')} not matched to an ESPN game "
        f"({status}): {event.get('away_team')} @ {event.get('home_team')}, "
        f"{event.get('commence_time')}"
    )


def build_player_props(include_diagnostics=False):
    """
    Combine each game's ESPN eligible players with their DraftKings props.

    Each PropLine event is matched to its ESPN game, then only outcomes
    for that game's ESPN eligible players are kept. Players from other
    games are never attached, even if they have props.
    """

    props_data = fetch_player_props()
    games = list(games_cache)
    now = datetime.now(timezone.utc)

    results_by_game = {}
    diagnostics = []

    for event in get_propline_events(props_data):
        if not isinstance(event, dict):
            continue

        event_id = str(event.get("id"))
        game, match_status = match_propline_event_to_espn_game(event, games)

        diagnostic = {
            "event_id": event_id,
            "home_team": event.get("home_team"),
            "away_team": event.get("away_team"),
            "commence_time": event.get("commence_time"),
            "match": match_status,
            "espn_game_id": str(game.get("id")) if game else None,
            "eligible_players": 0,
            "players_with_props": 0
        }
        diagnostics.append(diagnostic)

        if game is None:
            log_unmatched_event(event, match_status)
            continue

        espn_game_id = str(game.get("id"))
        result = results_by_game.get(espn_game_id)

        if result is None:
            if not game_in_pick_window(game, now):
                diagnostic["skipped"] = "outside_pick_window"
                continue

            # A game with no eligible players yet still keeps its moneyline.
            eligible_players, _ = get_game_eligible_players(game, now)

            game_players = {}

            for player in eligible_players:
                player_key = str(player["player_id"])

                if player_key in game_players:
                    continue

                game_players[player_key] = {
                    "player_id": player["player_id"],
                    "player_name": player["player_name"],
                    "espn_athlete_id": player["espn_athlete_id"],
                    "team": player["team"],
                    "team_abbr": player["team_abbr"],
                    "position": player["position"],
                    "role": player["role"],
                    "status": player["status"],
                    "average_minutes": player["average_minutes"],
                    "props": {}
                }

            result = {
                "event_id": event_id,
                "espn_game_id": espn_game_id,
                "home_team": event.get("home_team"),
                "away_team": event.get("away_team"),
                "commence_time": event.get("commence_time"),
                "players": game_players,
                "moneyline": {},
                "milestones": {},
                "seen_outcomes": set()
            }
            results_by_game[espn_game_id] = result

        else:
            print(
                f"PropLine event {event_id} matched ESPN game {espn_game_id}, "
                f"already matched by event {result['event_id']}; merging props."
            )

        game_players = result["players"]
        seen_outcomes = result["seen_outcomes"]

        for bookmaker in event.get("bookmakers", []) or []:
            if bookmaker.get("key") != "draftkings":
                continue

            for market in bookmaker.get("markets", []) or []:
                market_key = market.get("key")

                if market_key == MONEYLINE_MARKET:
                    add_moneyline(result, game, bookmaker, market)
                    continue

                if market_key not in PLAYER_PROP_MARKETS:
                    continue

                if market.get("line_type") == "milestone":
                    collect_milestones(result, bookmaker, market)
                    continue

                if market.get("line_type") != "main":
                    continue

                for outcome in market.get("outcomes", []) or []:
                    player_id = outcome.get("player_id")

                    if player_id is None:
                        continue

                    # Only this game's ESPN eligible players.
                    player = game_players.get(str(player_id))

                    if not player:
                        continue

                    outcome_key = (
                        str(player_id),
                        market_key,
                        outcome.get("book_outcome_id")
                        or (
                            outcome.get("name"),
                            outcome.get("point"),
                            outcome.get("price")
                        )
                    )

                    if outcome_key in seen_outcomes:
                        continue

                    seen_outcomes.add(outcome_key)

                    player["props"].setdefault(market_key, []).append({
                        "sportsbook": bookmaker.get("title"),
                        "sportsbook_key": bookmaker.get("key"),
                        "book_event_id": bookmaker.get("book_event_id"),
                        "market": market_key,
                        "side": outcome.get("name"),
                        "line": outcome.get("point"),
                        "odds": outcome.get("price"),
                        "book_outcome_id": outcome.get("book_outcome_id")
                    })

        diagnostic["eligible_players"] = len(game_players)
        diagnostic["players_with_props"] = sum(
            1 for player in game_players.values() if player["props"]
        )

    results = []

    for result in results_by_game.values():
        add_milestone_overs(result)
        results.append({
            "event_id": result["event_id"],
            "espn_game_id": result["espn_game_id"],
            "home_team": result["home_team"],
            "away_team": result["away_team"],
            "commence_time": result["commence_time"],
            "players": list(result["players"].values()),
            # [{team_abbr, team, odds, ...}] for the game winner; empty if not offered.
            "moneyline": list(result["moneyline"].values())
        })

    if include_diagnostics:
        return results, diagnostics

    return results


MILESTONE_NAME = re.compile(r"^\s*(\d+)\s*\+")


def collect_milestones(result, bookmaker, market):
    """
    Keep DraftKings' one-sided "N+ Assists" lines for each eligible player.

    Some players get no two-way (Over/Under) line for a stat, only milestones.
    "1+ Assists" is the same bet as Over 0.5 assists, so when a player has no
    main line for a market, the milestone closest to even odds is offered as
    an Over (and the Under is shown as not offered).
    """

    for outcome in market.get("outcomes", []) or []:
        player = result["players"].get(str(outcome.get("player_id")))
        price = outcome.get("price")
        match = MILESTONE_NAME.match(str(outcome.get("name") or ""))
        if not player or not match or isinstance(price, bool) or not isinstance(price, (int, float)):
            continue
        threshold = int(match.group(1))
        if threshold < 1 or float(price) != int(price) or abs(int(price)) < 100:
            continue
        result["milestones"].setdefault((str(outcome.get("player_id")), market.get("key")), []).append({
            "sportsbook": bookmaker.get("title"),
            "sportsbook_key": bookmaker.get("key"),
            "book_event_id": bookmaker.get("book_event_id"),
            "market": market.get("key"),
            "side": "Over",
            "line": threshold - 0.5,
            "odds": int(price),
            "book_outcome_id": outcome.get("book_outcome_id"),
            "milestone": True,
        })


def implied_probability(odds):
    return 100 / (odds + 100) if odds > 0 else -odds / (-odds + 100)


def add_milestone_overs(result):
    """Offer a milestone as an Over only where the player has no main line for that stat."""

    for (player_id, market_key), options in result.pop("milestones", {}).items():
        player = result["players"].get(player_id)
        if not player or player["props"].get(market_key):
            continue
        best = min(options, key=lambda o: (abs(implied_probability(o["odds"]) - 0.5), o["line"]))
        player["props"][market_key] = [best]


def add_moneyline(result, game, bookmaker, market):
    """Store DraftKings' game-winner odds for the two teams in this ESPN game."""

    teams = {game.get("home_abbreviation"), game.get("visitor_abbreviation")}

    for outcome in market.get("outcomes", []) or []:
        team_abbr = resolve_team_abbr(outcome.get("name"))
        price = outcome.get("price")

        if team_abbr not in teams or isinstance(price, bool) or not isinstance(price, (int, float)):
            continue

        result["moneyline"][team_abbr] = {
            "team_abbr": team_abbr,
            "team": (
                game.get("home_team") if team_abbr == game.get("home_abbreviation")
                else game.get("visitor_team")
            ),
            "odds": int(price),
            "sportsbook": bookmaker.get("title"),
            "sportsbook_key": bookmaker.get("key"),
            "book_outcome_id": outcome.get("book_outcome_id")
        }


def find_matching_lineup(game):
    game_teams = {
        game["home_abbreviation"],
        game["visitor_abbreviation"]
    }

    for lineup_game in lineups_cache:
        lineup_teams = {
            team["team_abbr"]
            for team in lineup_game.get("teams", [])
        }

        if (
            game_teams == lineup_teams
            and game["date"] == lineup_game["game_date"]
        ):
            return lineup_game

    return None


def get_team_lineup(team):
    players = team.get("players", [])

    starters = [
        player for player in players
        if player.get("role") == "starter"
    ]

    bench = [
        player for player in players
        if player.get("role") == "bench"
    ]

    return {
        "team": team.get("team"),
        "team_abbr": team.get("team_abbr"),
        "status": team.get("status"),
        "starters": starters[:5],
        "bench": bench[:3]
    }


def fetch_player_stats(player_id):
    """Fetch player game logs and calculate season, last-five, and archive averages."""

    cached_stats = player_stats_cache.get(player_id)
    last_updated = player_stats_last_updated.get(player_id)

    if cached_stats and last_updated:
        last_updated_time = datetime.fromisoformat(last_updated)
        age = (datetime.now() - last_updated_time).total_seconds()

        if age < 3600:
            return cached_stats

    if not propline_api_key:
        raise ValueError("PROPLINE_API_KEY is missing from the environment.")

    player = next(
        (
            player for player in players_cache
            if player.get("player_id") == player_id
        ),
        None
    )

    if not player:
        raise ValueError(f"Player {player_id} not found.")

    player_name = quote(player["name"], safe="")

    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/players/{player_name}/games",
        headers=propline_headers,
        params={"limit": 100},
        timeout=20
    )

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError:
        print("PropLine Player Stats Error")
        print(f"Status Code: {response.status_code}")
        print(f"Response: {response.text[:1000]}")
        print(f"Request URL: {response.url}")
        raise

    stats_data = response.json()
    games = stats_data.get("games", [])

    completed_games = [
        game for game in games
        if game.get("status") == "final"
    ]

    # Newest first, so last_5 is the five most recent completed games.
    def game_date(game):
        return str(
            game.get("game_date")
            or game.get("date")
            or game.get("commence_time")
            or ""
        )

    if completed_games and all(game_date(game) for game in completed_games):
        completed_games.sort(key=game_date, reverse=True)

    current_season = "2026-27"

    season_games = [
        game for game in completed_games
        if game.get("season") == current_season
        and game.get("season_type") == "regular"
    ]

    last_five_games = completed_games[:5]

    stat_names = (
        "points",
        "rebounds",
        "assists",
        "blocks",
        "steals",
        "minutes"
    )

    def calculate_averages(game_list):
        averages = {}

        for stat in stat_names:
            values = [
                game.get("stats", {}).get(stat)
                for game in game_list
                if game.get("stats", {}).get(stat) is not None
            ]

            averages[stat] = (
                round(sum(values) / len(values), 1)
                if values else None
            )

        return averages

    player_stats_cache[player_id] = {
        "player_id": player_id,
        "player_name": player["name"],
        "season": {
            "games_played": len(season_games),
            "averages": calculate_averages(season_games)
        },
        "last_5": {
            "games_played": len(last_five_games),
            "averages": calculate_averages(last_five_games)
        },
        "career": {
            "games_available": len(completed_games),
            "averages": calculate_averages(completed_games),
            "complete": False,
            "note": (
                "Based on the available PropLine game-log archive, "
                "not the player's full career."
            )
        }
    }

    player_stats_last_updated[player_id] = datetime.now().isoformat()

    return player_stats_cache[player_id]


def get_player_minutes_by_player_id(player_id):
    """
    Return {"minutes": float | None, "status": str} for a PropLine player.

    status is "ok", "no_completed_games", "no_minutes_stat" or
    "request_failed". Every result is cached: successful lookups and
    players with no usable game logs for 24 hours, failed requests for
    15 minutes, so the same player is never requested on every call.
    """

    cached = player_minutes_cache.get(player_id)
    last_updated = player_minutes_last_updated.get(player_id)

    if cached is not None and last_updated is not None:
        ttl = (
            PLAYER_MINUTES_RETRY_SECONDS
            if cached["status"] == "request_failed"
            else PLAYER_MINUTES_CACHE_SECONDS
        )

        if time.time() - last_updated < ttl:
            return cached

    try:
        stats = fetch_player_stats(player_id)
        last_five = stats.get("last_5", {})
        minutes = last_five.get("averages", {}).get("minutes")

        if not last_five.get("games_played"):
            status = "no_completed_games"
        elif minutes is None:
            status = "no_minutes_stat"
        else:
            status = "ok"

        result = {"minutes": minutes, "status": status}

    except (
        requests.exceptions.RequestException,
        ValueError,
        KeyError,
        TypeError
    ) as error:
        print(f"Could not retrieve minutes for PropLine player {player_id}: {error}")
        result = {"minutes": None, "status": "request_failed"}

    player_minutes_cache[player_id] = result
    player_minutes_last_updated[player_id] = time.time()

    return result


def get_player_minutes(espn_athlete_id):
    """
    Get a player's average minutes across their last five completed games.

    Matches ESPN athlete IDs to PropLine player IDs using the
    PropLine player directory. Results are cached for 24 hours.
    """

    player = get_propline_player_by_espn_id(espn_athlete_id)

    if not player:
        return None

    return get_player_minutes_by_player_id(player["player_id"])["minutes"]


# =========================================================
# Automatic Refresh Loops
# =========================================================

async def refresh_games_loop():
    """
    Target a seven-second start-to-start refresh interval.

    The scoreboard and all live game summaries are refreshed
    together through fetch_games().
    """

    while True:
        cycle_start = time.monotonic()

        try:
            await asyncio.to_thread(fetch_games)

        except requests.exceptions.RequestException as error:
            print(f"Failed to Retrieve ESPN Games: {error}")

        except (KeyError, TypeError, ValueError) as error:
            print(f"Failed to Process ESPN Games: {error}")

        except Exception as error:
            print(f"Unexpected error refreshing ESPN Games: {error}")

        elapsed = time.monotonic() - cycle_start

        await asyncio.sleep(
            max(0, GAMES_REFRESH_SECONDS - elapsed)
        )


async def refresh_standings_loop():
    while True:
        try:
            await asyncio.to_thread(fetch_standings)
            await asyncio.sleep(STANDINGS_REFRESH_SECONDS)

        except requests.exceptions.RequestException as error:
            print(f"Failed to Retrieve ESPN Standings: {error}")
            await asyncio.sleep(STANDINGS_REFRESH_SECONDS)

        except (KeyError, TypeError, ValueError) as error:
            print(f"Failed to Process ESPN Standings: {error}")
            await asyncio.sleep(STANDINGS_REFRESH_SECONDS)

        except Exception as error:
            print(f"Unexpected error refreshing ESPN Standings: {error}")
            await asyncio.sleep(STANDINGS_REFRESH_SECONDS)


async def refresh_players_loop():
    while True:
        try:
            await asyncio.to_thread(fetch_players)
            await asyncio.sleep(PLAYERS_REFRESH_SECONDS)

        except requests.exceptions.RequestException as error:
            print(f"Failed to Retrieve PropLine Players: {error}")
            await asyncio.sleep(300)

        except (KeyError, TypeError, ValueError) as error:
            print(f"Failed to Process PropLine Players: {error}")
            await asyncio.sleep(300)

        except Exception as error:
            print(f"Unexpected error refreshing PropLine Players: {error}")
            await asyncio.sleep(300)


async def refresh_lineups_loop():
    while True:
        try:
            await asyncio.to_thread(fetch_lineups)
            await asyncio.sleep(LINEUPS_REFRESH_SECONDS)

        except requests.exceptions.RequestException as error:
            print(f"Failed to Retrieve PropLine Lineups: {error}")
            await asyncio.sleep(LINEUPS_REFRESH_SECONDS)

        except (KeyError, TypeError, ValueError) as error:
            print(f"Failed to Process PropLine Lineups: {error}")
            await asyncio.sleep(LINEUPS_REFRESH_SECONDS)

        except Exception as error:
            print(f"Unexpected error refreshing PropLine Lineups: {error}")
            await asyncio.sleep(LINEUPS_REFRESH_SECONDS)


async def refresh_player_props_loop():
    while True:
        try:
            if not games_cache:
                await asyncio.sleep(300)
                continue

            await asyncio.to_thread(fetch_player_props)
            await asyncio.sleep(PLAYER_PROPS_REFRESH_SECONDS)

        except requests.exceptions.RequestException as error:
            print(f"Failed to Retrieve PropLine Player Props: {error}")
            await asyncio.sleep(300)

        except (KeyError, TypeError, ValueError) as error:
            print(f"Failed to Process PropLine Player Props: {error}")
            await asyncio.sleep(300)

        except Exception as error:
            print(f"Unexpected error refreshing PropLine Player Props: {error}")
            await asyncio.sleep(300)


# =========================================================
# ESPN Depth Chart Refresh
# =========================================================
async def refresh_depth_charts_loop():
    """
    Refresh the league-wide injury report and all 30 team
    depth charts every 90 minutes.
    """

    while True:
        try:
            # Refresh the league-wide injury report.
            await asyncio.to_thread(fetch_espn_injury_report)

            # Refresh every NBA team's depth chart.
            for team_abbr in NBA_TEAM_ABBREVIATIONS:
                await asyncio.to_thread(
                    fetch_espn_depth_chart,
                    team_abbr,
                    True
                )

            print("ESPN depth charts and injury report refreshed.")

            await asyncio.to_thread(warm_group_rotations)

        except Exception as error:
            print(
                f"Unexpected error refreshing ESPN depth charts: {error}"
            )

        await asyncio.sleep(DEPTH_CHART_REFRESH_SECONDS)

async def refresh_pregame_depth_charts_loop():
    """
    Refresh both teams' depth charts every five minutes,
    starting 40 minutes before tipoff.

    Stop refreshing once the game starts. The injury report is
    refreshed in the same cycle whenever a game is in that window,
    and rotations for games in the pick window are rebuilt in the
    background so the Groups endpoint answers from cache.
    """

    while True:
        try:
            now = datetime.now(timezone.utc)
            pregame_games = []

            for game in list(games_cache):
                if game.get("status_state") != "scheduled":
                    continue

                if game.get("postponed"):
                    continue

                try:
                    scheduled_start = datetime.fromisoformat(
                        game["scheduled_start"].replace("Z", "+00:00")
                    )
                except (KeyError, TypeError, ValueError):
                    continue

                minutes_until_start = (
                    scheduled_start - now
                ).total_seconds() / 60

                if 0 < minutes_until_start <= PREGAME_REFRESH_WINDOW_MINUTES:
                    pregame_games.append(game)

            if pregame_games:
                await asyncio.to_thread(fetch_espn_injury_report)

            for game in pregame_games:
                home_abbr = game.get("home_abbreviation")
                visitor_abbr = game.get("visitor_abbreviation")

                for team_abbr in (home_abbr, visitor_abbr):
                    if team_abbr:
                        await asyncio.to_thread(
                            fetch_espn_depth_chart,
                            team_abbr,
                            True
                        )

                print(
                    f"Pregame depth charts refreshed: "
                    f"{visitor_abbr} @ {home_abbr}"
                )

            await asyncio.to_thread(warm_group_rotations)

        except Exception as error:
            print(
                f"Unexpected error refreshing pregame depth charts: {error}"
            )

        await asyncio.sleep(PREGAME_REFRESH_SECONDS)


# =========================================================
# Groups: draft clock and bet settlement
# =========================================================

DRAFT_CLOCK_SECONDS = 1
SETTLEMENT_SECONDS = 30   # slips settle 90 s after a final box score is first seen


def fetch_final_summary(game_id):
    """
    The final ESPN summary for settling bets. Reuses the cached one when the
    games loop already has the final box score; otherwise one ESPN request,
    which is then cached for the Scores tab too.
    """

    cached = get_cached_espn_summary(game_id)
    if cached is not None and summary_is_final(cached):
        return cached

    try:
        response = requests.get(
            "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary",
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            params={"event": game_id},
            timeout=10
        )
        response.raise_for_status()
        data = response.json()
        if summary_is_final(data):
            store_summary(game_id, data)
        return data
    except (requests.exceptions.RequestException, ValueError) as error:
        print(f"Bluff: could not load the final box score for game {game_id}: {error}")
        return None


GAME_UPDATES_SECONDS = 7
NBA_DATA_TICK_SECONDS = 5


async def nba_data_loop():
    """
    Slow-changing NBA data (rosters, league stats, player histories, news):
    one small fetch per tick, so requests stay spread out. Also records
    standout performances from final box scores already in memory.
    """

    try:
        count = await asyncio.to_thread(nba_data.load_from_db, SessionLocal)
        print(f"Bluff: loaded {count} saved NBA data entries.")
    except Exception as error:
        print(f"Bluff: couldn't load saved NBA data: {error}")

    while True:
        try:
            await asyncio.to_thread(nba_data.tick)
            await asyncio.to_thread(nba_data.scan_standouts, SessionLocal)
            await asyncio.to_thread(nba_data.flush)   # batched, compressed; only when the database is awake or it's been a while
            resource_usage.sample()
            await asyncio.to_thread(resource_usage.poll_providers)
            await asyncio.to_thread(resource_usage.save_due, SessionLocal)
        except Exception as error:
            print(f"Unexpected NBA data error: {error}")

        await asyncio.sleep(NBA_DATA_TICK_SECONDS)


async def game_updates_loop():
    """
    Every few seconds: look at the games already in memory for quarter ends,
    overtime and finals on games people follow, then send those updates.
    Runs apart from the scoreboard refresh so sending email never slows scores.
    """

    gate = db_quiet.gate("game_updates", GAME_UPDATES_SECONDS)
    while True:
        try:
            live, just_final = db_quiet.game_signals(games_cache)
            if gate.due(live or just_final):   # nothing to record between games: let the database sleep
                await asyncio.to_thread(game_updates.process, list(games_cache), SessionLocal)
                gate.ran()
        except Exception as error:
            print(f"Unexpected game updates error: {error}")

        await asyncio.sleep(GAME_UPDATES_SECONDS)


FOLLOW_ALERTS_SECONDS = 20
SPORTSROOM_SECONDS = 600


async def follow_alerts_loop():
    """Every 20 seconds: alerts people turned on for teams and players they follow (cached data only)."""

    gate = db_quiet.gate("follow_alerts", FOLLOW_ALERTS_SECONDS)
    seen = {"inputs": None}
    while True:
        try:
            live, just_final = db_quiet.game_signals(games_cache)
            inputs = follow_alerts.input_signature()           # news and injury report, from memory
            changed = inputs != seen["inputs"]
            if gate.due(live or just_final or changed):
                await asyncio.to_thread(follow_alerts.run, SessionLocal, list(games_cache))
                gate.ran()
                seen["inputs"] = inputs
        except Exception as error:
            print(f"Unexpected follow alerts error: {error}")

        await asyncio.sleep(FOLLOW_ALERTS_SECONDS)


async def sportsroom_loop():
    """Every 10 minutes: look for NBA stories in Bluff's own caches and draft the best ones
    for review in the Content Studio. Nothing is ever published automatically."""

    await asyncio.sleep(90)   # let the caches warm up after a restart
    gate = db_quiet.gate("sportsroom", SPORTSROOM_SECONDS - 5)
    seen = {"news": None}
    while True:
        try:
            live, just_final = db_quiet.game_signals(games_cache)
            news = nba_data.stamp("news")
            if gate.due(live or just_final or news != seen["news"]):
                with SessionLocal() as db:
                    await asyncio.to_thread(sportsroom_service.run_detection, db)
                gate.ran()
                seen["news"] = news
        except Exception as error:
            print(f"Unexpected Sportsroom error: {error}")

        await asyncio.sleep(60)   # the gate keeps the 10-minute pace


async def draft_clock_loop():
    """Every second: expire turns whose 60 seconds ran out and close drafts at tipoff."""

    while True:
        try:
            await asyncio.to_thread(advance_due_drafts, SessionLocal, True)   # skips the database when no draft is due
        except Exception as error:
            print(f"Unexpected draft clock error: {error}")

        await asyncio.sleep(DRAFT_CLOCK_SECONDS)


async def settlement_loop():
    """Every 30 seconds: settle bets on games that have gone final (and auto-claim old slips)."""

    from realtime import hub

    gate = db_quiet.gate("settlement", SETTLEMENT_SECONDS)
    while True:
        try:
            _live, just_final = db_quiet.game_signals(games_cache)
            if gate.due(just_final):          # bets settle after a game ends; otherwise hourly (old slips)
                await asyncio.to_thread(settlement.settle_due, SessionLocal, hub.notify)
                gate.ran()
        except Exception as error:
            print(f"Unexpected settlement error: {error}")

        await asyncio.sleep(SETTLEMENT_SECONDS)


# =========================================================
# FastAPI Lifespan
# =========================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    try:
        import activity as activity_module
        with SessionLocal() as db:
            activity_module.ensure_tracking_marker(db)    # admin Analytics: when activity tracking began
    except Exception as exc:  # noqa: BLE001
        print(f"Activity marker: {exc}")
    try:
        # Sportsroom: the first start of this version begins detection from a clean slate (only what
        # happens from now on is news), and stories past their expiry leave the site right away.
        with SessionLocal() as db:
            from sportsroom import detect as sportsroom_detect
            started = sportsroom_detect.ensure_baseline(db)
            sportsroom_service.expire_stories(db)
            db.commit()
            filled = sportsroom_service.backfill_art(db)
            db.commit()
            if filled:
                print(f"Sportsroom: added graphics to {len(filled)} earlier stories")
            if started:
                print(f"Sportsroom fresh start at {started['at']}: {started['events']} waiting events and "
                      f"{started['drafts']} unreviewed drafts set aside")
    except Exception as error:   # noqa: BLE001  never block startup
        print(f"Sportsroom startup check failed: {error}")
    game_data.configure(
        games=lambda: list(games_cache),
        props=build_player_props,
        summary=fetch_final_summary
    )
    account_jobs_task = asyncio.create_task(account_jobs_loop())
    draft_clock_task = asyncio.create_task(draft_clock_loop())
    settlement_task = asyncio.create_task(settlement_loop())
    follow_alerts_task = asyncio.create_task(follow_alerts_loop())
    sportsroom_task = asyncio.create_task(sportsroom_loop())
    game_updates_task = asyncio.create_task(game_updates_loop())
    nba_data.configure(
        games=lambda: list(games_cache),
        standings=lambda: list(standings_cache),
        depth_charts=lambda: dict(depth_charts_cache),
        session_factory=SessionLocal,
    )
    # The Sportsroom reads the same caches (no extra providers or paid calls): ESPN's league injury
    # report, refreshed here if it's older than the Sportsroom allows, and PropLine's lineups.
    nba_data._providers["injury_feed"] = sportsroom_injury_feed
    nba_data._providers["lineups"] = lambda: (list(lineups_cache), lineups_last_updated)
    nba_data_task = asyncio.create_task(nba_data_loop())
    games_task = asyncio.create_task(refresh_games_loop())
    standings_task = asyncio.create_task(refresh_standings_loop())
    players_task = asyncio.create_task(refresh_players_loop())
    lineups_task = asyncio.create_task(refresh_lineups_loop())
    player_props_task = asyncio.create_task(
        refresh_player_props_loop()
    )
    depth_charts_task = asyncio.create_task(
        refresh_depth_charts_loop()
    )
    pregame_depth_charts_task = asyncio.create_task(
        refresh_pregame_depth_charts_loop()
    )

    yield

    for task in (
        account_jobs_task,
        draft_clock_task,
        settlement_task,
        follow_alerts_task,
        sportsroom_task,
        game_updates_task,
        nba_data_task,
        games_task,
        standings_task,
        players_task,
        lineups_task,
        player_props_task,
        depth_charts_task,
        pregame_depth_charts_task
    ):
        task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            pass

    # Shutting down (a deploy, or Render stopping the instance): save what's waiting, in one batch.
    try:
        nba_data.flush(force=True)
        resource_usage.save_due(SessionLocal, force=True)
    except Exception as error:  # noqa: BLE001
        print(f"Bluff: couldn't save on shutdown: {error}")


app = FastAPI(lifespan=lifespan)

app.include_router(accounts_router)


# Added before CORS so CORS wraps it: a "busy" 503 still carries CORS headers (no "Failed to fetch").
from concurrency import ConcurrencyLimit
app.add_middleware(ConcurrencyLimit)
# Innermost: database use inside a request counts as a person's (db_quiet lets idle background jobs sleep).
app.add_middleware(db_quiet.RequestMarker)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5500",
        "http://127.0.0.1:5500",
        "https://bluff-e0dp.onrender.com",
        "https://bluffsports.app",
        "https://www.bluffsports.app",
    ],
    # Any local port, e.g. when VS Code Live Server moves to 5501.
    allow_origin_regex=r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)

# =========================================================
# General Routes
# =========================================================

@app.get("/")
def home():
    return {"message": "Welcome to Bluff"}


@app.get("/api/health")
def health():
    """Lightweight endpoint for an uptime ping (keeps the free server awake)."""
    return {"ok": True}


@app.get("/about")
def about():
    return {
        "project": "Bluff",
        "purpose": (
            "At its core, the site is a clean home base for following the NBA—"
            "tracking game slates, viewing player and team stats, checking lines, "
            "and rolling tier-balanced matchups for quick game nights. Whether "
            "you are diving into stat comparisons or just checking tonight's action, "
            "it is designed to keep the game front and center without clutter."
        ),
        "status": "in development"
    }


@app.get("/api/provider-status")   # admins only: calls a keyed or rate-limited provider on every request
def provider_status(_admin=_Depends(admin_user)):
    response = requests.get(
        f"{api_sports_base_url.rstrip('/')}/status",
        headers=api_sports_headers,
        timeout=10
    )

    response.raise_for_status()

    return response.json()


# =========================================================
# Games
# =========================================================

@app.get("/api/games/test")   # admins only: calls a keyed or rate-limited provider on every request
def test_games(_admin=_Depends(admin_user)):
    games = fetch_games()

    return {
        "count": len(games),
        "games": games
    }


# /api/games is the most requested route (every open tab polls it), so its JSON is built once
# per refresh, not per request, and an unchanged list is answered with 304 Not Modified.
_games_json = {"stale": True, "body": b"[]", "etag": '"0"'}


@app.get("/api/games")
def get_games(request: Request):
    import hashlib
    import json as _json
    from fastapi.encoders import jsonable_encoder
    if _games_json["stale"]:
        body = _json.dumps(jsonable_encoder(list(games_cache)), separators=(",", ":")).encode()
        _games_json.update(body=body, etag=f'"{hashlib.sha1(body).hexdigest()[:16]}"', stale=False)
    headers = {"ETag": _games_json["etag"], "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == _games_json["etag"]:
        return Response(status_code=304, headers=headers)
    return Response(content=_games_json["body"], media_type="application/json", headers=headers)


# =========================================================
# Live Game Data
# =========================================================

def get_game_summary_or_404(game_id):
    summary = get_cached_espn_summary(game_id)

    if summary is None:
        raise HTTPException(
            status_code=404,
            detail=(
                "No cached ESPN summary is available for this game yet. "
                "The game may not be live, or its summary has not loaded."
            )
        )

    return summary


@app.get("/api/games/{game_id}/summary")
def get_game_summary(game_id: str):
    """
    Return the complete cached ESPN summary.

    This does not make another ESPN request.
    """

    summary = get_game_summary_or_404(game_id)

    return {
        "game_id": game_id,
        "last_updated": get_espn_summary_last_updated(game_id),
        "summary": summary
    }


@app.get("/api/games/{game_id}/plays")
def get_game_plays(game_id: str):
    """Return cached play-by-play for a game."""

    summary = get_game_summary_or_404(game_id)

    plays = extract_espn_plays(summary)

    return {
        "game_id": game_id,
        "last_updated": get_espn_summary_last_updated(game_id),
        "count": len(plays),
        "plays": plays
    }


@app.get("/api/games/{game_id}/live-stats")
def get_game_live_stats(game_id: str):
    """Return cached live player box scores for a game."""

    summary = get_game_summary_or_404(game_id)

    teams = extract_espn_player_stats(summary)

    return {
        "game_id": game_id,
        "last_updated": get_espn_summary_last_updated(game_id),
        "team_count": len(teams),
        "teams": teams
    }


@app.get("/api/games/{game_id}/live-data")
def get_game_live_data(game_id: str):
    """
    Return both play-by-play and live player statistics.

    Both are extracted from the same cached ESPN summary.
    """

    summary = get_game_summary_or_404(game_id)

    plays = extract_espn_plays(summary)
    teams = extract_espn_player_stats(summary)

    return {
        "game_id": game_id,
        "last_updated": get_espn_summary_last_updated(game_id),
        "plays": {
            "count": len(plays),
            "items": plays
        },
        "player_stats": {
            "team_count": len(teams),
            "teams": teams
        }
    }


# =========================================================
# Standings
# =========================================================

@app.get("/api/standings/test")   # admins only: calls a keyed or rate-limited provider on every request
def test_standings(_admin=_Depends(admin_user)):
    standings = fetch_standings()

    return {
        "count": len(standings),
        "standings": standings
    }


@app.get("/api/standings")
def get_standings():
    return standings_cache


# =========================================================
# Cache Status
# =========================================================

@app.get("/api/cache-status")
def cache_status():
    return {
        "games": {
            "loaded": len(games_cache) > 0,
            "count": len(games_cache),
            "last_updated": games_last_updated
        },
        "standings": {
            "loaded": len(standings_cache) > 0,
            "count": len(standings_cache),
            "last_updated": standings_last_updated
        },
        "players": {
            "loaded": len(players_cache) > 0,
            "count": len(players_cache),
            "last_updated": players_last_updated
        },
        "player_stats": {
            "cached_players": len(player_stats_cache)
        },
        "lineups": {
            "loaded": len(lineups_cache) > 0,
            "count": len(lineups_cache),
            "last_updated": lineups_last_updated
        },
        "live_summaries": get_summary_cache_status()
    }


# =========================================================
# PropLine Players
# =========================================================

@app.get("/api/players/test")   # admins only: calls a keyed or rate-limited provider on every request
def test_propline_players(_admin=_Depends(admin_user)):
    if not propline_api_key:
        raise HTTPException(
            status_code=500,
            detail="PROPLINE_API_KEY is missing from the environment."
        )

    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/players/ids",
        headers=propline_headers,
        timeout=20
    )

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError:
        raise HTTPException(
            status_code=response.status_code,
            detail="PropLine player request failed."
        )

    return response.json()


@app.get("/api/players")
def get_players():
    return players_cache


@app.get("/api/lineups")
def get_lineups():
    return lineups_cache

@app.get("/api/groups/eligible-players")
def get_eligible_group_players(debug: bool = False):
    """
    Return five ESPN depth-chart starters and three rotation
    players per team during the Groups pick window.

    Add ?debug=true to see, per team, which players were excluded
    and why (injury, no PropLine match, no usable minutes).
    """

    eligible_players = []
    team_diagnostics = []
    now = datetime.now(timezone.utc)

    for game in list(games_cache):
        players, diagnostics = get_game_eligible_players(game, now)
        eligible_players.extend(players)
        team_diagnostics.extend(diagnostics)

    response = {
        "count": len(eligible_players),
        "players": eligible_players
    }

    if debug:
        response["diagnostics"] = team_diagnostics

    return response


@app.get("/api/players/stats-test")   # admins only: calls a keyed or rate-limited provider on every request
def test_player_stats(_admin=_Depends(admin_user)):
    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/players/Nikola%20Jokic/games",
        headers=propline_headers,
        params={
            "limit": 5,
            "season": "2026-27"
        },
        timeout=20
    )

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError:
        raise HTTPException(
            status_code=response.status_code,
            detail="PropLine player stats request failed."
        )

    return response.json()


@app.get("/api/lineups/test")   # admins only: calls a keyed or rate-limited provider on every request
def test_propline_lineups(_admin=_Depends(admin_user)):
    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/lineups",
        headers=propline_headers,
        timeout=20
    )

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError:
        raise HTTPException(
            status_code=response.status_code,
            detail="PropLine lineup request failed."
        )

    return response.json()


# =========================================================
# Lineup Matching
# =========================================================

@app.get("/api/games/matching-test")
def test_matching_games():
    matches = []

    for espn_game in games_cache:
        espn_teams = {
            espn_game["home_abbreviation"],
            espn_game["visitor_abbreviation"]
        }

        for lineup_game in lineups_cache:
            lineup_teams = {
                team["team_abbr"]
                for team in lineup_game.get("teams", [])
            }

            if (
                espn_teams == lineup_teams
                and espn_game["date"] == lineup_game["game_date"]
            ):
                matches.append({
                    "espn": {
                        "id": espn_game["id"],
                        "date": espn_game["date"],
                        "home_team": espn_game["home_team"],
                        "visitor_team": espn_game["visitor_team"]
                    },
                    "propline": {
                        "event_id": lineup_game["event_id"],
                        "game_date": lineup_game["game_date"],
                        "source_game_id": lineup_game.get("source_game_id")
                    },
                    "ids_match": (
                        str(espn_game["id"])
                        == str(lineup_game["event_id"])
                    ),
                    "dates_match": (
                        espn_game["date"] == lineup_game["game_date"]
                    )
                })

    return {
        "count": len(matches),
        "matches": matches
    }


@app.get("/api/games/{game_id}/lineups-test")
def test_game_lineups(game_id: str):
    game = next(
        (game for game in games_cache if game["id"] == game_id),
        None
    )

    if not game:
        raise HTTPException(
            status_code=404,
            detail="Game not found."
        )

    lineup_game = find_matching_lineup(game)

    if not lineup_game:
        raise HTTPException(
            status_code=404,
            detail="No lineup data available for this game."
        )

    teams = {
        team["team_abbr"]: get_team_lineup(team)
        for team in lineup_game.get("teams", [])
    }

    return {
        "game": game,
        "lineups": {
            "home": teams.get(game["home_abbreviation"]),
            "visitor": teams.get(game["visitor_abbreviation"])
        }
    }


@app.get("/api/games/{game_id}/lineups")
def get_game_lineups(game_id: str):
    game = next(
        (game for game in games_cache if game["id"] == game_id),
        None
    )

    if not game:
        raise HTTPException(
            status_code=404,
            detail="Game not found."
        )

    lineup_game = find_matching_lineup(game)

    if not lineup_game:
        raise HTTPException(
            status_code=404,
            detail="No lineup data available for this game."
        )

    teams = {
        team["team_abbr"]: get_team_lineup(team)
        for team in lineup_game.get("teams", [])
    }

    lineups = {
        "home": teams.get(game["home_abbreviation"]),
        "visitor": teams.get(game["visitor_abbreviation"])
    }

    for team_lineup in lineups.values():
        if team_lineup is None:
            continue

        for group in ("starters", "bench"):
            for player in team_lineup[group]:
                try:
                    player["recent_stats"] = fetch_player_stats(
                        player["player_id"]
                    )
                except (
                    ValueError,
                    requests.exceptions.RequestException
                ):
                    player["recent_stats"] = None

    return {
        "game": game,
        "lineups": lineups
    }


@app.get("/api/player-props/test")   # admins only: calls a keyed or rate-limited provider on every request
def test_player_props(_admin=_Depends(admin_user)):
    try:
        return fetch_player_props()

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    except requests.exceptions.RequestException:
        raise HTTPException(
            status_code=502,
            detail="Failed to retrieve player props from PropLine."
        )


def get_eligible_lineup_players(game):
    """Return five starters and the next three bench players per team."""

    eligible_teams = []

    for team in game.get("teams", []):
        # A team must have an expected or confirmed lineup.
        if team.get("status") not in ("confirmed", "expected"):
            continue

        players = team.get("players", [])

        starters = [
            player for player in players
            if player.get("role") == "starter"
            and player.get("status") in ("confirmed", "expected")
        ]

        bench = [
            player for player in players
            if player.get("role") == "bench"
            and player.get("status") in ("confirmed", "expected")
        ]

        # Keep the five starters first, followed by up to three bench players.
        selected_players = starters[:5] + bench[:3]

        eligible_teams.append({
            "team": team.get("team"),
            "team_abbr": team.get("team_abbr"),
            "status": team.get("status"),
            "players": selected_players
        })

    return eligible_teams


# Players can be previewed (no odds) this far ahead of tipoff. Each new
# team rotation may look up bench minutes on PropLine (cached for 24 hours),
# so the preview stays close to game day to protect the daily request limit.
PREVIEW_HOURS = 24


@app.get("/api/games/{game_id}/eligible-players")
def get_game_preview_players(game_id: str):
    """
    Each team's expected eligible players for one game, before or after
    lines open. Never includes odds: betting stays closed until the pick
    window opens, and picks are validated against /api/player-props.
    """

    game = next((g for g in list(games_cache) if str(g.get("id")) == str(game_id)), None)

    if not game:
        raise HTTPException(status_code=404, detail="Game not found.")

    now = datetime.now(timezone.utc)
    start = parse_utc_datetime(game.get("scheduled_start"))

    if start is None:
        raise HTTPException(status_code=404, detail="This game has no start time yet.")

    opens = start - timedelta(hours=4)
    closes = start + timedelta(minutes=3)
    over = game.get("postponed") or game.get("status_state") == "final"
    window = "closed" if over or now > closes else "open" if now >= opens else "upcoming"
    in_range = window != "closed" and start - now <= timedelta(hours=PREVIEW_HOURS)

    players = []

    if in_range:
        try:
            eligible, _ = get_game_eligible_players(game, now, ignore_window=True)
        except Exception as error:
            print(f"Bluff: could not build the player preview for game {game_id}: {error}")
            eligible = []

        players = [
            {
                "player_id": player["player_id"],
                "player_name": player["player_name"],
                "espn_athlete_id": player["espn_athlete_id"],
                "team": player["team"],
                "team_abbr": player["team_abbr"],
                "position": player["position"],
                "role": player["role"],
                "status": player["status"],
                "average_minutes": player["average_minutes"],
                "props": {}
            }
            for player in eligible
        ]

    return {
        "espn_game_id": str(game.get("id")),
        "window": window,
        "lines_open_at": opens.isoformat().replace("+00:00", "Z"),
        "picks_close_at": closes.isoformat().replace("+00:00", "Z"),
        "preview_available": in_range,
        "preview_hours": PREVIEW_HOURS,
        "players": players
    }


@app.get("/api/player-props")
def get_player_props(debug: bool = False):
    """
    DraftKings props for each game's ESPN eligible players.

    Add ?debug=true to also see how each PropLine event was matched
    to an ESPN game: {"events": [...], "diagnostics": [...]}.
    """

    try:
        if debug:
            results, diagnostics = build_player_props(include_diagnostics=True)
            return {"events": results, "diagnostics": diagnostics}

        return build_player_props()

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    except requests.exceptions.RequestException:
        raise HTTPException(
            status_code=502,
            detail="Failed to retrieve player props from PropLine."
        )


# =========================================================
# Historical Player Stats
# =========================================================

@app.get("/api/players/{player_id}/stats-test")   # admins only: calls a keyed or rate-limited provider on every request
def test_player_stats_by_id(player_id: str, _admin=_Depends(admin_user)):
    player = next(
        (
            player for player in players_cache
            if player.get("player_id") == player_id
        ),
        None
    )

    if not player:
        raise HTTPException(
            status_code=404,
            detail="Player not found."
        )

    player_name = quote(player["name"], safe="")

    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/players/{player_name}/games",
        headers=propline_headers,
        params={
            "limit": 5,
            "season": "2026-27"
        },
        timeout=20
    )

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError:
        raise HTTPException(
            status_code=response.status_code,
            detail="PropLine player stats request failed."
        )

    return response.json()


@app.get("/api/players/{player_id}/stats")   # admins only: calls a keyed or rate-limited provider on every request
def get_player_stats(player_id: str, _admin=_Depends(admin_user)):
    try:
        return fetch_player_stats(player_id)

    except ValueError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error)
        )

    except requests.exceptions.RequestException:
        raise HTTPException(
            status_code=502,
            detail="Failed to retrieve player stats from PropLine."
        )


# Registered last so /api/groups/eligible-players (above) keeps matching
# before the groups router's /api/groups/{group_id}.
app.include_router(groups_router)
import announcements as announcements_module  # noqa: E402
import referrals as referrals_module  # noqa: E402
app.include_router(referrals_module.router)
import matchups as matchups_module  # noqa: E402
app.include_router(matchups_module.router)
import advanced as advanced_module  # noqa: E402
app.include_router(advanced_module.router)
import admin_analytics as admin_analytics_module  # noqa: E402
app.include_router(admin_analytics_module.router)
import billing as billing_module  # noqa: E402
app.include_router(billing_module.router)
app.include_router(announcements_module.router)
app.include_router(predictions_router)
app.include_router(game_updates.router)
app.include_router(game_views.router)
app.include_router(nba_data.router)
app.include_router(nba_compare.router)
app.include_router(headshots.router)
app.include_router(user_settings.router)
app.include_router(social.router)
app.include_router(promos.router)
app.include_router(slips.router)
app.include_router(sportsroom_api.router)
