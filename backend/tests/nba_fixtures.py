"""
Fake ESPN responses in the real formats (as checked against the live
endpoints), used by the backend tests and the local browser test server.
Numbers and rosters here are made up for testing.
"""

import re

TEAMS = [
    # id, ESPN abbr, location, name, color, alt, conference
    ("1", "ATL", "Atlanta", "Hawks", "c8102e", "fdb927", "East"), ("2", "BOS", "Boston", "Celtics", "008348", "ffffff", "East"),
    ("17", "BKN", "Brooklyn", "Nets", "000000", "ffffff", "East"), ("30", "CHA", "Charlotte", "Hornets", "008ca8", "1d1060", "East"),
    ("4", "CHI", "Chicago", "Bulls", "ce1141", "000000", "East"), ("5", "CLE", "Cleveland", "Cavaliers", "860038", "bc945c", "East"),
    ("6", "DAL", "Dallas", "Mavericks", "0064b1", "bbc4ca", "West"), ("7", "DEN", "Denver", "Nuggets", "0e2240", "fec524", "West"),
    ("8", "DET", "Detroit", "Pistons", "1d428a", "c8102e", "East"), ("9", "GS", "Golden State", "Warriors", "fdb927", "1d428a", "West"),
    ("10", "HOU", "Houston", "Rockets", "ce1141", "000000", "West"), ("11", "IND", "Indiana", "Pacers", "002d62", "fdbb30", "East"),
    ("12", "LAC", "LA", "Clippers", "c8102e", "1d428a", "West"), ("13", "LAL", "Los Angeles", "Lakers", "552583", "fdb927", "West"),
    ("29", "MEM", "Memphis", "Grizzlies", "5d76a9", "12173f", "West"), ("14", "MIA", "Miami", "Heat", "98002e", "000000", "East"),
    ("15", "MIL", "Milwaukee", "Bucks", "00471b", "eee1c6", "East"), ("16", "MIN", "Minnesota", "Timberwolves", "0c2340", "236192", "West"),
    ("3", "NO", "New Orleans", "Pelicans", "0c2340", "c8102e", "West"), ("18", "NY", "New York", "Knicks", "1d428a", "f58426", "East"),
    ("25", "OKC", "Oklahoma City", "Thunder", "007ac1", "ef3b24", "West"), ("19", "ORL", "Orlando", "Magic", "0077c0", "c4ced4", "East"),
    ("20", "PHI", "Philadelphia", "76ers", "006bb6", "ed174c", "East"), ("21", "PHX", "Phoenix", "Suns", "1d1160", "e56020", "West"),
    ("22", "POR", "Portland", "Trail Blazers", "e03a3e", "000000", "West"), ("23", "SAC", "Sacramento", "Kings", "5a2d81", "63727a", "West"),
    ("24", "SA", "San Antonio", "Spurs", "c4ced4", "000000", "West"), ("28", "TOR", "Toronto", "Raptors", "d91244", "000000", "East"),
    ("26", "UTAH", "Utah", "Jazz", "4e008e", "79a3dc", "West"), ("27", "WSH", "Washington", "Wizards", "e31837", "002b5c", "East"),
]

NORMAL = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}

