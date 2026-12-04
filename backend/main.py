
import asyncio
import os
import requests
from datetime import datetime
from urllib.parse import quote
from fastapi import FastAPI, HTTPException
from dotenv import load_dotenv
from contextlib import asynccontextmanager
from fastapi.middleware.cors import CORSMiddleware
from espn_provider import fetch_espn_games, fetch_espn_standings


load_dotenv()


# API-Sports credentials (kept for the provider-status endpoint)
api_sports_key = os.getenv("API_SPORTS_KEY")

api_sports_base_url = "https://v2.nba.api-sports.io"

api_sports_headers = {
    "x-apisports-key": api_sports_key
}


# PropLine credentials
propline_api_key = os.getenv("PROPLINE_API_KEY")
propline_base_url = "https://api.prop-line.com/v1"

propline_headers = {
    "X-API-Key": propline_api_key
}


# Cached NBA games
games_cache = []
games_last_updated = None


# Cached NBA standings
standings_cache = []
standings_last_updated = None


# Cached PropLine players
players_cache = []
players_last_updated = None


# Cached PropLine player stats
player_stats_cache = {}
player_stats_last_updated = {}


# Cached PropLine lineups
lineups_cache = []
lineups_last_updated = None


# ---------- Fetch and Cache Data ----------

def fetch_games():
    global games_last_updated

    games = fetch_espn_games()

    # Update cache only after successful fetch and parsing
    games_cache.clear()
    games_cache.extend(games)

    games_last_updated = datetime.now().isoformat()

    return games_cache


def fetch_standings():
    global standings_last_updated

    standings = fetch_espn_standings()

    # Update cache only after successful fetch and parsing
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

    # Update cache only after successful fetch and validation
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

    # Update cache only after successful fetch and validation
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
    # Check whether we already have recent stats for this player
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
            "limit": 5,
            "season": "2026-27"
        },
        timeout=20
    )

    response.raise_for_status()

    stats_data = response.json()
    games = stats_data.get("games", [])

    completed_games = [
        game for game in games
        if game.get("status") == "final"
    ][:5]

    stat_averages = {}

    for stat in ("points", "rebounds", "assists"):
        values = [
            game["stats"][stat]
            for game in completed_games
            if game.get("stats", {}).get(stat) is not None
        ]

        stat_averages[stat] = (
            round(sum(values) / len(values), 1)
            if values else None
        )

    player_stats_cache[player_id] = {
        "player_name": player["name"],
        "games_played": len(completed_games),
        "averages": stat_averages
    }

    player_stats_last_updated[player_id] = datetime.now().isoformat()

    return player_stats_cache[player_id]


# ---------- Automatic Refresh Loops ----------

async def refresh_games_loop():
    while True:
        try:
            await asyncio.to_thread(fetch_games)
            await asyncio.sleep(7)

        except requests.exceptions.RequestException as e:
            print(f"Failed to Retrieve ESPN Games: {e}")
            await asyncio.sleep(7)

        except (KeyError, TypeError, ValueError) as e:
            print(f"Failed to Process ESPN Games: {e}")
            await asyncio.sleep(7)

        except Exception as e:
            # Keep the loop alive if something unexpected goes wrong
            print(f"Unexpected error refreshing ESPN Games: {e}")
            await asyncio.sleep(7)


async def refresh_standings_loop():
    while True:
        try:
            await asyncio.to_thread(fetch_standings)
            await asyncio.sleep(300)

        except requests.exceptions.RequestException as e:
            print(f"Failed to Retrieve ESPN Standings: {e}")
            await asyncio.sleep(300)

        except (KeyError, TypeError, ValueError) as e:
            print(f"Failed to Process ESPN Standings: {e}")
            await asyncio.sleep(300)

        except Exception as e:
            # Keep the loop alive if something unexpected goes wrong
            print(f"Unexpected error refreshing ESPN Standings: {e}")
            await asyncio.sleep(300)


async def refresh_players_loop():
    while True:
        try:
            await asyncio.to_thread(fetch_players)
            await asyncio.sleep(86400)  # 24 hours

        except requests.exceptions.RequestException as e:
            print(f"Failed to Retrieve PropLine Players: {e}")
            await asyncio.sleep(300)  # retry failures after 5 minutes

        except (KeyError, TypeError, ValueError) as e:
            print(f"Failed to Process PropLine Players: {e}")
            await asyncio.sleep(300)

        except Exception as e:
            # Keep the loop alive if something unexpected goes wrong
            print(f"Unexpected error refreshing PropLine Players: {e}")
            await asyncio.sleep(300)


async def refresh_lineups_loop():
    while True:
        try:
            await asyncio.to_thread(fetch_lineups)
            await asyncio.sleep(60)

        except requests.exceptions.RequestException as e:
            print(f"Failed to Retrieve PropLine Lineups: {e}")
            await asyncio.sleep(60)

        except (KeyError, TypeError, ValueError) as e:
            print(f"Failed to Process PropLine Lineups: {e}")
            await asyncio.sleep(60)

        except Exception as e:
            # Keep the loop alive if something unexpected goes wrong
            print(f"Unexpected error refreshing PropLine Lineups: {e}")
            await asyncio.sleep(60)


# ---------- FastAPI Lifespan ----------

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
    allow_headers=["*"],
)


# ---------- Routes ----------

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
        "status": "in development",
    }


@app.get("/api/provider-status")
def provider_status():
    response = requests.get(
        f"{api_sports_base_url.rstrip('/')}/status",
        headers=api_sports_headers,
        timeout=10
    )

    response.raise_for_status()
    status_data = response.json()

    return status_data


# ---------- Games ----------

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


# ---------- Standings ----------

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


# ---------- Cache Status ----------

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
        }
    }


# ---------- PropLine Players ----------

@app.get("/api/players/test")
def test_propline_players():
    if not propline_api_key:
        raise HTTPException(
            status_code=500,
            detail="PROPLINE_API_KEY is missing from the environment."
        )

    response = requests.get(
        f"{propline_base_url}/sports/basketball_nba/players/ids",
        headers={
            "X-API-Key": propline_api_key
        },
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
                    "ids_match": str(espn_game["id"]) == str(lineup_game["event_id"]),
                    "dates_match": espn_game["date"] == lineup_game["game_date"]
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
        raise HTTPException(status_code=404, detail="Game not found.")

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
                except (ValueError, requests.exceptions.RequestException):
                    player["recent_stats"] = None

    return {
        "game": game,
        "lineups": lineups
    }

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

    except ValueError as e:
        raise HTTPException(
            status_code=404,
            detail=str(e)
        )

    except requests.exceptions.RequestException:
        raise HTTPException(
            status_code=502,
            detail="Failed to retrieve player stats from PropLine."
        )
