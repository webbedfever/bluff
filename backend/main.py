
import asyncio
import os
import time
import requests
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
from fastapi import FastAPI, HTTPException
from dotenv import load_dotenv
from contextlib import asynccontextmanager
from fastapi.middleware.cors import CORSMiddleware
from espn_provider import (
    fetch_espn_games,
    fetch_espn_standings,
    get_cached_espn_summary,
    get_espn_summary_last_updated,
    get_summary_cache_status,
    extract_espn_plays,
    extract_espn_player_stats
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
            "markets": (
                "player_points,"
                "player_rebounds,"
                "player_assists,"
                "player_steals,"
                "player_blocks"
            ),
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

    games_cache.clear()
    games_cache.extend(games)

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

    players_cache.clear()
    players_cache.extend(players)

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

    # Check whether the cached depth chart is still fresh.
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

    except requests.exceptions.RequestException as error:
        print(
            f"Failed to retrieve ESPN depth chart for "
            f"{team_abbr}: {error}"
        )
        return cached_chart

    except requests.exceptions.RequestException as error:
        print(f"Failed to retrieve ESPN depth chart for {team_abbr}: {error}")
        return depth_charts_cache.get(team_abbr)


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

    except requests.exceptions.RequestException as error:
        print(f"Failed to retrieve ESPN injury report: {error}")
        return injury_report_cache


def get_injured_player_ids():
    """
    Return ESPN athlete IDs for players listed as Out or Suspension.
    Day-To-Day players remain eligible.
    """
    excluded_statuses = {"out", "suspension"}
    excluded_ids = set()

    injuries = injury_report_cache.get("injuries", [])

    for team in injuries:
        for injury in team.get("injuries", []):
            status = str(injury.get("status", "")).strip().lower()

            if status not in excluded_statuses:
                continue

            athlete = injury.get("athlete", {})
            athlete_id = athlete.get("id")

            if athlete_id is not None:
                excluded_ids.add(str(athlete_id))

    return excluded_ids

def get_espn_depth_chart_players(team_abbr):
    """
    Extract unique players from a team's ESPN depth chart.

    Returns players in depth-chart order, with their ESPN athlete IDs.
    Players listed as Out or Suspension are excluded.
    """

    depth_chart_data = depth_charts_cache.get(team_abbr)

    if not depth_chart_data:
        return []

    depth_chart = depth_chart_data.get("depthchart", [])

    if not depth_chart:
        return []

    positions = depth_chart[0].get("positions", {})
    excluded_ids = get_injured_player_ids()

    players = []
    seen_ids = set()

    for position, position_data in positions.items():
        athletes = position_data.get("athletes", [])

        for rank, athlete in enumerate(athletes):
            athlete_id = str(athlete.get("id", ""))

            if not athlete_id or athlete_id in seen_ids:
                continue

            if athlete_id in excluded_ids:
                continue

            seen_ids.add(athlete_id)

            players.append({
                "espn_athlete_id": athlete_id,
                "name": athlete.get("displayName"),
                "position": position,
                "depth_rank": rank + 1,
                "starter": rank == 0
            })

    return players

def get_espn_starters(team_abbr):
    """
    Select five unique starters from the team's depth chart.

    Takes the first available player at each position, then
    fills any missing spots using the next available depth-chart players.
    """

    players = get_espn_depth_chart_players(team_abbr)

    starters = []
    seen_ids = set()

    # First choice: top player at each position.
    for player in players:
        if player["starter"] and player["espn_athlete_id"] not in seen_ids:
            starters.append(player)
            seen_ids.add(player["espn_athlete_id"])

    # Fill any remaining spots with the next available players.
    for player in players:
        if len(starters) >= 5:
            break

        athlete_id = player["espn_athlete_id"]

        if athlete_id not in seen_ids:
            starters.append(player)
            seen_ids.add(athlete_id)

    return starters[:5]

def get_espn_eight_player_rotation(team_abbr):
    """
    Return five ESPN depth-chart starters and three rotation players.

    The three additional players are selected by average minutes
    across their last five completed games.
    """

    depth_chart_players = get_espn_depth_chart_players(team_abbr)

    if not depth_chart_players:
        return []

    starters = get_espn_starters(team_abbr)

    if len(starters) < 5:
        print(
            f"Only found {len(starters)} starters for {team_abbr}. "
            "Skipping incomplete rotation."
        )
        return []

    starter_ids = {
        player["espn_athlete_id"]
        for player in starters
    }

    bench_candidates = [
        player for player in depth_chart_players
        if player["espn_athlete_id"] not in starter_ids
    ]

    # Rank non-starters by their recent playing time.
    for player in bench_candidates:
        try:
            player["average_minutes"] = get_player_minutes(
                player["espn_athlete_id"]
            )
        except (
            requests.exceptions.RequestException,
            ValueError,
            KeyError,
            TypeError
        ) as error:
            print(
                f"Could not retrieve minutes for "
                f"{player.get('name')}: {error}"
            )
            player["average_minutes"] = None

    bench_candidates = [
        player for player in bench_candidates
        if player.get("average_minutes") is not None
    ]

    bench_candidates.sort(
        key=lambda player: player["average_minutes"],
        reverse=True
    )

    selected_bench = bench_candidates[:3]

    # Label each player's role.
    for player in starters:
        player["role"] = "starter"

    for player in selected_bench:
        player["role"] = "bench"

    return starters + selected_bench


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


def get_player_minutes(espn_athlete_id):
    """
    Get a player's average minutes across their last five completed games.

    Matches ESPN athlete IDs to PropLine player IDs using the
    PropLine player directory. Results are cached for 24 hours.
    """

    espn_athlete_id = str(espn_athlete_id)

    player = next(
        (
            player for player in players_cache
            if str(player.get("espn_athlete_id")) == espn_athlete_id
        ),
        None
    )

    if not player:
        return None

    player_id = player.get("player_id")

    if not player_id:
        return None

    cached_minutes = player_minutes_cache.get(player_id)
    last_updated = player_minutes_last_updated.get(player_id)

    if cached_minutes is not None and last_updated is not None:
        age = time.time() - last_updated

        if age < PLAYER_MINUTES_CACHE_SECONDS:
            return cached_minutes

    stats = fetch_player_stats(player_id)

    minutes = (
        stats.get("last_5", {})
        .get("averages", {})
        .get("minutes")
    )

    player_minutes_cache[player_id] = minutes
    player_minutes_last_updated[player_id] = time.time()

    return minutes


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

        except Exception as error:
            print(
                f"Unexpected error refreshing ESPN depth charts: {error}"
            )

        await asyncio.sleep(DEPTH_CHART_REFRESH_SECONDS)

async def refresh_pregame_depth_charts_loop():
    """
    Refresh both teams' depth charts every five minutes,
    starting 40 minutes before tipoff.

    Stop refreshing once the game starts.
    """

    while True:
        try:
            now = datetime.now(timezone.utc)

            for game in games_cache:
                # Only consider games that have not started.
                if game.get("status_state") != "scheduled":
                    continue

                # Skip postponed games.
                if game.get("postponed"):
                    continue

                scheduled_start = datetime.fromisoformat(
                    game["scheduled_start"].replace("Z", "+00:00")
                )

                minutes_until_start = (
                    scheduled_start - now
                ).total_seconds() / 60

                # Only refresh within the 40-minute pregame window.
                if not (
                    0 < minutes_until_start <= PREGAME_REFRESH_WINDOW_MINUTES
                ):
                    continue

                home_abbr = game.get("home_abbreviation")
                visitor_abbr = game.get("visitor_abbreviation")

                if home_abbr:
                    await asyncio.to_thread(
                        fetch_espn_depth_chart,
                        home_abbr,
                        True
                    )

                if visitor_abbr:
                    await asyncio.to_thread(
                        fetch_espn_depth_chart,
                        visitor_abbr,
                        True
                    )

                print(
                    f"Pregame depth charts refreshed: "
                    f"{visitor_abbr} @ {home_abbr}"
                )

        except Exception as error:
            print(
                f"Unexpected error refreshing pregame depth charts: {error}"
            )

        await asyncio.sleep(PREGAME_REFRESH_SECONDS)

# =========================================================
# FastAPI Lifespan
# =========================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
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


app = FastAPI(lifespan=lifespan)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5500",
        "http://127.0.0.1:5500",
        "https://bluff-e0dp.onrender.com",
        "https://bluffsportsapp.com",
        "https://www.bluffsportsapp.com",
    ],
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