# A few players with full data; every team gets two generic players too.
STARS = [
    # id, name, team id, roster pos, depth positions, college, draft text, season line
    ("3945274", "Luka Doncic", "13", "G", ["pg", "sg"], None, "2018: Rd 1, Pk 3 (ATL)", dict(gp=20, min=36.5, pts=36.3, reb=6.6, ast=7.9, stl=1.95, blk=0.6, fgm=11.7, fga=25.5, fg3m=4.7, fg3a=13.2, ftm=8.4, fta=9.7, to=5.0, pf=3.2)),
    ("5104157", "Victor Wembanyama", "24", "C", ["pf", "c"], None, "2023: Rd 1, Pk 1 (SA)", dict(gp=21, min=33.0, pts=28.1, reb=12.4, ast=4.0, stl=1.2, blk=4.1, fgm=10.0, fga=20.0, fg3m=2.5, fg3a=7.0, ftm=5.6, fta=6.5, to=3.1, pf=2.4)),
    ("3112335", "Nikola Jokic", "7", "C", ["c"], None, "2014: Rd 2, Pk 41 (DEN)", dict(gp=19, min=35.0, pts=29.5, reb=13.0, ast=10.4, stl=1.6, blk=0.8, fgm=11.0, fga=19.0, fg3m=1.8, fg3a=4.5, ftm=5.7, fta=6.8, to=3.2, pf=2.9)),
    ("4277961", "Jaren Jackson Jr.", "29", "F", ["pf", "c"], "Michigan State", "2018: Rd 1, Pk 4 (MEM)", dict(gp=20, min=30.1, pts=21.6, reb=6.0, ast=1.8, stl=1.2, blk=2.2, fgm=7.5, fga=15.3, fg3m=1.9, fg3a=5.3, ftm=4.7, fta=5.9, to=2.0, pf=3.5)),
    ("5041935", "Cameron Boozer", "29", "F", ["pf", "c"], "Duke", "2026: Rd 1, Pk 2 (MEM)", dict(gp=4, min=24.0, pts=14.0, reb=8.0, ast=2.0, stl=0.8, blk=0.5, fgm=5.5, fga=11.0, fg3m=0.8, fg3a=2.4, ftm=2.2, fta=3.0, to=1.6, pf=2.5)),
    ("4594326", "Kris Murray", "29", "F", ["sf", "pf"], "Iowa", None, dict(gp=18, min=14.0, pts=5.1, reb=3.0, ast=0.9, stl=0.5, blk=0.3, fgm=2.0, fga=4.6, fg3m=0.7, fg3a=2.1, ftm=0.4, fta=0.6, to=0.5, pf=1.4)),
    ("3136193", "Devin Booker", "21", "G", ["sg"], "Kentucky", "2015: Rd 1, Pk 13 (PHX)", dict(gp=20, min=35.0, pts=26.0, reb=4.4, ast=6.6, stl=0.9, blk=0.3, fgm=8.9, fga=18.9, fg3m=2.4, fg3a=6.6, ftm=5.8, fta=6.5, to=3.0, pf=2.6)),
]


def team_name(team_id):
    t = next(t for t in TEAMS if t[0] == team_id)
    return f"{t[2]} {t[3]}"


def teams_response():
    return {"sports": [{"leagues": [{"teams": [{"team": {
        "id": t[0], "abbreviation": t[1], "displayName": f"{t[2]} {t[3]}", "shortDisplayName": t[3],
        "location": t[2], "name": t[3], "color": t[4], "alternateColor": t[5],
    }} for t in TEAMS]}]}]}


def standings():
    rows = []
    for i, t in enumerate(TEAMS):
        abbr = NORMAL.get(t[1], t[1])
        rows.append({"conference": "Eastern Conference" if t[6] == "East" else "Western Conference",
                     "conference_rank": (i % 15) + 1, "team": {"abbreviation": abbr, "name": f"{t[2]} {t[3]}"},
                     "wins": 14, "losses": 8, "win_pct": 0.636})
    return rows


def players_for(team_id):
    stars = [s for s in STARS if s[2] == team_id]
    generic = [(f"9{team_id.zfill(3)}0{i}", f"Player {team_id}-{i}", team_id, "G" if i == 1 else "F", ["sg"] if i == 1 else ["sf"], "State U",
                None, dict(gp=15, min=20.0 - i, pts=9.0 + i, reb=3.0, ast=2.0, stl=0.7, blk=0.3, fgm=3.5, fga=8.0, fg3m=1.0,
                           fg3a=3.0, ftm=1.0, fta=1.3, to=1.0, pf=2.0)) for i in (1, 2)]
    return stars + generic


def roster_response(team_id):
    t = next(t for t in TEAMS if t[0] == team_id)
    athletes = []
    for p in players_for(team_id):
        athletes.append({
            "id": p[0], "displayName": p[1], "firstName": p[1].split()[0], "lastName": p[1].split(" ", 1)[-1],
            "jersey": str(int(p[0]) % 40), "position": {"abbreviation": p[3]},
            "headshot": {"href": f"https://a.espncdn.com/i/headshots/nba/players/full/{p[0]}.png"},
            "age": 25, "displayHeight": "6-8", "displayWeight": "230 lbs",
            "college": {"name": p[5]} if p[5] else None, "experience": {"years": 3},
            "injuries": [{"status": "Out", "date": "2026-11-23T23:07Z"}] if p[0] == "5041935" else [],
        })
    return {"athletes": athletes, "coach": [{"firstName": "Head", "lastName": "Coach"}],
            "team": {"id": t[0], "abbreviation": t[1], "recordSummary": "14-8", "standingSummary": "2nd in Southwest Division" if t[1] == "MEM" else "3rd in Some Division"}}


