
import asyncio
import os
import requests

from datetime import datetime
from fastapi import FastAPI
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


# Cached NBA games
games_cache = []
games_last_updated = None


# Cached NBA standings
standings_cache = []
standings_last_updated = None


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


# ---------- Automatic Refresh Loops ----------

async def refresh_games_loop():
    while True:
        try:
            await asyncio.to_thread(fetch_games)
            await asyncio.sleep(15)

        except requests.exceptions.RequestException as e:
            print(f"Failed to Retrieve ESPN Games: {e}")
            await asyncio.sleep(15)

        except (KeyError, TypeError, ValueError) as e:
            print(f"Failed to Process ESPN Games: {e}")
            await asyncio.sleep(15)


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


# ---------- FastAPI Lifespan ----------

@asynccontextmanager
async def lifespan(app: FastAPI):
    games_task = asyncio.create_task(refresh_games_loop())
    standings_task = asyncio.create_task(refresh_standings_loop())

    yield

    games_task.cancel()
    standings_task.cancel()

    for task in (games_task, standings_task):
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(lifespan=lifespan)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5500"],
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
        }
    }
