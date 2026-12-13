"""
Pure parsers for ESPN's public NBA endpoints. No network, no database:
every function takes a decoded JSON response and returns plain dicts, so
they're easy to test with saved samples.
"""

import re
from datetime import datetime, timezone

from espn_provider import normalize_abbreviation

POSITION_ORDER = ["PG", "SG", "SF", "PF", "C"]


def _num(value):
    try:
        if value in (None, "", "-", "--"):
            return None
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _abbr(value):
    return normalize_abbreviation(str(value or "").upper())


# =========================================================
# Teams
# =========================================================

def parse_teams(data):
    """/teams -> [{id, abbr, name, short, location, color, alt_color}] (30 teams)."""

    teams = []
    try:
        entries = data["sports"][0]["leagues"][0]["teams"]
    except (KeyError, IndexError, TypeError):
        entries = []
    for entry in entries:
        team = (entry or {}).get("team") or {}
        if not team.get("id") or not team.get("abbreviation"):
            continue
        teams.append({
            "id": str(team["id"]),
            "abbr": _abbr(team["abbreviation"]),
            "name": team.get("displayName") or "",
            "short": team.get("shortDisplayName") or team.get("name") or "",
            "location": team.get("location") or "",
            "nickname": team.get("name") or "",
            "color": _hex(team.get("color")),
            "alt_color": _hex(team.get("alternateColor")),
        })
    return teams


def _hex(value):
    value = str(value or "").strip().lstrip("#").lower()
    return value if re.fullmatch(r"[0-9a-f]{6}", value) else None


# =========================================================
# Rosters and depth charts
# =========================================================

def parse_roster(data):
    """/teams/{id}/roster -> {"players": [...], "record", "standing", "coach"}."""

    players = []
    for athlete in (data or {}).get("athletes") or []:
        if not isinstance(athlete, dict) or not athlete.get("id"):
            continue
        position = athlete.get("position") or {}
        college = athlete.get("college") or {}
        injuries = athlete.get("injuries") or []
        injury = None
        if injuries and isinstance(injuries[0], dict):
            injury = {
                "status": injuries[0].get("status"),
                "date": injuries[0].get("date"),
                "detail": (injuries[0].get("details") or {}).get("detail") if isinstance(injuries[0].get("details"), dict) else None,
            }
        experience = athlete.get("experience") or {}
        players.append({
            "id": str(athlete["id"]),
            "name": athlete.get("displayName") or athlete.get("fullName") or "",
            "first": athlete.get("firstName") or "",
            "last": athlete.get("lastName") or "",
            "jersey": athlete.get("jersey"),
            "position": position.get("abbreviation") if isinstance(position, dict) else None,
            "headshot": (athlete.get("headshot") or {}).get("href"),
            "age": athlete.get("age"),
            "height": athlete.get("displayHeight"),
            "weight": athlete.get("displayWeight"),
            "college": college.get("name") if isinstance(college, dict) else None,
            "college_id": str(college.get("id")) if isinstance(college, dict) and college.get("id") else None,
            "experience": experience.get("years") if isinstance(experience, dict) else None,
            "injury": injury,
        })
    team = (data or {}).get("team") or {}
    coach = None
    for c in (data or {}).get("coach") or []:
        if isinstance(c, dict):
            coach = " ".join(x for x in (c.get("firstName"), c.get("lastName")) if x)
            break
    return {
        "players": players,
        "record": team.get("recordSummary"),
        "standing": team.get("standingSummary"),
        "coach": coach,
    }