def depth_chart(team_id):
    positions = {}
    for p in players_for(team_id):
        for pos in p[4]:
            positions.setdefault(pos, {"athletes": []})["athletes"].append({"id": p[0], "displayName": p[1]})
    return {"depthchart": [{"positions": positions}]}


LEAGUE_NAMES = {
    "general": ["gamesPlayed", "avgMinutes", "avgFouls", "avgRebounds"],
    "offensive": ["avgPoints", "avgFieldGoalsMade", "avgFieldGoalsAttempted", "fieldGoalPct", "avgThreePointFieldGoalsMade",
                  "avgThreePointFieldGoalsAttempted", "threePointFieldGoalPct", "avgFreeThrowsMade", "avgFreeThrowsAttempted",
                  "freeThrowPct", "avgAssists", "avgTurnovers", "fieldGoalsMade", "threePointFieldGoalsMade", "freeThrowsMade"],
    "defensive": ["avgSteals", "avgBlocks"],
}


def _pct(m, a):
    return round(100 * m / a, 1) if a else 0


def league_response(season=2027, scale=1.0):
    athletes = []
    for t in TEAMS:
        for p in players_for(t[0]):
            s = {k: (v * scale if k not in ("gp",) else v) for k, v in p[7].items()}
            gp = s["gp"]
            values = {
                "general": [gp, s["min"], s["pf"], s["reb"]],
                "offensive": [s["pts"], s["fgm"], s["fga"], _pct(s["fgm"], s["fga"]), s["fg3m"], s["fg3a"], _pct(s["fg3m"], s["fg3a"]),
                              s["ftm"], s["fta"], _pct(s["ftm"], s["fta"]), s["ast"], s["to"], s["fgm"] * gp, s["fg3m"] * gp, s["ftm"] * gp],
                "defensive": [s["stl"], s["blk"]],
            }
            athletes.append({
                "athlete": {"id": p[0], "displayName": p[1], "teamShortName": t[1], "teamId": t[0],
                            "position": {"abbreviation": p[3]}, "headshot": {"href": "x"}},
                "categories": [{"name": k, "values": v} for k, v in values.items()],
            })
    return {"categories": [{"name": k, "names": v} for k, v in LEAGUE_NAMES.items()], "athletes": athletes,
            "requestedSeason": {"year": season, "displayName": f"{season - 1}-{str(season)[2:]}"}}


def bio_response(player_id):
    p = next((p for t in TEAMS for p in players_for(t[0]) if p[0] == player_id), None)
    t = next(t for t in TEAMS if t[0] == p[2])
    athlete = {"id": p[0], "displayName": p[1], "firstName": p[1].split()[0], "lastName": p[1].split(" ", 1)[-1],
               "position": {"abbreviation": p[3], "displayName": "Forward"}, "team": {"abbreviation": t[1]},
               "headshot": {"href": f"https://a.espncdn.com/i/headshots/nba/players/full/{p[0]}.png"},
               "displayHeight": "6-8", "displayWeight": "230 lbs", "age": 25, "displayDOB": "1/1/2001",
               "displayBirthPlace": {"3945274": "Ljubljana, Slovenia", "3112335": "Sombor, Serbia", "5104157": "Le Chesnay, France"}.get(p[0], "Memphis, TN"), "displayExperience": "4th Season", "debutYear": 2022,
               "status": {"name": "Active"}, "active": True}
    if p[5]:
        athlete["college"] = {"id": str(sum(map(ord, p[5]))), "name": p[5]}
    if p[6]:
        athlete["displayDraft"] = p[6]
    return {"athlete": athlete}


