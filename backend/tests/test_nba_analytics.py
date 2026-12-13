"""nba_analytics: play-by-play on/off, clutch, lineups and shot distances, on hand-checked games.

The plays use ESPN's exact text and participant order (checked against a live ESPN summary)."""

import nba_analytics as an


HOME = ["h1", "h2", "h3", "h4", "h5", "h6"]
AWAY = ["a1", "a2", "a3", "a4", "a5", "a6"]


def name(pid):
    return pid.upper()


def box(stats=None):
    stats = stats or {}
    def team(abbr, ids):
        return {"abbr": abbr, "players": [{"id": p, "name": name(p), "starter": p[-1] in "12345", "dnp": False,
                                            "stats": stats.get(p, {})} for p in ids]}
    return [team("BOS", HOME), team("DET", AWAY)]


def P(period, clock, text, team, athletes=(), score=None):
    play = {"period": period, "clock": clock, "text": text, "team": team, "athletes": list(athletes)}
    if score:
        play["home_score"], play["away_score"] = score
    return play


def game(plays, stats=None, final=True):
    # Fill the running score forward like ESPN does on every play.
    h = a = 0
    for p in plays:
        if "home_score" in p:
            h, a = p["home_score"], p["away_score"]
        p["home_score"], p["away_score"] = h, a
    return {"header": {"home": {"abbr": "BOS"}, "away": {"abbr": "DET"}, "state": "post" if final else "in"},
            "box": box(stats), "plays": plays, "final": final}


def first_half():
    return game([
        P(1, "11:40", "A1 makes 24-foot three point jumper (A2 assists)", "DET", ["a1", "a2"], (0, 3)),
        P(1, "11:20", "H1 misses 12-foot pullup jump shot", "BOS", ["h1"]),
        P(1, "11:18", "A3 defensive rebound", "DET", ["a3"]),
        P(1, "11:00", "A4 lost ball turnover (H2 steals)", "DET", ["a4", "h2"]),
        P(1, "10:50", "H2 makes 2-foot layup", "BOS", ["h2"], (2, 3)),
        P(1, "10:50", "A5 shooting foul", "DET", ["a5"]),
        P(1, "10:50", "H2 makes free throw 1 of 1", "BOS", ["h2"], (3, 3)),
        P(1, "10:40", "H6 enters the game for H1", "BOS", ["h6", "h1"]),
        P(1, "10:20", "H3 blocks A1 's 5-foot driving layup", "BOS", ["a1", "h3"]),
        P(1, "10:18", "Pistons offensive team rebound", "DET"),
        P(1, "10:00", "A1 makes free throw 1 of 2", "DET", ["a1"], (3, 4)),
        P(1, "10:00", "A1 misses free throw 2 of 2", "DET", ["a1"]),
        P(1, "9:58", "H6 defensive rebound", "BOS", ["h6"]),
        P(1, "26.0", "H6 makes 26-foot three point jumper (H3 assists)", "BOS", ["h6", "h3"], (6, 4)),
        P(1, "0.0", "End of the 1st Quarter", None),
        # Quarter break: H1 back in for H6. ESPN doesn't log it.
        P(2, "11:30", "H1 makes 15-foot jump shot (H4 assists)", "BOS", ["h1", "h4"], (8, 4)),
        P(2, "11:10", "A6 enters the game for A5", "DET", ["a6", "a5"]),
        P(2, "11:00", "A1 misses 25-foot three point jumper", "DET", ["a1"]),
        P(2, "10:58", "H5 defensive rebound", "BOS", ["h5"]),
        P(2, "10:40", "H3 bad pass\nturnover (A2 steals)", "BOS", ["h3", "a2"]),
        P(2, "10:30", "A3 makes 8-foot hook shot", "DET", ["a3"], (8, 6)),
        P(2, "10:20", "H2 personal foul", "BOS", ["h2"]),
        P(2, "0.0", "End of the 2nd Quarter", None),
    ])


def test_clock_and_elapsed_handle_seconds_under_a_minute_and_overtime():
    assert an.clock_seconds("10:51") == 651
    assert an.clock_seconds("26.0") == 26.0          # 26 seconds, not 26 minutes
    assert an.elapsed(1, "12:00") == 0
    assert an.elapsed(4, "0.0") == 2880
    assert an.elapsed(5, "4:00") == 2880 + 60        # OT is 5 minutes
    assert an.elapsed(6, "5:00") == 2880 + 300