def parse_depth_positions(depth_data, max_depth=3):
    """
    Depth chart -> {athlete_id: ["PF", "C"]}. A player listed at several spots
    (within the first `max_depth` names) plays several positions; they're
    ordered by how high they sit on each list.
    """

    found = {}
    try:
        positions = depth_data["depthchart"][0]["positions"]
    except (KeyError, IndexError, TypeError):
        return {}
    for key, block in (positions or {}).items():
        label = str(key).upper()
        if label not in POSITION_ORDER:
            continue
        for rank, athlete in enumerate((block or {}).get("athletes") or []):
            athlete_id = str((athlete or {}).get("id") or "")
            if not athlete_id or rank >= max_depth:
                continue
            found.setdefault(athlete_id, []).append((rank, POSITION_ORDER.index(label), label))
    result = {}
    for athlete_id, spots in found.items():
        spots.sort()
        labels = [label for _rank, _order, label in spots]
        # Show in the usual PG→C order: "PF/C", not "C/PF".
        result[athlete_id] = sorted(labels, key=POSITION_ORDER.index)
    return result


# =========================================================
# League-wide player stats (statistics/byathlete)
# =========================================================

LEAGUE_FIELDS = {
    "gamesPlayed": "gp", "avgMinutes": "min", "avgRebounds": "reb", "avgFouls": "pf",
    "avgPoints": "pts", "avgFieldGoalsMade": "fgm", "avgFieldGoalsAttempted": "fga", "fieldGoalPct": "fg_pct",
    "avgThreePointFieldGoalsMade": "fg3m", "avgThreePointFieldGoalsAttempted": "fg3a",
    "threePointFieldGoalPct": "fg3_pct", "avgFreeThrowsMade": "ftm", "avgFreeThrowsAttempted": "fta",
    "freeThrowPct": "ft_pct", "avgAssists": "ast", "avgTurnovers": "to", "avgSteals": "stl", "avgBlocks": "blk",
    "fieldGoalsMade": "fgm_total", "threePointFieldGoalsMade": "fg3m_total", "freeThrowsMade": "ftm_total",
}


def parse_league_players(data):
    """byathlete -> ({athlete_id: row}, season_year)."""

    names = {}
    for category in (data or {}).get("categories") or []:
        names[category.get("name")] = category.get("names") or []
    rows = {}
    for entry in (data or {}).get("athletes") or []:
        athlete = (entry or {}).get("athlete") or {}
        athlete_id = str(athlete.get("id") or "")
        if not athlete_id:
            continue
        row = {
            "id": athlete_id,
            "name": athlete.get("displayName") or "",
            "team": _abbr(athlete.get("teamShortName")),
            "team_id": str(athlete.get("teamId") or ""),
            "position": (athlete.get("position") or {}).get("abbreviation"),
            "headshot": (athlete.get("headshot") or {}).get("href"),
        }
        for category in entry.get("categories") or []:
            for name, value in zip(names.get(category.get("name"), []), category.get("values") or []):
                key = LEAGUE_FIELDS.get(name)
                if key and key not in row:
                    row[key] = _num(value)
        row["ts_pct"] = true_shooting(row.get("pts"), row.get("fga"), row.get("fta"))
        rows[athlete_id] = row
    season = ((data or {}).get("requestedSeason") or {}).get("year")
    return rows, season


def true_shooting(pts, fga, fta):
    """TS% = PTS / (2 × (FGA + 0.44 × FTA)), as a percentage."""

    if pts is None or fga is None or fta is None:
        return None
    denominator = 2 * (fga + 0.44 * fta)
    return round(100 * pts / denominator, 1) if denominator > 0 else None


# =========================================================
# One athlete: bio, stats by season, game log
# =========================================================

DRAFT = re.compile(r"^(\d{4}):\s*Rd\s*(\d+),\s*Pk\s*(\d+)(?:\s*\(([A-Z]{2,4})\))?", re.I)


def parse_draft(text):
    """'2014: Rd 2, Pk 41 (DEN)' -> {year, round, overall, pick_in_round, team}."""

    if not text:
        return None
    match = DRAFT.match(str(text).strip())
    if not match:
        return None
    year, rnd, overall, team = int(match.group(1)), int(match.group(2)), int(match.group(3)), match.group(4)
    # 30 picks per round since 2004; earlier drafts had fewer teams.
    per_round = 30 if year >= 2004 else None
    pick_in_round = overall - per_round * (rnd - 1) if per_round and overall > per_round * (rnd - 1) else None
    return {"year": year, "round": rnd, "overall": overall, "pick_in_round": pick_in_round,
            "team": _abbr(team) if team else None, "text": str(text).strip()}