AVG_NAMES = ["gamesPlayed", "gamesStarted", "avgMinutes", "avgFieldGoalsMade-avgFieldGoalsAttempted", "fieldGoalPct",
             "avgThreePointFieldGoalsMade-avgThreePointFieldGoalsAttempted", "threePointFieldGoalPct",
             "avgFreeThrowsMade-avgFreeThrowsAttempted", "freeThrowPct", "avgOffensiveRebounds", "avgDefensiveRebounds",
             "avgRebounds", "avgAssists", "avgBlocks", "avgSteals", "avgFouls", "avgTurnovers", "avgPoints"]


def _avg_row(s, gp):
    return [str(gp), str(gp), f"{s['min']:.1f}", f"{s['fgm']:.1f}-{s['fga']:.1f}", f"{_pct(s['fgm'], s['fga'])}",
            f"{s['fg3m']:.1f}-{s['fg3a']:.1f}", f"{_pct(s['fg3m'], s['fg3a'])}", f"{s['ftm']:.1f}-{s['fta']:.1f}",
            f"{_pct(s['ftm'], s['fta'])}", "1.0", f"{s['reb'] - 1:.1f}", f"{s['reb']:.1f}", f"{s['ast']:.1f}", f"{s['blk']:.1f}",
            f"{s['stl']:.1f}", f"{s['pf']:.1f}", f"{s['to']:.1f}", f"{s['pts']:.1f}"]


def stats_response(player_id):
    p = next((p for t in TEAMS for p in players_for(t[0]) if p[0] == player_id), None)
    cur = p[7]
    prev = {k: v * 0.9 for k, v in cur.items()}
    rows = [
        {"season": {"year": 2026, "displayName": "2025-26"}, "teamId": p[2], "stats": _avg_row(prev, 70)},
        {"season": {"year": 2027, "displayName": "2026-27"}, "teamId": p[2], "stats": _avg_row(cur, int(cur["gp"]))},
    ]
    career_gp = 450 if p[0] in ("3945274", "3112335", "3136193", "4277961") else 90
    return {"teams": [{"id": t[0], "abbreviation": t[1]} for t in TEAMS],
            "categories": [{"name": "averages", "names": AVG_NAMES, "statistics": rows, "totals": _avg_row(prev, career_gp)}]}


GAMELOG_NAMES = ["minutes", "fieldGoalsMade-fieldGoalsAttempted", "fieldGoalPct", "threePointFieldGoalsMade-threePointFieldGoalsAttempted",
                 "threePointPct", "freeThrowsMade-freeThrowsAttempted", "freeThrowPct", "totalRebounds", "assists", "blocks",
                 "steals", "fouls", "turnovers", "points"]


def gamelog_response(player_id, season=None):
    """Every player's team "plays" the same 7 nights; Phoenix players are on the other side
    (so Lakers vs Suns players have a head-to-head record)."""

    season = int(season or 2027)
    p = next((p for t in TEAMS for p in players_for(t[0]) if p[0] == player_id), None)
    suns = p and p[2] == "21"
    events, rows = {}, []
    for i in range(7):
        event_id = f"40188{season % 100}{i}"
        won = bool(i % 3)
        if suns:
            won = not won
        events[event_id] = {"id": event_id, "gameDate": f"{season - 1}-11-{20 + i:02d}T00:30:00.000+00:00", "atVs": "vs" if i % 2 else "@",
                            "opponent": {"abbreviation": "LAL" if suns else "PHX"}, "gameResult": "W" if won else "L", "score": "110-104"}
        pts = 20 + i
        rows.append({"eventId": event_id, "stats": ["34", f"{8 + i % 3}-{17 + i % 2}", "50.0", "2-6", "33.3", "3-4", "75.0",
                                                    str(6 + i), "5", "1", "2", "2", "3", str(pts)]})
    playoff = {"id": f"40199{season % 100}1", "gameDate": f"{season}-05-01T00:30:00.000+00:00", "atVs": "vs",
               "opponent": {"abbreviation": "LAL" if suns else "PHX"}, "gameResult": "L" if suns else "W", "score": "100-98"}
    types = [{"displayName": f"{season - 1}-{str(season)[2:]} Regular Season", "categories": [{"events": rows}]},
             {"displayName": f"{season - 1}-{str(season)[2:]} Preseason", "categories": [{"events": [{"eventId": "999", "stats": ["1"] * 14}]}]}]
    if season < 2027:
        events[playoff["id"]] = playoff
        types.insert(0, {"displayName": f"{season - 1}-{str(season)[2:]} Postseason", "categories": [{"events": [
            {"eventId": playoff["id"], "stats": ["40", "10-20", "50.0", "2-5", "40.0", "4-4", "100", "8", "6", "1", "1", "2", "2", "26"]}]}]})
    return {"names": GAMELOG_NAMES, "events": events, "seasonTypes": types}


