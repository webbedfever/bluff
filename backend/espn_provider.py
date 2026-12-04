
import requests
from datetime import date, datetime
from zoneinfo import ZoneInfo


# =========================================================
# ESPN API URLs
# =========================================================

ESPN_SCOREBOARD_URL = (
    "https://site.api.espn.com/apis/site/v2/"
    "sports/basketball/nba/scoreboard"
)

ESPN_SUMMARY_URL = (
    "https://site.api.espn.com/apis/site/v2/"
    "sports/basketball/nba/summary"
)

ESPN_STANDINGS_URL = (
    "https://site.api.espn.com/apis/v2/"
    "sports/basketball/nba/standings"
)

ESPN_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json"
}


# =========================================================
# Team Abbreviation Normalization
# =========================================================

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


# =========================================================
# NBA Game Helpers
# =========================================================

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


# =========================================================
# NBA Game Normalization
# =========================================================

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

        # Timeout information
        "is_timeout": False,
        "timeout_team": None,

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


# =========================================================
# Live Timeout Detection
# =========================================================

def get_live_timeout(event):
    """
    Check the latest ESPN play for a timeout.

    Returns:
        (True, team_location) if the latest play is a timeout.
        (False, None) otherwise.
    """

    event_id = event.get("id")

    if not event_id:
        return False, None

    try:
        response = requests.get(
            ESPN_SUMMARY_URL,
            headers=ESPN_HEADERS,
            params={"event": event_id},
            timeout=10
        )

        response.raise_for_status()

        summary_data = response.json()
        plays = summary_data.get("plays", [])

        if not isinstance(plays, list) or not plays:
            return False, None

        # Find the most recent play using its sequence number.
        # Fall back to the last item if sequence numbers are missing.
        try:
            latest_play = max(
                plays,
                key=lambda play: int(
                    play.get("sequenceNumber", 0)
                )
            )
        except (TypeError, ValueError):
            latest_play = plays[-1]

        play_type = (
            latest_play.get("type", {}).get("text", "")
        )

        play_text = latest_play.get("text", "")

        is_timeout = (
            "timeout" in play_type.lower()
            or "timeout" in play_text.lower()
        )

        if not is_timeout:
            return False, None

        # Identify the team that called the timeout.
        timeout_team_id = str(
            latest_play.get("team", {}).get("id", "")
        )

        competitors = (
            event.get("competitions", [{}])[0]
            .get("competitors", [])
        )

        for competitor in competitors:
            team = competitor.get("team", {})

            if str(team.get("id", "")) == timeout_team_id:
                team_location = (
                    team.get("location")
                    or team.get("shortDisplayName")
                    or team.get("displayName")
                )

                return True, team_location

        # ESPN did not provide a team we could identify.
        return True, None

    except requests.RequestException as error:
        print(
            f"ESPN timeout request failed for event {event_id}:",
            error
        )

    except (ValueError, TypeError, AttributeError) as error:
        print(
            f"Error processing timeout data for event {event_id}:",
            error
        )

    return False, None


# =========================================================
# Fetch NBA Games
# =========================================================

def fetch_espn_games():
    # Use Central time: production servers (Render) run on UTC.
    today = datetime.now(ZoneInfo("America/Chicago")).date()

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

    games = []

    for event in events:
        game = normalize_game(event)

        # Only check ESPN's play-by-play summary for live games.
        if game["status_state"] == "in_progress":
            is_timeout, timeout_team = get_live_timeout(event)

            game["is_timeout"] = is_timeout
            game["timeout_team"] = timeout_team

        games.append(game)

    return games


# =========================================================
# NBA Standings Helpers
# =========================================================

def get_standings_stat(stats, stat_name):
    """Find a specific statistic in ESPN's stats array."""

    if isinstance(stats, list):
        for stat in stats:
            identifiers = [
                stat.get("name"),
                stat.get("abbreviation"),
                stat.get("type")
            ]

            if stat_name in identifiers:
                return (
                    stat.get("displayValue")
                    or stat.get("value")
                    or stat.get("summary")
                )

    elif isinstance(stats, dict):
        value = stats.get(stat_name)

        if isinstance(value, dict):
            return (
                value.get("displayValue")
                or value.get("value")
                or value.get("summary")
            )

        return value

    return None


def convert_standings_number(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def convert_win_percentage(value, wins, losses):
    try:
        percentage = str(value).strip()

        if percentage.endswith("%"):
            return float(percentage[:-1]) / 100

        return float(percentage)

    except (TypeError, ValueError):
        games_played = wins + losses

        if games_played == 0:
            return 0.0

        return wins / games_played


# =========================================================
# Normalize Individual Standings Entries
# =========================================================

def normalize_standings_entry(entry, conference, fallback_rank):
    team = entry.get("team", {})
    stats = entry.get("stats", [])

    wins = convert_standings_number(
        get_standings_stat(stats, "wins")
    )

    losses = convert_standings_number(
        get_standings_stat(stats, "losses")
    )

    win_pct = convert_win_percentage(
        get_standings_stat(stats, "winPercent"),
        wins,
        losses
    )

    rank = convert_standings_number(
        get_standings_stat(stats, "playoffSeed"),
        fallback_rank
    )

    if rank <= 0:
        rank = fallback_rank

    abbreviation = team.get("abbreviation", "")

    return {
        "conference": conference,
        "conference_rank": rank,

        "team": {
            "abbreviation": normalize_abbreviation(abbreviation),
            "name": team.get(
                "displayName",
                team.get("name", "Unknown Team")
            )
        },

        "wins": wins,
        "losses": losses,
        "win_pct": win_pct
    }


# =========================================================
# Find Conference Standings
# =========================================================

def collect_conference_entries(node, inherited_conference=None):
    """
    Recursively find Eastern and Western conference standings.
    """

    if not isinstance(node, dict):
        return []

    group_name = str(node.get("name", "")).lower()

    if "eastern" in group_name:
        conference = "Eastern"
    elif "western" in group_name:
        conference = "Western"
    else:
        conference = inherited_conference

    results = []

    standings = node.get("standings", {})

    if isinstance(standings, dict):
        entries = standings.get("entries", [])

        if conference and entries:
            for rank, entry in enumerate(entries, start=1):
                results.append(
                    normalize_standings_entry(
                        entry,
                        conference,
                        rank
                    )
                )

    for child in node.get("children", []):
        results.extend(
            collect_conference_entries(
                child,
                conference
            )
        )

    return results


# =========================================================
# Fetch NBA Standings
# =========================================================

def fetch_espn_standings():
    """Fetch and normalize NBA standings from ESPN."""

    response = requests.get(
        ESPN_STANDINGS_URL,
        headers=ESPN_HEADERS,
        timeout=10
    )

    response.raise_for_status()

    standings_data = response.json()

    standings = collect_conference_entries(standings_data)

    if not standings:
        print(
            "ESPN standings response keys:",
            list(standings_data.keys())
        )

        print(
            "ESPN standings groups:",
            [
                child.get("name")
                for child in standings_data.get("children", [])
            ]
        )

        raise ValueError(
            "ESPN did not return recognizable Eastern or Western standings."
        )

    return standings
