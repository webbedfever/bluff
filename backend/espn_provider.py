import re
import requests
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from threading import RLock
from concurrent.futures import ThreadPoolExecutor, as_completed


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

# Target refresh interval for live game summaries.
SUMMARY_CACHE_TTL = 0

# Limit simultaneous ESPN summary requests.
SUMMARY_MAX_WORKERS = 4

REQUEST_TIMEOUT = 10


# =========================================================
# Summary Cache
# =========================================================

# Each game has one cached summary containing BOTH:
# - Play-by-play
# - Player box-score statistics
#
# This prevents separate requests for those categories.

summary_cache = {}
summary_cache_lock = RLock()


def fetch_espn_summary(event_id):
    """
    Retrieve and cache the complete ESPN game summary.

    The summary contains play-by-play and player box scores.
    Existing cached data is retained if a refresh fails.
    """

    event_id = str(event_id)
    now = time.monotonic()

    with summary_cache_lock:
        cached = summary_cache.get(event_id)

        if cached:
            last_attempt = cached.get("last_attempt", 0)

            if now - last_attempt < SUMMARY_CACHE_TTL:
                return cached.get("data")

            old_data = cached.get("data")
            old_updated = cached.get("last_updated")
        else:
            old_data = None
            old_updated = None

        summary_cache[event_id] = {
            "data": old_data,
            "last_attempt": now,
            "last_updated": old_updated
        }

    try:
        response = requests.get(
            ESPN_SUMMARY_URL,
            headers=ESPN_HEADERS,
            params={"event": event_id},
            timeout=REQUEST_TIMEOUT
        )

        response.raise_for_status()

        summary_data = response.json()

        if not isinstance(summary_data, dict):
            raise ValueError("Invalid ESPN summary response.")

        updated_at = datetime.now(
            ZoneInfo("America/Chicago")
        ).isoformat()

        with summary_cache_lock:
            summary_cache[event_id] = {
                "data": summary_data,
                "last_attempt": time.monotonic(),
                "last_updated": updated_at
            }

        return summary_data

    except (requests.RequestException, ValueError, TypeError) as error:
        print(
            f"ESPN summary request failed for game {event_id}:",
            error
        )

        # Keep the previous response if one exists.
        with summary_cache_lock:
            cached = summary_cache.get(event_id)

            if cached:
                return cached.get("data")

        return None


FINAL_SUMMARIES_PER_CYCLE = 4
FINAL_SUMMARY_RETRY_SECONDS = 60


def summary_is_final(summary_data):
    try:
        status = summary_data["header"]["competitions"][0]["status"]["type"]
    except (KeyError, IndexError, TypeError):
        return False
    return bool(status.get("completed")) and status.get("state") == "post"


def needs_final_summary(event_id):
    """True when a finished game has no final summary cached yet."""

    with summary_cache_lock:
        cached = summary_cache.get(str(event_id))
    if not cached:
        return True
    if cached.get("data") is not None and summary_is_final(cached["data"]):
        return False
    return time.monotonic() - cached.get("last_attempt", 0) >= FINAL_SUMMARY_RETRY_SECONDS


def prune_summary_cache(keep_ids):
    """Forget summaries for games that dropped off the scoreboard window."""

    with summary_cache_lock:
        for event_id in [key for key in summary_cache if key not in keep_ids]:
            summary_cache.pop(event_id, None)


def store_summary(event_id, summary_data):
    """Save a summary fetched elsewhere (e.g. for settlement) so it's reused."""

    if not isinstance(summary_data, dict):
        return
    with summary_cache_lock:
        summary_cache[str(event_id)] = {
            "data": summary_data,
            "last_attempt": time.monotonic(),
            "last_updated": datetime.now(ZoneInfo("America/Chicago")).isoformat(),
        }


def get_cached_espn_summary(event_id):
    """Return the latest cached summary without making an API request."""

    with summary_cache_lock:
        cached = summary_cache.get(str(event_id))

        if not cached:
            return None

        return cached.get("data")