def parse_bio(data):
    athlete = (data or {}).get("athlete") or data or {}
    position = athlete.get("position") or {}
    team = athlete.get("team") or {}
    college = athlete.get("college") or {}
    status = athlete.get("status") or {}
    return {
        "id": str(athlete.get("id") or ""),
        "name": athlete.get("displayName") or athlete.get("fullName") or "",
        "first": athlete.get("firstName") or "",
        "last": athlete.get("lastName") or "",
        "jersey": athlete.get("jersey"),
        "position": position.get("abbreviation") if isinstance(position, dict) else None,
        "position_name": position.get("displayName") or position.get("name") if isinstance(position, dict) else None,
        "headshot": (athlete.get("headshot") or {}).get("href"),
        "team": _abbr(team.get("abbreviation")) if isinstance(team, dict) else None,
        "college": college.get("name") if isinstance(college, dict) else None,
        "college_id": str(college.get("id")) if isinstance(college, dict) and college.get("id") else None,
        "birthplace": athlete.get("displayBirthPlace"),
        "birth": birth_info(athlete.get("displayBirthPlace")),
        "height": athlete.get("displayHeight"),
        "weight": athlete.get("displayWeight"),
        "age": athlete.get("age"),
        "dob": athlete.get("displayDOB"),
        "experience": athlete.get("displayExperience"),
        "debut_year": athlete.get("debutYear"),
        "draft": parse_draft(athlete.get("displayDraft")),
        "draft_listed": bool(athlete.get("displayDraft")),
        "active": athlete.get("active"),
        "status": status.get("name") if isinstance(status, dict) else None,
    }


STAT_KEYS = {
    "gamesPlayed": "gp", "gamesStarted": "gs", "avgMinutes": "min",
    "fieldGoalPct": "fg_pct", "threePointFieldGoalPct": "fg3_pct", "freeThrowPct": "ft_pct",
    "avgOffensiveRebounds": "oreb", "avgDefensiveRebounds": "dreb", "avgRebounds": "reb",
    "avgAssists": "ast", "avgBlocks": "blk", "avgSteals": "stl", "avgFouls": "pf",
    "avgTurnovers": "to", "avgPoints": "pts",
}
PAIR_KEYS = {
    "avgFieldGoalsMade-avgFieldGoalsAttempted": ("fgm", "fga"),
    "avgThreePointFieldGoalsMade-avgThreePointFieldGoalsAttempted": ("fg3m", "fg3a"),
    "avgFreeThrowsMade-avgFreeThrowsAttempted": ("ftm", "fta"),
}


def _row(names, values):
    row = {}
    for name, value in zip(names, values or []):
        if name in PAIR_KEYS:
            made, attempted = PAIR_KEYS[name]
            parts = str(value).split("-")
            if len(parts) == 2:
                row[made], row[attempted] = _num(parts[0]), _num(parts[1])
        elif name in STAT_KEYS:
            row[STAT_KEYS[name]] = _num(value)
    row["ts_pct"] = true_shooting(row.get("pts"), row.get("fga"), row.get("fta"))
    return row