def test_classify_reads_espn_text_and_participant_order():
    sub = an.classify({"text": "Derrick White enters the game for Baylor Scheierman", "athletes": ["1", "2"]})
    assert (sub["kind"], sub["in"], sub["out"]) == ("sub", "1", "2")
    block = an.classify({"text": "Jayson Tatum blocks Ausar Thompson 's 7-foot driving floating jump shot", "athletes": ["9", "8"]})
    assert (block["kind"], block["player"], block["blocker"], block["made"], block["distance"]) == ("fga", "9", "8", False, 7)
    three = an.classify({"text": "Neemias Queta makes 23-foot three point jumper (Payton Pritchard assists)", "athletes": ["1", "2"]})
    assert three["three"] and three["made"] and three["assister"] == "2"
    tov = an.classify({"text": "Elijah Harkless bad pass\nturnover (Derrick White steals)", "athletes": ["1", "2"]})
    assert (tov["kind"], tov["stealer"]) == ("tov", "2")
    ft = an.classify({"text": "Mitchell Robinson misses free throw 2 of 2", "athletes": ["1"]})
    assert ft["kind"] == "ft" and ft["last"] and not ft["made"]
    tech = an.classify({"text": "Paul George makes technical free throw 1 of 1", "athletes": ["1"]})
    assert tech["technical"] and not tech["last"]
    team_reb = an.classify({"text": "Celtics defensive team rebound", "athletes": []})
    assert team_reb["kind"] == "reb" and team_reb["player"] is None and not team_reb["offensive"]


def test_possessions_count_and_ones_once():
    evs, _ = an.events(first_half())
    ends = an.possession_ends(evs)
    by_side = {"home": 0, "away": 0}
    for side in ends.values():
        by_side[side] += 1
    # BOS: DET rebound, and-one FT (not the layup too), H6 three, H1 jumper, H3 turnover
    # DET: A1 three, A4 turnover, H6 rebound, H5 rebound, A3 hook
    assert by_side == {"home": 5, "away": 5}
    layup = next(e for e in evs if e["text"] == "H2 makes 2-foot layup")
    assert layup["seq"] not in ends


def test_quarter_break_lineup_is_worked_out_and_stints_are_exact():
    stints, problems, _, _ = an.stints(first_half())
    assert problems == []
    assert all(s["complete"] for s in stints)
    q2 = [s for s in stints if s["period"] == 2]
    assert sorted(q2[0]["home"]) == ["h1", "h2", "h3", "h4", "h5"]           # H1 back, found from his Q2 play
    assert sorted(q2[0]["away"]) == ["a1", "a2", "a3", "a4", "a5"]           # A4 had no Q2 play: carried over
    assert sorted(q2[1]["away"]) == ["a1", "a2", "a3", "a4", "a6"]
    assert [(s["start"], s["end"]) for s in stints] == [(0, 80), (80, 720), (720, 770), (770, 1440)]


def test_on_off_ratings_by_hand():
    result = an.on_off([first_half()])
    h1 = next(p for p in result["players"] if p["id"] == "h1")
    assert h1["on"]["minutes"] == round(800 / 60, 1)
    assert (h1["on"]["pts_for"], h1["on"]["pts_against"], h1["on"]["poss_for"], h1["on"]["poss_against"]) == (5, 5, 4, 4)
    assert (h1["on"]["ortg"], h1["on"]["drtg"], h1["on"]["net"]) == (125.0, 125.0, 0.0)
    assert (h1["off"]["ortg"], h1["off"]["drtg"], h1["off"]["net"]) == (300.0, 100.0, 200.0)
    assert h1["on_minus_off"]["net"] == -200.0
    assert result["coverage"] == 1.0


def test_on_off_adds_games_up_before_rating():
    one = an.on_off([first_half()])
    two = an.on_off([first_half(), first_half()])
    h1_one = next(p for p in one["players"] if p["id"] == "h1")
    h1_two = next(p for p in two["players"] if p["id"] == "h1")
    assert h1_two["on"]["poss_for"] == 2 * h1_one["on"]["poss_for"]
    assert h1_two["on"]["ortg"] == h1_one["on"]["ortg"] and h1_two["games"] == 2


def test_unknowable_lineup_is_left_out_not_guessed():
    g = first_half()
    g["plays"] = [p for p in g["plays"] if p["text"] != "H2 personal foul"]    # H2 now invisible in Q2
    result = an.on_off([g])
    assert result["coverage"] == 0.5
    assert any("Period 2, BOS" in p for p in result["problems"])
    team = an.on_off_counts(g)["teams"]["home"]
    assert team["pts_for"] == 6                                               # only Q1 counted