def get_espn_summary_last_updated(event_id):
    """Return the last successful summary refresh timestamp."""

    with summary_cache_lock:
        cached = summary_cache.get(str(event_id))

        if not cached:
            return None

        return cached.get("last_updated")


def get_summary_cache_status():
    """Return summary cache information for the backend status route."""

    with summary_cache_lock:
        return {
            "cached_games": len(summary_cache),
            "games": {
                event_id: {
                    "last_updated": entry.get("last_updated"),
                    "loaded": entry.get("data") is not None
                }
                for event_id, entry in summary_cache.items()
            }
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
        "visitor_team_score": convert_score(visitor.get("score")),

        # Extra detail already in the scoreboard response (no extra requests):
        # points per period, official team colors, and season records.
        "home_linescores": _linescores(home),
        "visitor_linescores": _linescores(visitor),
        "home_color": _team_color(home, "color"),
        "home_alt_color": _team_color(home, "alternateColor"),
        "visitor_color": _team_color(visitor, "color"),
        "visitor_alt_color": _team_color(visitor, "alternateColor"),
        "home_record": _record(home),
        "visitor_record": _record(visitor),

        # NBA Cup, Play-In, Playoffs, Preseason or NBA Global (games abroad),
        # read from ESPN's own event metadata; None for ordinary games.
        "special": special_game(event, competition, normalize_abbreviation(home["team"]["abbreviation"])),
    }


PLAYOFF_ROUNDS = [
    (re.compile(r"\b1st round\b|\bfirst round\b", re.I), 1),
    (re.compile(r"\b2nd round\b|\bsecond round\b|\bconf(erence)?\.? semifinals?\b", re.I), 2),
    (re.compile(r"\bconf(erence)?\.? finals?\b", re.I), 3),
    (re.compile(r"\bnba finals\b|^finals\b", re.I), 4),
]
ROUND_BY_TYPE = {"RD16": 1, "QTR": 2, "SEMI": 3, "FINAL": 4}
GLOBAL_HEADLINE = re.compile(r"^NBA (?!Cup\b|Play-?In\b|Finals\b|All-Star\b)(.+?) Games?\b", re.I)
US_CANADA_STATES = set(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH "
    "OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY ON QC BC AB MB SK NS NB NL PE".split()
)


def _headlines(event, competition):
    lines = []
    for source in (competition.get("notes"), event.get("notes")):
        for note in source or []:
            if isinstance(note, dict) and note.get("headline"):
                lines.append(str(note["headline"]).strip())
    return lines


def special_game(event, competition, home_abbr=""):
    """
    A short label for games that aren't ordinary regular-season games, or None.

    ESPN marks these in the event: season.type (1 preseason, 3 playoffs,
    5 play-in), notes headlines ("NBA Cup - Quarterfinals", "East 1st Round -
    Game 3", "NBA Berlin Game 2026") and neutralSite/venue for games abroad.
    """

    try:
        season_type = int((event.get("season") or {}).get("type") or 0)
    except (TypeError, ValueError):
        season_type = 0
    headlines = _headlines(event, competition)
    text = " | ".join(headlines)

    if season_type == 5 or re.search(r"\bplay-?in\b", text, re.I):
        return {"kind": "play_in", "label": "Play-In Tournament"}

    if season_type == 3:
        round_number = None
        for pattern, number in PLAYOFF_ROUNDS:
            if pattern.search(text):
                round_number = number
        if round_number is None:
            round_number = ROUND_BY_TYPE.get(str((competition.get("type") or {}).get("abbreviation") or "").upper())
        game = re.search(r"\bGame (\d+)\b", text, re.I)
        if round_number == 4:
            label = "NBA Finals" + (f", Game {game.group(1)}" if game else "")
        else:
            label = "Playoffs" + (f" - Round {round_number}" if round_number else "") + (f", Game {game.group(1)}" if game else "")
        return {"kind": "playoffs", "label": label}

    cup = next((h for h in headlines if re.search(r"\bNBA Cup\b|\bIn-Season Tournament\b", h, re.I)), None)
    if cup:
        stage = re.search(r"\b(Quarterfinals?|Semifinals?|Championship|Final)\b", cup, re.I)
        label = "NBA Cup" + (f" · {stage.group(1).title().rstrip('s') if stage.group(1).lower().endswith('s') else stage.group(1).title()}" if stage else "")
        return {"kind": "nba_cup", "label": label}

    place = None
    for headline in headlines:
        match = GLOBAL_HEADLINE.match(headline)
        if match:
            place = re.sub(r"\s+\d{4}$", "", match.group(1)).strip()
            break
    if place is None and competition.get("neutralSite"):
        address = (competition.get("venue") or {}).get("address") or {}
        state = str(address.get("state") or "").upper()
        country = str(address.get("country") or "").strip()
        if address.get("city") and ((country and country.upper() not in ("USA", "US", "UNITED STATES", "CANADA")) or (not country and state not in US_CANADA_STATES)):
            place = str(address["city"])
    if place:
        return {"kind": "global", "label": f"{'Preseason · ' if season_type == 1 else ''}NBA Global · {place}"}

    if season_type == 1:
        return {"kind": "preseason", "label": "Preseason"}
    return None