def parse_player_stats(data):
    """athletes/{id}/stats -> {"seasons": [...], "career": {...}} (regular season averages)."""

    averages = next((c for c in (data or {}).get("categories") or [] if c.get("name") == "averages"), None)
    if not averages:
        return {"seasons": [], "career": None}
    names = averages.get("names") or []
    team_ids = {}
    for team in (data or {}).get("teams") or []:
        if isinstance(team, dict) and team.get("id"):
            team_ids[str(team["id"])] = _abbr(team.get("abbreviation"))
    seasons = []
    for entry in averages.get("statistics") or []:
        season = entry.get("season") or {}
        team_id = str(entry.get("teamId") or "")
        slug = str(entry.get("teamSlug") or "")
        # A traded player's season has one row per team plus a combined "TOTALS" row.
        combined = "TOTAL" in slug.upper() or (not team_id and not slug)
        seasons.append({
            "year": season.get("year"),
            "label": season.get("displayName") or str(season.get("year") or ""),
            "team_id": team_id,
            "team": "TOT" if combined else (team_ids.get(team_id) or None),
            "combined": combined,
            "stats": _row(names, entry.get("stats")),
        })
    career = _row(names, averages.get("totals")) if averages.get("totals") else None
    return {"seasons": seasons, "career": career}


GAMELOG_KEYS = {
    "minutes": "min", "fieldGoalPct": "fg_pct", "threePointPct": "fg3_pct", "threePointFieldGoalPct": "fg3_pct",
    "freeThrowPct": "ft_pct", "totalRebounds": "reb", "assists": "ast", "blocks": "blk", "steals": "stl",
    "fouls": "pf", "turnovers": "to", "points": "pts", "offensiveRebounds": "oreb", "defensiveRebounds": "dreb",
}
GAMELOG_PAIRS = {
    "fieldGoalsMade-fieldGoalsAttempted": ("fgm", "fga"),
    "threePointFieldGoalsMade-threePointFieldGoalsAttempted": ("fg3m", "fg3a"),
    "freeThrowsMade-freeThrowsAttempted": ("ftm", "fta"),
}


def parse_gamelog(data, limit=None):
    """athletes/{id}/gamelog -> every game, most recent first (regular season and playoffs)."""

    names = (data or {}).get("names") or []
    meta = (data or {}).get("events") or {}
    games = []
    for season_type in (data or {}).get("seasonTypes") or []:
        label = str(season_type.get("displayName") or "")
        if "preseason" in label.lower():
            continue
        for category in season_type.get("categories") or []:
            for event in category.get("events") or []:
                event_id = str(event.get("eventId") or "")
                info = meta.get(event_id) or {}
                stats = {}
                for name, value in zip(names, event.get("stats") or []):
                    if name in GAMELOG_PAIRS:
                        parts = str(value).split("-")
                        if len(parts) == 2:
                            made, attempted = GAMELOG_PAIRS[name]
                            stats[made], stats[attempted] = _num(parts[0]), _num(parts[1])
                    elif name in GAMELOG_KEYS:
                        stats[GAMELOG_KEYS[name]] = _num(value)
                opponent = info.get("opponent") or {}
                games.append({
                    "event_id": event_id,
                    "postseason": "post" in label.lower() or "playoff" in label.lower(),
                    "date": info.get("gameDate"),
                    "at_vs": info.get("atVs"),
                    "opponent": _abbr(opponent.get("abbreviation")),
                    "result": info.get("gameResult"),
                    "score": info.get("score"),
                    "stats": stats,
                })
    seen = set()
    unique = []
    for game in sorted(games, key=lambda g: g.get("date") or "", reverse=True):
        if game["event_id"] in seen:
            continue
        seen.add(game["event_id"])
        unique.append(game)
    return unique[:limit] if limit else unique


def average_games(games):
    """Per-game averages over a list of game-log entries (for 'Last 5 games')."""

    if not games:
        return None
    keys = ["min", "pts", "reb", "ast", "stl", "blk", "to", "pf", "oreb", "dreb", "fgm", "fga", "fg3m", "fg3a", "ftm", "fta"]
    totals = {k: 0.0 for k in keys}
    counts = {k: 0 for k in keys}
    for game in games:
        for k in keys:
            value = game["stats"].get(k)
            if value is not None:
                totals[k] += value
                counts[k] += 1
    row = {k: round(totals[k] / counts[k], 1) if counts[k] else None for k in keys}
    row["gp"] = len(games)

    def pct(made, attempted):
        return round(100 * totals[made] / totals[attempted], 1) if counts[attempted] and totals[attempted] else None

    row["fg_pct"] = pct("fgm", "fga")
    row["fg3_pct"] = pct("fg3m", "fg3a")
    row["ft_pct"] = pct("ftm", "fta")
    row["ts_pct"] = true_shooting(row.get("pts"), row.get("fga"), row.get("fta"))
    return row


