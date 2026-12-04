
import requests
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


ESPN_SCOREBOARD_URL = (
    "https://site.api.espn.com/apis/site/v2/"
    "sports/basketball/nba/scoreboard"
)

ESPN_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json"
}

# ESPN and BallDontLie don't always use the same abbreviations.
TEAM_ABBREVIATIONS = {
    "GS": "GSW",
    "NY": "NYK",
    "NO": "NOP",
    "SA": "SAS",
    "UTAH": "UTA",
    "WSH": "WAS"
}


def normalize_abbreviation(abbreviation):
    return TEAM_ABBREVIATIONS.get(
        abbreviation,
        abbreviation
    )


def get_local_game_date(event_date):
    """Convert ESPN's UTC start date to Central local date."""

    game_datetime = datetime.fromisoformat(
        event_date.replace("Z", "+00:00")
    )

    local_datetime = game_datetime.astimezone(
        ZoneInfo("America/Chicago")
    )

    return local_datetime.date().isoformat()


def convert_score(score):
    try:
        return int(score)
    except (TypeError, ValueError):
        return 0


def normalize_game(event):
    competition = event["competitions"][0]

    competitors = competition["competitors"]

    home = next(
        team for team in competitors
        if team["homeAway"] == "home"
    )

    visitor = next(
        team for team in competitors
        if team["homeAway"] == "away"
    )

    status = (
        competition.get("status")
        or event.get("status")
        or {}
    )

    status_type = status.get("type", {})

    state = status_type.get("state", "pre")

    if state == "pre":
        status_state = "scheduled"
    elif state == "post":
        status_state = "final"
    else:
        status_state = "in_progress"

    period = status.get("period", 0)
    clock = status.get("displayClock")
    status_detail = status_type.get("detail", "")

    # Normalize the game clock for Bluff's frontend.
    if "halftime" in status_detail.lower():
        game_time = "Halftime"
    elif "end of" in status_detail.lower():
        game_time = "End of Period"
    else:
        game_time = clock

    status_name = status_type.get("name", "")

    postponed = (
        "postponed" in status_name.lower()
        or "postponed" in status_detail.lower()
    )

    season_type = event.get("season", {}).get("type")

    return {
        "id": event["id"],
        "date": get_local_game_date(event["date"]),
        "scheduled_start": event["date"],
        "status_state": status_state,
        "period": period,
        "time": game_time,
        "postseason": season_type == 3,
        "postponed": postponed,

        "home_team": home["team"]["displayName"],
        "home_abbreviation": normalize_abbreviation(
            home["team"]["abbreviation"]
        ),

        "visitor_team": visitor["team"]["displayName"],
        "visitor_abbreviation": normalize_abbreviation(
            visitor["team"]["abbreviation"]
        ),

        "home_team_score": convert_score(home.get("score")),
        "visitor_team_score": convert_score(visitor.get("score"))
    }


def fetch_espn_games():
    today = date.today()

    start_date = today - timedelta(days=1)
    end_date = today + timedelta(days=7)

    params = {
        "dates": today.strftime("%Y%m")
    }

    response = requests.get(
        ESPN_SCOREBOARD_URL,
        headers=ESPN_HEADERS,
        params=params,
        timeout=10
    )

    response.raise_for_status()

    scoreboard_data = response.json()

    events = scoreboard_data.get("events", [])

    games = [
        normalize_game(event)
        for event in events
    ]

    return games