def _linescores(competitor):
    values = []
    for entry in competitor.get("linescores") or []:
        try:
            values.append(int(float(entry.get("value", entry.get("displayValue")))))
        except (AttributeError, TypeError, ValueError):
            values.append(0)
    return values


def _team_color(competitor, key):
    value = str((competitor.get("team") or {}).get(key) or "").strip().lstrip("#")
    return value.lower() if re.fullmatch(r"[0-9a-fA-F]{6}", value) else None


def _record(competitor):
    for record in competitor.get("records") or []:
        if isinstance(record, dict) and record.get("type") in (None, "total") and record.get("summary"):
            return record["summary"]
    return None


# =========================================================
# Play-by-Play Extraction
# =========================================================

def extract_espn_plays(summary_data):
    """
    Extract plays from a cached ESPN summary.

    Original ESPN play fields are preserved so future features
    can use additional information without another API request.
    """

    if not isinstance(summary_data, dict):
        return []

    plays = summary_data.get("plays", [])

    if not isinstance(plays, list):
        return []

    normalized_plays = []

    for index, play in enumerate(plays):
        if not isinstance(play, dict):
            continue

        normalized_play = dict(play)

        normalized_play["sequence"] = index

        normalized_plays.append(normalized_play)

    return normalized_plays


# =========================================================
# Live Player Statistics Extraction
# =========================================================

PLAYER_STAT_ALIASES = {
    "MIN": "minutes",
    "FG": "field_goals",
    "3PT": "three_pointers",
    "FT": "free_throws",
    "OREB": "offensive_rebounds",
    "DREB": "defensive_rebounds",
    "REB": "rebounds",
    "AST": "assists",
    "STL": "steals",
    "BLK": "blocks",
    "TO": "turnovers",
    "PF": "personal_fouls",
    "+/-": "plus_minus",
    "PTS": "points"
}