# =========================================================
# Team schedule, team stats, news
# =========================================================

def _score(value):
    if isinstance(value, dict):
        return _num(value.get("value") if value.get("value") is not None else value.get("displayValue"))
    return _num(value)


def parse_schedule(data, abbr):
    events = []
    for event in (data or {}).get("events") or []:
        try:
            competition = event["competitions"][0]
        except (KeyError, IndexError, TypeError):
            continue
        teams = {c.get("homeAway"): c for c in competition.get("competitors") or []}
        home, away = teams.get("home") or {}, teams.get("away") or {}
        status = (competition.get("status") or {}).get("type") or {}
        mine = home if _abbr((home.get("team") or {}).get("abbreviation")) == abbr else away
        other = away if mine is home else home
        events.append({
            "id": str(event.get("id") or ""),
            "date": event.get("date"),
            "home": _abbr((home.get("team") or {}).get("abbreviation")),
            "away": _abbr((away.get("team") or {}).get("abbreviation")),
            "home_score": _score(home.get("score")),
            "away_score": _score(away.get("score")),
            "state": status.get("state"),
            "completed": bool(status.get("completed")),
            "detail": status.get("shortDetail"),
            "won": mine.get("winner") if status.get("completed") else None,
            "opponent": _abbr((other.get("team") or {}).get("abbreviation")),
            "at_home": mine is home,
        })
    events.sort(key=lambda e: e.get("date") or "")
    team = (data or {}).get("team") or {}
    return {"events": events, "record": team.get("recordSummary"), "standing": team.get("standingSummary")}


TEAM_STAT_FIELDS = {
    "avgPoints": "ppg", "fieldGoalPct": "fg_pct", "threePointFieldGoalPct": "fg3_pct", "freeThrowPct": "ft_pct",
    "avgRebounds": "rpg", "avgAssists": "apg", "avgSteals": "spg", "avgBlocks": "bpg", "avgTurnovers": "topg",
}


def parse_team_stats(data):
    """
    byteam -> {abbr: {"own": {stat: value}, "opp": {stat: value}}}: every stat
    ESPN lists, for the team and for its opponents. Rankings and advanced
    stats are worked out from these (nba_teamstats.py), across all 30 teams.
    """

    names = {}
    for category in (data or {}).get("categories") or []:
        if category.get("names"):
            names.setdefault(category.get("name"), category.get("names"))
    result = {}
    for entry in (data or {}).get("teams") or []:
        team = (entry or {}).get("team") or {}
        abbr = _abbr(team.get("abbreviation"))
        if not abbr:
            continue
        own, opp = {}, {}
        seen = {}
        for category in entry.get("categories") or []:
            name = category.get("name")
            seen[name] = seen.get(name, 0) + 1
            label = str(category.get("displayName") or "").lower()
            is_opp = "opponent" in label or (seen[name] == 2 and "own" not in label)
            if "differential" in label or name == "differential":
                continue
            target = opp if is_opp else own
            for stat, value in zip(names.get(name, []), category.get("values") or []):
                if stat not in target:
                    target[stat] = _num(value)
        result[abbr] = {"own": own, "opp": opp}
    return result