def schedule_response(team_id):
    t = next(t for t in TEAMS if t[0] == team_id)
    other = TEAMS[(TEAMS.index(t) + 1) % len(TEAMS)]
    events = []
    for i in range(10):
        done = i < 6
        events.append({
            "id": f"40177{team_id.zfill(2)}{i}", "date": f"2026-{11 if done else 12}-{(10 + i) if done else (6 + i):02d}T00:00Z",
            "competitions": [{"competitors": [
                {"homeAway": "home", "team": {"abbreviation": t[1]}, "score": {"value": 110 + i, "displayValue": str(110 + i)} if done else None, "winner": done and i % 2 == 0},
                {"homeAway": "away", "team": {"abbreviation": other[1]}, "score": {"value": 105, "displayValue": "105"} if done else None, "winner": done and i % 2 == 1},
            ], "status": {"type": {"state": "post" if done else "pre", "completed": done, "shortDetail": "Final" if done else "12/12 - 7:00 PM EST"}}}],
        })
    return {"team": {"recordSummary": "14-8", "standingSummary": "2nd in Southwest Division"}, "events": events}


TEAM_NAMES = {
    # The real byteam definitions (checked against the live endpoint).
    "general": ["totalRebounds", "avgRebounds", "avgRebounds", "teamAssistTurnoverRatio", "technicalFouls", "rebounds",
                "assistTurnoverRatio", "gamesPlayed", "avgFouls", "fouls"],
    "defensive": ["defensiveRebounds", "avgDefensiveRebounds", "avgSteals", "avgBlocks", "blocks", "steals"],
    "offensive": ["avgPoints", "fieldGoalPct", "threePointFieldGoalPct", "freeThrowPct", "avgTurnovers", "turnovers",
                  "avgFieldGoalsMade", "avgFieldGoalsAttempted", "avgThreePointFieldGoalsMade", "avgThreePointFieldGoalsAttempted",
                  "avgFreeThrowsMade", "avgFreeThrowsAttempted", "avgOffensiveRebounds", "avgAssists", "points", "fieldGoalsMade",
                  "fieldGoalsAttempted", "threePointFieldGoalsMade", "threePointFieldGoalsAttempted", "freeThrowsMade",
                  "freeThrowsAttempted", "offensiveRebounds", "assists", "offensiveReboundPct", "scoringEfficiency",
                  "shootingEfficiency", "threePointPct"],
    "differential": ["avgPointsDifferential"],
}


def _team_side(gp, pts, fgm, fga, tpm, tpa, ftm, fta, oreb, dreb, ast, to, stl, blk):
    reb = oreb + dreb
    return {
        "general": [reb * gp, reb, reb, 1.5, 0, reb * gp, 1.5, gp, 19.0, 19.0 * gp],
        "defensive": [dreb * gp, dreb, stl, blk, blk * gp, stl * gp],
        "offensive": [pts, 100 * fgm / fga, 100 * tpm / tpa, 100 * ftm / fta, to, to * gp, fgm, fga, tpm, tpa, ftm, fta, oreb, ast,
                      pts * gp, fgm * gp, fga * gp, tpm * gp, tpa * gp, ftm * gp, fta * gp, oreb * gp, ast * gp, 25.0, 1.3, 0.55,
                      100 * tpm / tpa],
    }