def extract_espn_player_stats(summary_data):
    """
    Extract the live player box score from an ESPN summary.

    ESPN supplies statistic names and values as parallel arrays.
    This function converts them into dictionaries for the frontend.
    """

    if not isinstance(summary_data, dict):
        return []

    boxscore = summary_data.get("boxscore", {})

    if not isinstance(boxscore, dict):
        return []

    player_groups = boxscore.get("players", [])

    if not isinstance(player_groups, list):
        return []

    teams = {}

    for group in player_groups:
        if not isinstance(group, dict):
            continue

        team_data = group.get("team", {})

        team_id = str(team_data.get("id", ""))

        if not team_id:
            continue

        if team_id not in teams:
            teams[team_id] = {
                "team_id": team_id,
                "team": team_data.get("displayName"),
                "team_abbreviation": team_data.get("abbreviation"),
                "players": {}
            }

        statistics_groups = group.get("statistics", [])

        if not isinstance(statistics_groups, list):
            continue

        for stat_group in statistics_groups:
            if not isinstance(stat_group, dict):
                continue

            names = stat_group.get("names", [])
            athletes = stat_group.get("athletes", [])

            if not isinstance(names, list):
                continue

            if not isinstance(athletes, list):
                continue

            for athlete_entry in athletes:
                if not isinstance(athlete_entry, dict):
                    continue

                athlete = athlete_entry.get("athlete", {})

                if not isinstance(athlete, dict):
                    continue

                player_id = str(athlete.get("id", ""))

                if not player_id:
                    continue

                if player_id not in teams[team_id]["players"]:
                    teams[team_id]["players"][player_id] = {
                        "player_id": player_id,
                        "name": athlete.get("displayName"),
                        "short_name": athlete.get("shortName"),
                        "jersey": athlete.get("jersey"),
                        "position": (
                            athlete.get("position", {}).get("abbreviation")
                            if isinstance(athlete.get("position"), dict)
                            else athlete.get("position")
                        ),
                        "stats": {}
                    }

                player = teams[team_id]["players"][player_id]

                values = athlete_entry.get("stats", [])

                if not isinstance(values, list):
                    continue

                for index, stat_name in enumerate(names):
                    if index >= len(values):
                        continue

                    value = values[index]

                    player["stats"][stat_name] = value

                    alias = PLAYER_STAT_ALIASES.get(
                        str(stat_name).upper()
                    )

                    if alias:
                        player[alias] = value

    result = []

    for team in teams.values():
        team["players"] = list(team["players"].values())
        result.append(team)

    return result


# =========================================================
# Live Timeout Detection
# =========================================================

def get_live_timeout(event, summary_data=None):
    """
    Detect whether the latest play is a timeout.

    Uses the summary already fetched for this game.
    Does NOT make another ESPN request.
    """

    if not isinstance(summary_data, dict):
        return False, None

    plays = summary_data.get("plays", [])

    if not isinstance(plays, list) or not plays:
        return False, None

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
        "timeout" in str(play_type).lower()
        or "timeout" in str(play_text).lower()
    )

    if not is_timeout:
        return False, None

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

    return True, None


# =========================================================
# Scoreboard Days
# =========================================================

# Yesterday, today and tomorrow are refreshed on every games cycle.
SCOREBOARD_LIVE_DAYS = (-1, 0, 1)

# The rest of the coming week (for the Groups "Upcoming games" list)
# changes rarely, so it is refreshed every 10 minutes.
SCOREBOARD_AHEAD_DAYS = range(2, 8)
SCOREBOARD_AHEAD_REFRESH_SECONDS = 600

# {"YYYYMMDD": {"events": [...], "fetched_at": monotonic seconds}}
scoreboard_day_cache = {}
scoreboard_day_cache_lock = RLock()