def parse_news(data, team_ids_by_espn_id):
    articles = []
    for article in (data or {}).get("articles") or []:
        if not isinstance(article, dict) or not article.get("headline"):
            continue
        teams, athletes = [], []
        for category in article.get("categories") or []:
            if not isinstance(category, dict):
                continue
            if category.get("type") == "team":
                abbr = team_ids_by_espn_id.get(str(category.get("teamId") or (category.get("team") or {}).get("id") or ""))
                if abbr:
                    teams.append(abbr)
            elif category.get("type") == "athlete":
                athlete_id = category.get("athleteId") or (category.get("athlete") or {}).get("id")
                if athlete_id:
                    athletes.append(str(athlete_id))
        images = article.get("images") or []
        links = (article.get("links") or {}).get("web") or {}
        articles.append({
            "id": str(article.get("id") or article.get("headline")),
            "headline": article.get("headline"),
            "description": article.get("description"),
            "published": article.get("published"),
            "type": article.get("type"),
            "url": links.get("href"),
            "image": images[0].get("url") if images and isinstance(images[0], dict) else None,
            "teams": teams,
            "athletes": athletes,
        })
    return articles


AWARD_NAMES = {
    "33": "mvp", "35": "roy", "36": "mip", "39": "dpoy", "40": "smoy", "43": "finals_mvp",
    "44": "all_nba_1", "45": "all_nba_2", "46": "all_nba_3",
}


def parse_awards(data):
    """core API athletes/{id}/awards -> {kind: [seasons]} for the awards Bluff compares."""

    found = {}
    for item in (data or {}).get("items") or []:
        ref = str((item or {}).get("$ref") or "")
        match = re.search(r"/seasons/(\d{4})/awards/(\d+)", ref)
        if not match:
            continue
        kind = AWARD_NAMES.get(match.group(2))
        if kind:
            found.setdefault(kind, []).append(int(match.group(1)))
    return {k: sorted(set(v)) for k, v in found.items()}


# ---------- Birthplace and country ----------

US_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH "
                "OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR".split())
CA_PROVINCES = set("ON QC PQ BC AB MB SK NS NB NL PE YT NU".split())
AU_STATES = {"VIC", "NSW", "QLD", "TAS", "ACT", "NT", "WAS", "SAS"}
COUNTRY_CODES = {
    "USA": "US", "United States": "US", "Canada": "CA", "Australia": "AU", "Slovenia": "SI", "Serbia": "RS", "Croatia": "HR",
    "Bosnia and Herzegovina": "BA", "Bosnia & Herzegovina": "BA", "Democratic Republic of Congo": "CD", "Montenegro": "ME", "North Macedonia": "MK", "Greece": "GR", "Türkiye": "TR", "Turkey": "TR",
    "France": "FR", "Spain": "ES", "Italy": "IT", "Germany": "DE", "Lithuania": "LT", "Latvia": "LV", "Estonia": "EE",
    "Finland": "FI", "Sweden": "SE", "Denmark": "DK", "Norway": "NO", "Netherlands": "NL", "Belgium": "BE", "Switzerland": "CH",
    "Austria": "AT", "Czech Republic": "CZ", "Czechia": "CZ", "Poland": "PL", "Ukraine": "UA", "Russia": "RU", "Georgia": "GE",
    "Israel": "IL", "Portugal": "PT", "England": "GB", "United Kingdom": "GB", "Scotland": "GB", "Wales": "GB", "Ireland": "IE",
    "Cameroon": "CM", "Nigeria": "NG", "Senegal": "SN", "Guinea": "GN", "Mali": "ML", "Congo": "CD", "DR Congo": "CD",
    "Democratic Republic of the Congo": "CD", "Republic of the Congo": "CG", "South Sudan": "SS", "Sudan": "SD", "Egypt": "EG",
    "Ghana": "GH", "Angola": "AO", "Gabon": "GA", "Ivory Coast": "CI", "Cote d'Ivoire": "CI", "South Africa": "ZA",
    "Tanzania": "TZ", "Kenya": "KE", "Brazil": "BR", "Argentina": "AR", "Uruguay": "UY", "Venezuela": "VE", "Colombia": "CO",
    "Mexico": "MX", "Dominican Republic": "DO", "Puerto Rico": "PR", "Bahamas": "BS", "The Bahamas": "BS", "Jamaica": "JM",
    "Haiti": "HT", "Nicaragua": "NI", "Panama": "PA", "Cuba": "CU", "Japan": "JP", "China": "CN", "Philippines": "PH",
    "South Korea": "KR", "New Zealand": "NZ", "Iran": "IR", "Lebanon": "LB", "Jordan": "JO", "Bulgaria": "BG", "Romania": "RO",
    "Hungary": "HU", "Slovakia": "SK", "Iceland": "IS", "Luxembourg": "LU", "Cape Verde": "CV", "Saint Lucia": "LC",
    "US Virgin Islands": "VI", "U.S. Virgin Islands": "VI", "Trinidad and Tobago": "TT", "Belize": "BZ", "Chad": "TD",
    "Central African Republic": "CF", "Benin": "BJ", "Burkina Faso": "BF", "Rwanda": "RW", "Uganda": "UG", "Ethiopia": "ET",
}