def test_play_totals_are_checked_against_the_box_score():
    stats = {"h2": {"PTS": "3", "REB": "0", "AST": "0", "STL": "1", "BLK": "0", "TO": "0", "FG": "1-1", "3PT": "0-0", "FT": "1-1"},
             "h6": {"PTS": "3", "REB": "1", "AST": "0", "STL": "0", "BLK": "0", "TO": "0", "FG": "1-1", "3PT": "1-1", "FT": "0-0"},
             "a1": {"PTS": "5", "REB": "0", "AST": "0", "STL": "0", "BLK": "0", "TO": "0", "FG": "1-3", "3PT": "1-2", "FT": "1-2"}}
    g = first_half()
    g["box"] = box(stats)
    issues = an.validate(g)
    assert [(i["player"], i["stat"]) for i in issues] == [("A1", "PTS")]      # A1 really has 4 (3 + 1 FT)


def clutch_game(end_score_tied=False):
    plays = [
        P(4, "6:00", "H1 makes 2-foot layup", "BOS", ["h1"], (90, 80)),
        P(4, "4:30", "A1 makes 25-foot three point jumper", "DET", ["a1"], (90, 83)),
        P(4, "3:00", "A2 makes 24-foot three point jumper", "DET", ["a2"], (90, 86)),     # margin 4: clutch from here on
        P(4, "2:00", "H1 makes 12-foot jump shot (H2 assists)", "BOS", ["h1", "h2"], (92, 86)),
        P(4, "1:00", "H3 makes 26-foot three point jumper", "BOS", ["h3"], (95, 86)),    # margin 9: still clutch
        P(4, "12.4", "A3 misses 3-foot layup", "DET", ["a3"]),
        P(4, "10.1", "H4 defensive rebound", "BOS", ["h4"]),
        P(4, "0.0", "End of the 4th Quarter", None),
    ]
    return game(plays)


def test_clutch_starts_once_close_and_stays_on():
    c = an.clutch(clutch_game())
    assert c["clutch"]
    assert c["started"] == {"period": 4, "clock": "3:00", "score": {"home": 90, "away": 86}}   # right after the three
    home, away = c["teams"]["home"], c["teams"]["away"]
    assert (home["PTS"], away["PTS"]) == (5, 0)                     # the 3:00 three was before it turned clutch
    assert (home["FGM"], home["FGA"], home["3PM"], home["3PA"]) == (2, 2, 1, 1)
    assert (away["FGM"], away["FGA"], away["FG%"]) == (0, 1, 0.0)
    assert home["possessions"] == 2 and away["possessions"] == 1
    assert home["ORTG"] == 250.0 and home["DRTG"] == 0.0 and home["NET"] == 250.0
    assert (home["result"], away["result"]) == ("W", "L")
    h1 = next(p for p in c["players"] if p["id"] == "h1")
    assert (h1["PTS"], h1["FGM"], h1["FGA"]) == (2, 1, 1)
    assert next(p for p in c["players"] if p["id"] == "h2")["AST"] == 1
    assert next(p for p in c["players"] if p["id"] == "h4")["REB"] == 1


def test_no_clutch_when_never_close_late():
    g = game([P(4, "8:00", "H1 makes 2-foot layup", "BOS", ["h1"], (108, 90)),
              P(4, "4:00", "H1 makes 2-foot layup", "BOS", ["h1"], (110, 90)), P(4, "0.0", "End of the 4th Quarter", None)])
    assert an.clutch(g)["clutch"] is False


def test_overtime_is_clutch():
    g = game([
        P(4, "8:00", "H1 makes 2-foot layup", "BOS", ["h1"], (100, 90)),
        P(4, "30.0", "A1 makes 25-foot three point jumper", "DET", ["a1"], (100, 100)),   # tied late: clutch
        P(4, "0.0", "End of the 4th Quarter", None),
        P(5, "4:00", "A2 makes 2-foot layup", "DET", ["a2"], (100, 102)),
        P(5, "0.0", "End of the 1st Overtime", None),
    ], final=True)
    c = an.clutch(g)
    assert c["started"]["clock"] == "30.0"
    assert c["teams"]["away"]["PTS"] == 2 and c["teams"]["away"]["result"] == "W"     # the tying three came at margin 10
    assert c["minutes"] == round((2880 + 300 - (2880 - 30)) / 60, 1)