def fetch_scoreboard_day(day_key):
    """Fetch one day of ESPN's scoreboard (dates=YYYYMMDD)."""

    response = requests.get(
        ESPN_SCOREBOARD_URL,
        headers=ESPN_HEADERS,
        params={"dates": day_key, "limit": 100},
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    events = response.json().get("events", [])

    if not isinstance(events, list):
        raise ValueError("Invalid ESPN scoreboard response.")

    return events


def fetch_scoreboard_events():
    """
    Return ESPN scoreboard events from yesterday through the next week.

    One request per day replaces the old month request (dates=YYYYMM),
    which ESPN caps at 100 games: from about the 19th of each month
    today's games fell off the list, and on the 1st "Yesterday" was empty.
    A day that fails to refresh keeps its last good data. Today's
    request failing with nothing cached raises, so the caller keeps
    the previous games list.
    """

    today = datetime.now(ZoneInfo("America/Chicago")).date()
    now = time.monotonic()

    def day_key(offset):
        return (today + timedelta(days=offset)).strftime("%Y%m%d")

    wanted = {day_key(offset): offset for offset in SCOREBOARD_LIVE_DAYS}

    with scoreboard_day_cache_lock:
        for offset in SCOREBOARD_AHEAD_DAYS:
            key = day_key(offset)
            cached = scoreboard_day_cache.get(key)

            if (
                not cached
                or now - cached["fetched_at"] >= SCOREBOARD_AHEAD_REFRESH_SECONDS
            ):
                wanted[key] = offset

    today_key = day_key(0)
    today_error = None

    with ThreadPoolExecutor(max_workers=SUMMARY_MAX_WORKERS) as executor:
        futures = {
            executor.submit(fetch_scoreboard_day, key): key
            for key in wanted
        }

        for future in as_completed(futures):
            key = futures[future]

            try:
                events = future.result()

            except (requests.RequestException, ValueError, TypeError) as error:
                print(f"ESPN scoreboard request failed for {key}: {error}")

                if key == today_key:
                    today_error = error

                continue

            with scoreboard_day_cache_lock:
                scoreboard_day_cache[key] = {
                    "events": events,
                    "fetched_at": time.monotonic()
                }

    keep_keys = [
        day_key(offset)
        for offset in (*SCOREBOARD_LIVE_DAYS, *SCOREBOARD_AHEAD_DAYS)
    ]

    with scoreboard_day_cache_lock:
        # Forget days that have left the window.
        for key in list(scoreboard_day_cache):
            if key not in keep_keys:
                del scoreboard_day_cache[key]

        if today_error is not None and today_key not in scoreboard_day_cache:
            raise today_error

        combined = {}

        for key in keep_keys:
            for event in scoreboard_day_cache.get(key, {}).get("events", []):
                event_id = event.get("id") if isinstance(event, dict) else None

                if event_id and event_id not in combined:
                    combined[event_id] = event

    return sorted(
        combined.values(),
        key=lambda event: str(event.get("date") or "")
    )


# =========================================================
# Fetch NBA Games
# =========================================================

def fetch_espn_games():
    """
    Fetch the league scoreboard, then retrieve each live game's
    complete summary.

    Summary requests are limited to four concurrent requests.
    Each summary is cached and reused for all game-level features.
    """

    events = fetch_scoreboard_events()

    live_events = []
    final_events = []

    for event in events:
        competition = event.get("competitions", [{}])[0]

        status = (
            competition.get("status")
            or event.get("status")
            or {}
        )

        state = status.get("type", {}).get("state")

        if state == "in":
            live_events.append(event)
        elif state == "post" and event.get("id") and needs_final_summary(event["id"]):
            final_events.append(event)

    # Finished games get one more summary so the final box score and the
    # full play-by-play stay available. Fetched once per game (retrying a
    # failed attempt after a minute), never per viewer.
    live_events.extend(final_events[:FINAL_SUMMARIES_PER_CYCLE])
    prune_summary_cache({str(event.get("id")) for event in events})

    summaries = {}

    if live_events:
        with ThreadPoolExecutor(
            max_workers=SUMMARY_MAX_WORKERS
        ) as executor:

            futures = {
                executor.submit(
                    fetch_espn_summary,
                    event["id"]
                ): event["id"]
                for event in live_events
                if event.get("id")
            }

            for future in as_completed(futures):
                event_id = futures[future]

                try:
                    summaries[event_id] = future.result()
                except Exception as error:
                    print(
                        f"Unexpected summary error for {event_id}:",
                        error
                    )

    games = []

    for event in events:
        try:
            game = normalize_game(event)

            if game["status_state"] == "in_progress":
                summary_data = summaries.get(event["id"])

                is_timeout, timeout_team = get_live_timeout(
                    event,
                    summary_data
                )

                game["is_timeout"] = is_timeout
                game["timeout_team"] = timeout_team

            games.append(game)

        except (KeyError, TypeError, ValueError) as error:
            print(
                f"Failed to normalize ESPN game "
                f"{event.get('id', 'unknown')}:",
                error
            )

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
    """Recursively find Eastern and Western conference standings."""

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
        timeout=REQUEST_TIMEOUT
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