@app.get("/api/provider-status")
def provider_status():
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

@app.get("/api/games/test")
def test_games():
    games = fetch_games()

    return {
        "count": len(games),
        "games": games
    }


@app.get("/api/games")
def get_games():
    return games_cache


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

@app.get("/api/standings/test")
def test_standings():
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

@app.get("/api/players/test")
def test_propline_players():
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
def get_eligible_group_players():
    """
    Return five ESPN depth-chart starters and three rotation
    players per team during the Groups pick window.
    """

    eligible_players = []
    now = datetime.now(timezone.utc)

    for game in games_cache:
        if game.get("postponed"):
            continue

        if game.get("status_state") == "final":
            continue

        scheduled_start = game.get("scheduled_start")

        if not scheduled_start:
            continue

        try:
            game_start = datetime.fromisoformat(
                scheduled_start.replace("Z", "+00:00")
            )

            if game_start.tzinfo is None:
                game_start = game_start.replace(
                    tzinfo=timezone.utc
                )

        except (TypeError, ValueError):
            continue

        # Picks open four hours before tipoff and close
        # three minutes after tipoff.
        if now < game_start - timedelta(hours=4):
            continue

        if now > game_start + timedelta(minutes=3):
            continue

        # Get both teams from the ESPN depth-chart system.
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

            # Build the team's eight-player rotation.
            rotation = get_espn_eight_player_rotation(
                team_abbr
            )

            if not rotation:
                print(
                    f"No eligible ESPN rotation found for "
                    f"{team_abbr}"
                )
                continue

            # Match ESPN athlete IDs to PropLine player IDs.
            for player in rotation:
                espn_id = str(player.get("espn_athlete_id"))

                propline_player = next(
                    (
                        p for p in players_cache
                        if str(p.get("espn_athlete_id")) == espn_id
                    ),
                    None
                )

                if not propline_player:
                    print(
                        f"No PropLine match found for "
                        f"{player.get('name')} ({espn_id})"
                    )
                    continue

                player_id = propline_player.get("player_id")

                if not player_id:
                    continue

                eligible_players.append({
                    "player_id": player_id,
                    "player_name": player.get("name"),
                    "position": player.get("position", "").upper(),
                    "role": player.get("role"),
                    "status": "expected",
                    "team": team.get("team"),
                    "team_abbr": team_abbr,
                    "game_id": game.get("id"),
                    "scheduled_start": scheduled_start,
                    "home_team": game.get("home_team"),
                    "visitor_team": game.get("visitor_team")
                })

    return {
        "count": len(eligible_players),
        "players": eligible_players
    }