def test_shot_profile_keeps_threes_twos_and_free_throws_apart():
    prof = an.shot_profile([first_half()])
    bands = {b["band"]: b for b in prof["bands"]}
    assert (bands["0-4 ft"]["FGM"], bands["0-4 ft"]["FGA"]) == (1, 1)        # H2 layup
    assert (bands["5-9 ft"]["FGM"], bands["5-9 ft"]["FGA"]) == (1, 2)        # A1 blocked 5 ft, A3 hook 8 ft
    assert (bands["10-15 ft"]["FGM"], bands["10-15 ft"]["FGA"]) == (1, 2)
    assert (bands["3PT"]["FGM"], bands["3PT"]["FGA"]) == (2, 3)
    assert prof["free_throws"] == {"FTM": 2, "FTA": 3, "FT%": 66.7}
    assert prof["points"] == 14                                               # 8 + 6, matches the score


def test_lineup_ratings_are_real_units_only():
    units = an.lineup_ratings([first_half()])
    bos_starters = next(u for u in units if u["team"] == "BOS" and sorted(p["id"] for p in u["players"]) == HOME[:5])
    assert bos_starters["minutes"] == round(800 / 60, 1)
    assert (bos_starters["pts_for"], bos_starters["pts_against"]) == (5, 5)


def test_quarter_splits_add_up_to_the_game():
    q = an.quarter_splits(first_half())
    assert [r["label"] for r in q] == ["Q1", "Q2"]
    assert (q[0]["teams"]["home"]["PTS"], q[0]["teams"]["away"]["PTS"]) == (6, 4)
    assert (q[1]["teams"]["home"]["PTS"], q[1]["teams"]["away"]["PTS"]) == (2, 2)
    assert q[0]["teams"]["home"]["possessions"] + q[1]["teams"]["home"]["possessions"] == 5
    h6 = next(p for p in q[0]["players"] if p["id"] == "h6")
    assert (h6["PTS"], h6["3PM"], h6["REB"]) == (3, 1, 1)


def test_assist_points_created_and_ast_to():
    rows = {r["id"]: r for r in an.passing([first_half()])}
    assert (rows["a2"]["AST"], rows["a2"]["AST_PTS"], rows["a2"]["AST_3"]) == (1, 3, 1)     # assisted A1's three
    assert (rows["h3"]["AST_PTS"], rows["h3"]["TOV"], rows["h3"]["AST/TO"]) == (3, 1, 1.0)
    assert rows["h4"]["AST_PTS"] == 2 and rows["h4"]["AST/TO"] is None                       # no turnovers: undefined, not infinite
    assert (rows["h2"]["FGM_unassisted"], rows["h2"]["assisted_pct"]) == (1, 0.0)


def test_mock_lineup_never_invents_a_combined_rating():
    m = an.mock_lineup(["h1", "h2", "h3", "h4", "h5"], [first_half()])
    assert m["projection"] is None and "rating" not in json_keys(m)
    assert m["played_together"]["minutes"] == round(800 / 60, 1)                               # the real starting five
    other = an.mock_lineup(["h1", "h6", "a1", "a2", "a3"], [first_half()])                     # never on the floor together
    assert other["played_together"] is None
    assert all(p["on"] is not None for p in other["players"])                                   # each player's own numbers stay
    assert any(set(x["players"]) == {"a1", "a2"} for x in other["pairs_minutes"])


def json_keys(d):
    out = set()
    if isinstance(d, dict):
        for k, v in d.items():
            out.add(k)
            out |= json_keys(v)
    elif isinstance(d, list):
        for v in d:
            out |= json_keys(v)
    return out


def test_threes_and_heaves_as_espn_writes_them():
    """Real ESPN wording (Dec 2026 games), checked against ESPN's own box scores."""
    c = lambda text, pts=0, xy=None: an.classify({"text": text, "athletes": ["1", "2"], "points": pts, "xy": xy})  # noqa: E731
    assert c("Derrick White makes 25-foot running jump shot (Jayson Tatum assists)", 3)["three"] is True   # no "three", worth 3
    assert c("Derrick White makes 26-foot three pointer (Neemias Queta assists)", 3)["three"] is True
    assert c("Devin Vassell misses 26-foot running jump shot")["three"] is True                          # 24+ feet
    assert c("Saddiq Bey misses 23-foot running jump shot", xy=[2, 0])["three"] is True                  # corner
    assert c("Jalen Brunson misses 23-foot running jump shot", xy=[48, 6])["three"] is True
    assert c("Trey Murphy III misses 22-foot step back jumpshot", xy=[12, 19])["three"] is False         # inside the arc
    assert c("Sam Hauser makes 20-foot jumper (Jayson Tatum assists)", 2)["three"] is False
    assert c("Sam Hauser misses heave jump shot")["kind"] == "heave"                                     # not an FGA in ESPN's box