def flag(code):
    if not code or len(code) != 2:
        return None
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code.upper())


def birth_info(text):
    """'Miami, FL' -> USA; 'Sydney, NSW' -> Australia; 'Sonora, Mexico' -> Mexico. None if unknown."""

    text = str(text or "").strip()
    if not text:
        return None
    parts = [p.strip() for p in text.split(",") if p.strip()]
    last = parts[-1]
    city = ", ".join(parts[:-1]) if len(parts) > 1 else None
    if last.upper() in US_STATES and len(parts) > 1:
        country, region = "USA", last.upper()
    elif last.upper() in CA_PROVINCES and len(parts) > 1:
        country, region = "Canada", last.upper()
    elif last.upper() in AU_STATES and len(parts) > 1:
        country, region = "Australia", last.upper()
    elif last in COUNTRY_CODES:
        country, region = last, None
    else:
        return {"city": city, "region": None, "country": None, "code": None, "flag": None, "text": text}
    code = COUNTRY_CODES.get(country)
    if country == "USA":
        display = f"{city}, {region} - USA" if city else "USA"
    elif region:
        display = f"{city}, {region}, {country}" if city else country
    else:
        display = f"{city}, {country}" if city else country
    return {"city": city, "region": region, "country": country, "code": code, "flag": flag(code), "text": display}


def ordinal(n):
    n = int(n)
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


_SEASON_TEXT = re.compile(r"^\s*(\d+)(?:st|nd|rd|th)\s+season\s*$", re.I)


def season_year(display=None, years=None):
    """The player's season in the league as "8th Season" (the Year card). ESPN's displayExperience
    already reads like that ("Rookie" -> "1st Season"); a bare count of past seasons (ESPN roster
    `experience.years`, 7 for an 8th-year player) becomes the season he's in now."""
    text = str(display or "").strip()
    m = _SEASON_TEXT.match(text)
    if m:
        return f"{ordinal(m.group(1))} Season"
    if text.lower() == "rookie":
        return "1st Season"
    try:
        if years is not None and str(years).strip() != "":
            return f"{ordinal(int(years) + 1)} Season"
    except (TypeError, ValueError):
        pass
    return text or None


# Birth countries ESPN doesn't give (checked by hand). Only used when ESPN has no country for the player.
BIRTH_COUNTRY_OVERRIDES = {"yang hansen": "China", "hansen yang": "China"}


def birth_for(name, birth):
    """The player's birth info, with a known country filled in when ESPN's is missing."""
    if birth and birth.get("country"):
        return birth
    country = BIRTH_COUNTRY_OVERRIDES.get(" ".join(str(name or "").lower().split()))
    if not country:
        return birth
    code = COUNTRY_CODES.get(country)
    return {"city": None, "region": None, "country": country, "code": code, "flag": flag(code), "text": country}


def iso_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
