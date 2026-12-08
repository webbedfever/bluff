"""Round 8: availability posts, injury reports 3 hours before tip-off, lineup name matching, the voice of
editorial posts, and comeback lines only for verified returns. Fixed clock times (7 p.m. Eastern game
days) so the tests never depend on the time of day they run."""

import json
from datetime import datetime, timedelta

from sqlalchemy import select

import db as db_module
from models import StoryEvent
from sportsroom import config, detect, detect_live, performance, service, voice, writer
from tests.conftest import without_closer
from tests.test_sportsroom import TEAMS, ctx
from tests.test_sportsroom_live import ALL, ROSTERS, espn_row, espn_feed

CFG = config.DEFAULTS
TIP = datetime(2026, 12, 9, 0, 0)          # 7:00 p.m. Eastern, Dec 8
TEAMS.update({"MIA": {"abbr": "MIA", "name": "Miami Heat", "short": "Heat"},
              "CHA": {"abbr": "CHA", "name": "Charlotte Hornets", "short": "Hornets"}})


def game(start=TIP, gid="g9", away="MEM", home="SAS"):
    return {"id": gid, "scheduled_start": start.isoformat() + "Z", "status_state": "pre",
            "visitor_abbreviation": away, "home_abbreviation": home}


def feeds(rows, at):
    return {"injuries": detect_live.parse_injury_feed(espn_feed(rows), ALL), "injuries_at": at, "lineups": [], "lineups_at": None}


# ---------------------------------------------------------
# Injury report: 3 hours before tip-off
# ---------------------------------------------------------

def test_the_injury_report_comes_three_hours_before_tip_off():
    rows = {"MEM": [espn_row("32", "Ja Morant", "Questionable", "Ankle")], "SAS": []}
    for minutes_before, expected in ((200, 0), (181, 0), (179, 1), (120, 1), (4, 0)):
        now = TIP - timedelta(minutes=minutes_before)
        out = detect_live.matchup_reports([game()], feeds(rows, now - timedelta(minutes=2)), ROSTERS, ctx(), CFG, now)
        assert len(out) == expected, minutes_before