@app.get("/api/players/stats-test")
def test_player_stats():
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


@app.get("/api/lineups/test")
def test_propline_lineups():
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


@app.get("/api/player-props/test")
def test_player_props():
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


def build_player_props():
    """Combine eligible lineup players with their available sportsbook props."""

    props_data = fetch_player_props()
    eligible_games = {}

    for lineup_game in lineups_cache:
        event_id = str(lineup_game.get("event_id"))

        eligible_teams = get_eligible_lineup_players(lineup_game)

        eligible_players = {}

        for team in eligible_teams:
            for player in team["players"]:
                player_id = player.get("player_id")

                if player_id:
                    eligible_players[player_id] = {
                        **player,
                        "team": team["team"],
                        "team_abbr": team["team_abbr"]
                    }

        eligible_games[event_id] = {
            "game_date": lineup_game.get("game_date"),
            "teams": eligible_teams,
            "players": eligible_players
        }

    results = []

    for game in props_data:
        event_id = str(game.get("id"))
        lineup_game = eligible_games.get(event_id)

        if not lineup_game:
            continue

        game_players = {
            player_id: {
                "player_id": player_id,
                "player_name": player["player_name"],
                "team": player["team"],
                "team_abbr": player["team_abbr"],
                "position": player.get("position"),
                "role": player.get("role"),
                "status": player.get("status"),
                "props": {}
            }
            for player_id, player in lineup_game["players"].items()
        }

        for bookmaker in game.get("bookmakers", []):
            if bookmaker.get("key") != "draftkings":
                continue

            for market in bookmaker.get("markets", []):

                if market.get("line_type") != "main":
                    continue

                if market.get("key") not in (
                    "player_points",
                    "player_rebounds",
                    "player_assists",
                    "player_steals",
                    "player_blocks"
                ):
                    continue

                for outcome in market.get("outcomes", []):
                    player_id = outcome.get("player_id")
                    player = lineup_game["players"].get(player_id)

                    if not player:
                        continue

                    market_key = market["key"]

                    if market_key not in game_players[player_id]["props"]:
                        game_players[player_id]["props"][market_key] = []

                    game_players[player_id]["props"][market_key].append({
                        "sportsbook": bookmaker.get("title"),
                        "sportsbook_key": bookmaker.get("key"),
                        "book_event_id": bookmaker.get("book_event_id"),
                        "market": market_key,
                        "side": outcome.get("name"),
                        "line": outcome.get("point"),
                        "odds": outcome.get("price"),
                        "book_outcome_id": outcome.get("book_outcome_id")
                    })

        results.append({
            "event_id": event_id,
            "home_team": game.get("home_team"),
            "away_team": game.get("away_team"),
            "commence_time": game.get("commence_time"),
            "players": list(game_players.values())
        })

    return results


@app.get("/api/player-props")
def get_player_props():
    try:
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

@app.get("/api/players/{player_id}/stats-test")
def test_player_stats_by_id(player_id: str):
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


@app.get("/api/players/{player_id}/stats")
def get_player_stats(player_id: str):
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
