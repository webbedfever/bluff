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
# Refresh Settings
# =========================================================

GAMES_REFRESH_SECONDS = 7
STANDINGS_REFRESH_SECONDS = 300
PLAYERS_REFRESH_SECONDS = 86400
LINEUPS_REFRESH_SECONDS = 60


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


# =========================================================
# Fetch and Cache Data
# =========================================================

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
        params={
            "limit": 100
        },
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
        "steals"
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
            "note": "Based on the available PropLine game-log archive, not the player's full career."
        }
    }

    player_stats_last_updated[player_id] = datetime.now().isoformat()

    return player_stats_cache[player_id]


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


# =========================================================
# FastAPI Lifespan
# =========================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    games_task = asyncio.create_task(refresh_games_loop())
    standings_task = asyncio.create_task(refresh_standings_loop())
    players_task = asyncio.create_task(refresh_players_loop())
    lineups_task = asyncio.create_task(refresh_lineups_loop())

    yield

    for task in (
        games_task,
        standings_task,
        players_task,
        lineups_task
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

        if now > game_start + timedelta(minutes=3):
            continue

        lineup_game = find_matching_lineup(game)

        if not lineup_game:
            continue

        for team in lineup_game.get("teams", []):
            if team.get("status") not in ("expected", "confirmed"):
                continue

            for player in team.get("players", []):
                if player.get("role") not in ("starter", "bench"):
                    continue

                if team.get("status") not in ("expected", "confirmed"):
                    continue

                eligible_players.append({
                    "player_id": player.get("player_id"),
                    "player_name": player.get("player_name"),
                    "position": player.get("position"),
                    "role": player.get("role"),
                    "team": team.get("team"),
                    "team_abbr": team.get("team_abbr"),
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