def team_stats_response():
    rows = []
    for i, t in enumerate(TEAMS):
        gp = 22
        own = _team_side(gp, 110 + i * 0.4, 40 + i * 0.1, 88.0, 12 + (i % 7) * 0.5, 34.0, 18.0, 23.0, 10.0, 33.0, 26.0, 13.0, 7.0 + i % 4, 5.0)
        opp = _team_side(gp, 118 - i * 0.3, 41.0, 87.0, 13.0, 35.0, 17.0, 22.0, 10.5, 32.0, 25.0, 14.0, 7.5, 4.8)
        cats = []
        for name in ("general", "defensive", "offensive"):
            cats.append({"name": name, "displayName": f"Own {name.title()}", "values": own[name]})
            cats.append({"name": name, "displayName": f"Opponent {name.title()}", "values": opp[name]})
        cats.append({"name": "differential", "displayName": "Own Differential", "values": [1.0]})
        rows.append({"team": {"abbreviation": t[1]}, "categories": cats})
    return {"teams": rows, "categories": [{"name": k, "names": v} for k, v in TEAM_NAMES.items()]}


def news_response():
    return {"articles": [
        {"id": 1, "headline": "Grizzlies win third straight", "description": "Memphis rolls.", "published": "2026-12-04T03:00:00Z",
         "type": "Recap", "links": {"web": {"href": "https://www.espn.com/nba/recap"}}, "images": [{"url": "https://a.espncdn.com/x.jpg"}],
         "categories": [{"type": "league"}, {"type": "team", "teamId": 29}, {"type": "team", "teamId": 21}]},
        {"id": 2, "headline": "Wembanyama blocks eight", "description": "Spurs win.", "published": "2026-12-03T03:00:00Z",
         "type": "Recap", "links": {"web": {"href": "https://www.espn.com/nba/recap2"}}, "images": [],
         "categories": [{"type": "team", "teamId": 24}, {"type": "athlete", "athleteId": 5104157}]},
        {"id": 3, "headline": "Doncic scores 40 in Lakers win", "description": "Luka was rolling.", "published": "2026-12-04T05:00:00Z",
         "type": "Story", "links": {"web": {"href": "https://www.espn.com/nba/story/luka"}}, "images": [],
         "categories": [{"type": "team", "teamId": 13}, {"type": "athlete", "athleteId": 3945274}]},
    ]}


AWARDS = {"3112335": [(2021, 33), (2022, 33), (2024, 33), (2023, 43), (2021, 44), (2022, 44), (2023, 45), (2024, 44)],
          "3945274": [(2019, 35), (2020, 44), (2021, 44), (2022, 44), (2024, 44)]}


def awards_response(player_id):
    return {"count": len(AWARDS.get(player_id, [])), "items": [
        {"$ref": f"http://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/seasons/{y}/awards/{a}?lang=en"}
        for y, a in AWARDS.get(player_id, [])]}


def summary_response(event_id):
    return {"header": {"season": {"type": 2}, "competitions": [{"date": "2026-11-20T00:30Z", "status": {"period": 4, "type": {"state": "post", "completed": True, "shortDetail": "Final"}},
            "competitors": [{"homeAway": "home", "team": {"abbreviation": "LAL", "displayName": "Los Angeles Lakers"}, "score": "112", "winner": True},
                            {"homeAway": "away", "team": {"abbreviation": "PHX", "displayName": "Phoenix Suns"}, "score": "104", "winner": False}]}]},
            "boxscore": {"players": []}, "plays": []}


def respond(url, params=None):
    """Route a request URL to the fake response (like the real endpoints)."""

    params = params or {}
    if url.endswith("/teams"):
        return teams_response()
    if m := re.search(r"/teams/(\d+)/roster$", url):
        return roster_response(m.group(1))
    if m := re.search(r"/teams/(\d+)/schedule$", url):
        return schedule_response(m.group(1))
    if url.endswith("/statistics/byathlete"):
        season = int(params.get("season") or 2027)
        return league_response(season, 1.0 if season == 2027 else 0.9)
    if url.endswith("/statistics/byteam"):
        return team_stats_response()
    if url.endswith("/news"):
        return news_response()
    if m := re.search(r"/athletes/(\d+)/stats$", url):
        return stats_response(m.group(1))
    if m := re.search(r"/athletes/(\d+)/gamelog$", url):
        return gamelog_response(m.group(1), params.get("season"))
    if m := re.search(r"/athletes/(\d+)$", url):
        return bio_response(m.group(1))
    if m := re.search(r"/athletes/(\d+)/awards$", url):
        return awards_response(m.group(1))
    if url.endswith("/summary"):
        return summary_response(params.get("event"))
    raise AssertionError(f"unexpected URL {url}")