def test_a_saved_two_hour_setting_moves_to_three_hours_once(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        config.put_setting(db, "config", {**json.loads(json.dumps(CFG)), "injury_report": {**CFG["injury_report"], "hours_before_tip": 2}})
        db.commit()
        assert config.load(db)["injury_report"]["hours_before_tip"] == 3
        db.commit()
        config.save(db, {"injury_report": {"hours_before_tip": 2}})       # an admin choosing 2 afterwards is respected
        db.commit()
        assert config.load(db)["injury_report"]["hours_before_tip"] == 2


# ---------------------------------------------------------
# "<Player> is available tonight against the <Team>."
# ---------------------------------------------------------

def run_updates(prev_rows, new_rows, was_listed, now=TIP - timedelta(minutes=90)):
    prev, _ = detect_live.status_updates([game()], feeds(prev_rows, now - timedelta(minutes=30)), None, ROSTERS, ctx(), CFG, now - timedelta(minutes=30))
    _, snap = detect_live.status_updates([game()], feeds(prev_rows, now - timedelta(minutes=20)), prev or {"players": {}}, ROSTERS, ctx(), CFG, now - timedelta(minutes=20))
    events, _ = detect_live.status_updates([game()], feeds(new_rows, now - timedelta(minutes=1)), snap, ROSTERS, ctx(), CFG, now, was_listed)
    return events


def test_available_only_for_a_player_on_that_games_report():
    before = {"MEM": [espn_row("32", "Ja Morant", "Questionable", "Ankle")], "SAS": []}
    after = {"MEM": [espn_row("32", "Ja Morant", "Available", "Ankle")], "SAS": []}
    ev = run_updates(before, after, lambda pid, gid: (pid, gid) == ("32", "g9"))
    assert [e["kind"] for e in ev] == ["player_available"] and ev[0]["dedupe_key"] == "available:32:g9"
    f = ev[0]["facts"]
    assert f["verified"] and f["was_on_report"] and f["previous"] == "questionable"
    d = writer.template_write(f, "k")
    assert d["caption"] == "Ja Morant is available tonight against the Spurs."
    assert writer.check(d, f, (["Ja Morant"], list(TEAMS.values()) + ALL)) == [] and not writer.EMOJI.search(d["caption"])
    # Not on this game's report (Bluff has no record of it): no post at all.
    assert run_updates(before, after, lambda pid, gid: False) == []


def test_dropping_off_the_report_is_not_called_available():
    before = {"MEM": [espn_row("32", "Ja Morant", "Questionable", "Ankle")], "SAS": []}
    now = TIP - timedelta(minutes=90)
    snap, events = None, []
    for i, rows in enumerate((before, before, {"MEM": [], "SAS": []}, {"MEM": [], "SAS": []})):
        at = now + timedelta(minutes=10 * i)
        ev, snap = detect_live.status_updates([game()], feeds(rows, at), snap, ROSTERS, ctx(), CFG, at, lambda pid, gid: True)
        events += ev
    assert [(e["kind"], e["facts"]["change"]) for e in events] == [("player_status", "removed")]     # never "available"


def test_was_listed_reads_bluffs_own_report_for_that_game(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        report = {"kind": "matchup_injury_report", "away": {"players": [{"id": "32", "status": "questionable"}]}, "home": {"players": []}}
        db.add(StoryEvent(dedupe_key="matchup_injuries:g9", kind="matchup_injury_report", score=95, game_id="g9",
                          facts_json=json.dumps(report), status="drafted"))
        db.add(StoryEvent(dedupe_key="status:41:g8:none>out", kind="player_status", score=80, game_id="g8",
                          facts_json=json.dumps({"player": {"id": "41"}, "status": "out"}), status="drafted"))
        db.commit()
        listed = detect_live.listed_for_game(db)
        assert listed("32", "g9") and listed("41", "g8")
        assert not listed("32", "g8") and not listed("41", "g9") and not listed("99", "g9")


def test_one_availability_post_per_player_and_game(db_url):
    db_module.init_db(db_url)
    before = {"MEM": [espn_row("32", "Ja Morant", "Questionable", "Ankle")], "SAS": []}
    after = {"MEM": [espn_row("32", "Ja Morant", "Available", "Ankle")], "SAS": []}
    with db_module.SessionLocal() as db:
        for _ in range(3):
            detect.record(db, run_updates(before, after, lambda pid, gid: True), CFG)
        db.commit()
        assert db.scalars(select(StoryEvent.dedupe_key).where(StoryEvent.kind == "player_available")).all() == ["available:32:g9"]
    assert service.category_of("player_available") == "player_available" and CFG["auto_publish"]["player_available"] is True


# ---------------------------------------------------------
# Lineups: the same names with accents or punctuation
# ---------------------------------------------------------

def test_dec7_heat_and_hornets_lineups_now_verify():
    """Dec 7: both lineups were detected and drafted, but held for an admin because PropLine wrote
    "Bobby Portis Jr." and "Moussa Diabaté" while Bluff's rosters say "Bobby Portis" and "Moussa Diabate".
    Nobody approved them before tip-off, so they went stale. Same people, same names: they verify now."""
    rosters = {"MIA": {"players": [{"id": str(i), "name": n} for i, n in enumerate(
        ["Davion Mitchell", "Bam Adebayo", "Pelle Larsson", "Klay Thompson", "Bobby Portis", "Tim Hardaway Jr."])]},
               "CHA": {"players": [{"id": str(i + 20), "name": n} for i, n in enumerate(
        ["Naz Reid", "Brandon Miller", "Moussa Diabate", "Grayson Allen", "Coby White"])]}}
    feed = [{"teams": [
        {"team_abbr": "MIA", "status": "confirmed", "players": [{"name": n, "role": "starter"} for n in
                                                              ("Bam Adebayo", "Bobby Portis Jr.", "Davion Mitchell", "Klay Thompson", "Pelle Larsson")]}]},
            {"teams": [
        {"team_abbr": "CHA", "status": "confirmed", "players": [{"name": n, "role": "starter"} for n in
                                                              ("Brandon Miller", "Coby White", "Grayson Allen", "Moussa Diabaté", "Naz Reid")]}]}]
    games = [game(away="IND", home="MIA", gid="401937103"), game(away="CHA", home="TOR", gid="401937104")]
    for lg, abbr in zip(feed, ("MIA", "CHA")):
        lg["teams"].append({"team_abbr": "IND" if abbr == "MIA" else "TOR", "status": "expected", "players": []})
    out = detect_live.lineup_alerts(games, {"lineups": feed}, rosters, ctx(), CFG, TIP - timedelta(minutes=20))
    got = {e["team_abbr"]: (e["facts"]["verified"], e["facts"]["verify_notes"]) for e in out}
    assert got == {"MIA": (True, []), "CHA": (True, [])}


def test_lineup_names_match_across_accents_and_punctuation():
    rosters = {"MIA": {"players": [{"id": str(i), "name": n} for i, n in enumerate(
        ["Tyler Herro", "Bam Adebayo", "Nikola Jović", "Kel'el Ware", "Andrew Wiggins", "Davion Mitchell"])]},
               "CHA": {"players": [{"id": str(i + 20), "name": n} for i, n in enumerate(
        ["LaMelo Ball", "Brandon Miller", "Miles Bridges", "Moussa Diabaté", "Kon Knueppel", "Tidjane Salaün"])]}}
    lg = {"teams": [
        {"team_abbr": "MIA", "status": "confirmed", "players": [{"name": n, "role": "starter"} for n in
                                                              ("Davion Mitchell", "Tyler Herro", "Andrew Wiggins", "Nikola Jovic", "Bam Adebayo")]},
        {"team_abbr": "CHA", "status": "confirmed", "players": [{"name": n, "role": "starter"} for n in
                                                              ("LaMelo Ball", "Kon Knueppel", "Brandon Miller", "Miles Bridges", "Moussa Diabate")]}]}
    now = TIP - timedelta(minutes=30)
    out = detect_live.lineup_alerts([game(away="CHA", home="MIA")], {"lineups": [lg]}, rosters, ctx(), CFG, now)
    assert {e["team_abbr"]: e["facts"]["verified"] for e in out} == {"MIA": True, "CHA": True}
    # A name that really isn't on the roster still fails.
    lg["teams"][1]["players"][4]["name"] = "Someone Else"
    out = detect_live.lineup_alerts([game(away="CHA", home="MIA")], {"lineups": [lg]}, rosters, ctx(), CFG, now)
    bad = next(e for e in out if e["team_abbr"] == "CHA")["facts"]
    assert bad["verified"] is False and bad["verify_notes"] == ["Someone Else isn't on the CHA roster in Bluff's data"]
    # The lineup post's wording is unchanged (informational, no reaction or emoji).
    good = next(e for e in out if e["team_abbr"] == "MIA")
    assert writer.template_write(good["facts"], "k")["caption"] == "Heat will start Mitchell, Herro, Wiggins, Jovic, Adebayo on Tuesday."


# ---------------------------------------------------------
# Voice: reactions earned by the numbers, never a new fact
# ---------------------------------------------------------

def perf_facts(pts, reb=5, ast=5, fgm=10, fga=20, rating=None, **extra):
    ln = {"pts": pts, "reb": reb, "ast": ast, "stl": 1, "blk": 0, "to": 2, "fgm": fgm, "fga": fga, "fg3m": 2, "fg3a": 6, "ftm": 4, "fta": 5}
    f = {"kind": "statline", "player": {"id": "1", "name": "Tyrese Haliburton", "team": "IND"}, "line": ln,
         "highlights": performance.highlights(ln), "opponent": TEAMS.get("MIA") or {"short": "Heat"},
         "rating": rating if rating is not None else performance.rating(ln)[0], "game_id": "g1", "verified": True}
    f.update(extra)
    return f


def test_reactions_follow_the_numbers_and_never_add_numbers():
    seen = {}
    for pts, reb, ast in ((52, 6, 6), (41, 4, 3), (31, 11, 12), (24, 5, 4)):
        for k in range(30):
            f = perf_facts(pts, reb, ast)
            line = voice.performance_closer(f, f"story{k}")
            seen.setdefault(pts, set()).add(line)
            assert not any(ch.isdigit() for ch in line) and len(writer.EMOJI.findall(line)) <= 1
            assert not any(w in line.lower() for w in ("back", "never left", "injur", "return"))   # no comeback unverified
    assert seen[52] <= {"Absolutely ridiculous 🤯", "Unreal.", "Wow."} and len(seen[52]) > 1       # varied
    assert "" in seen[24]                                                                          # ordinary nights: often none


def test_every_editorial_reaction_passes_the_fact_check():
    for k in range(20):
        f = perf_facts(44, 9, 8)
        d = writer.template_write(f, f"k{k}")
        assert writer.check(d, f, (["Tyrese Haliburton"], list(TEAMS.values()))) == [], d["caption"]


def test_informational_posts_still_reject_emoji():
    f = {"kind": "player_status", "player": {"id": "1", "name": "Ja Morant", "team": "MEM"}, "status": "out", "change": "listed",
         "status_label": "Out", "day": "Tuesday", "team": TEAMS.get("MEM") or {"abbr": "MEM"}}
    d = writer.template_write(f, "k")
    bad = dict(d, caption=d["caption"] + " 👀")
    assert "contains emoji (informational posts stay plain)" in writer.check(bad, f, ([], []))


def test_multi_game_post_has_averages_and_a_reaction():
    games = [{"pts": p, "reb": r, "ast": a, "opponent": o, "date_short": "12/1"} for p, r, a, o in
             ((37, 16, 4, "NYK"), (19, 14, 4, "MIA"), (20, 10, 7, "CHA"), (33, 13, 1, "BOS"), (22, 7, 1, "ORL"), (36, 11, 3, "CHI"))]
    f = {"kind": "stretch", "player": {"id": "6583", "name": "Anthony Davis", "team": "DAL"}, "n": 6, "games": games,
         "averages": {"pts": 27.8, "reb": 11.8, "ast": 3.3, "fg_pct": 56}, "reasons": ["avg"], "verified": True}
    d = writer.template_write(f, "k")
    lines = d["caption"].split("\n\n")
    assert lines[0] == "Anthony Davis over his last 6 games:" and "37 PTS, 16 REB, 4 AST @ NYK" in lines[1]
    assert lines[2] == "Averaging 27.8 PTS, 11.8 REB, 3.3 AST on 56% FG in that span."
    assert lines[3] in ("Wow.", "What a run 🔥", "The numbers speak for themselves.", "He's been on another level.")
    assert writer.check(d, f, (["Anthony Davis"], list(TEAMS.values()))) == [] and " vs" not in d["caption"]


def test_team_trend_keeps_its_facts_and_adds_a_reaction():
    f = {"kind": "records", "sub": "hot", "team": TEAMS["MIA"], "last_n": 15, "wins": 12, "losses": 3,
         "season": {"wins": 14, "losses": 8}, "verified": True}
    d = writer.template_write(f, "k")
    assert without_closer(d["caption"]) == "The Miami Heat have won 12 of their last 15 games.\n\n14-8 on the season."
    assert d["caption"] != without_closer(d["caption"]) and writer.check(d, f, ([], list(TEAMS.values()))) == []


def test_live_posts_say_when():
    for phase, words in (("q1", "first quarter"), ("half", "half")):
        f = {**perf_facts(41), "kind": "live_statline", "phase": phase, "tier": "40pt"}
        d = writer.template_write(f, "k")
        assert d["caption"].startswith("Live: Tyrese Haliburton vs. the Heat:\n\n") and words in d["caption"].split("\n\n")[-1].lower()
        assert "so far" not in d["caption"] and words in d["headline"].lower()


# ---------------------------------------------------------
# "Back like he never left": only for a verified return
# ---------------------------------------------------------

def return_setup(db, missed_games=8, listed_out=2, back=1, log_complete=True):
    """A team with 20 games; the player missed `missed_games` right before tonight (game t20)."""
    ids = [f"t{i}" for i in range(1, 21)]
    sched = [{"id": i, "result": "W"} for i in ids]
    first_missed = 20 - (back - 1) - missed_games
    played = [i for n, i in enumerate(ids, 1) if not (first_missed <= n < first_missed + missed_games)]
    games = [{"event_id": i, "stats": {"pts": 20}} for i in reversed(played)]
    gp = len(games) if log_complete else len(games) + 3
    c = ctx(logs={"1": (games, gp)}, sched={"IND": sched})
    for gid in ids[first_missed - 1: first_missed - 1 + listed_out]:
        report = {"away": {"players": [{"id": "1", "status": "out"}]}, "home": {"players": []}}
        db.add(StoryEvent(dedupe_key=f"matchup_injuries:{gid}", kind="matchup_injury_report", score=95, game_id=gid,
                          facts_json=json.dumps(report), status="drafted"))
    db.commit()
    return c


def test_comeback_line_only_after_a_verified_injury_absence(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        c = return_setup(db)
        f = perf_facts(33, 3, 4, fgm=11, fga=15, game_id="t20")
        back = voice.verify_return(db, c, f, CFG)
        assert back and back["verified"] and back["games_missed"] == 8 and back["game_back"] == 1
        f["return_from_absence"] = back
        line = voice.performance_closer(f, "k")
        assert line in ("Back like he never left 👀", "Welcome back 👀", "Picked up right where he left off 🔥")
        d = writer.template_write(f, "k")
        assert writer.check(d, f, (["Tyrese Haliburton"], list(TEAMS.values()))) == []


def test_no_comeback_line_without_proof(db_url):
    cases = [dict(missed_games=3),                 # a short absence isn't a comeback
             dict(listed_out=0),                   # missed games, but Bluff never saw him on an injury report
             dict(listed_out=1),                   # one report isn't enough
             dict(back=4),                         # he's been back for a while
             dict(log_complete=False)]             # the game log can't be trusted
    for kw in cases:
        db_module.init_db(db_url)
        with db_module.SessionLocal() as db:
            db.query(StoryEvent).delete()
            db.commit()
            c = return_setup(db, **kw)
            f = perf_facts(33, 3, 4, game_id="t20")
            assert voice.verify_return(db, c, f, CFG) is None, kw
            line = voice.performance_closer(f, "k")
            assert "back" not in line.lower() and "never left" not in line.lower()
