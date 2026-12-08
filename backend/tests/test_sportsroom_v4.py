"""Sportsroom: injury designations, status-update team prefix, graphics backfill, performance rating and the
review pipeline (the Dec 6 Rockets vs. Suns regression), live + final detection, no daily caps, X retries.
"""

from tests.conftest import without_closer
import json
import secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
from models import Story, StoryEvent, StoryPublish, utcnow
from sportsroom import art, config, detect, detect_live, performance, service, writer, xclient
from tests.test_groups import user
from tests.test_sportsroom import TEAMS, app, box, client, ctx  # noqa: F401  (fixtures)
from tests.test_sportsroom_live import BASE, FakeX, ROSTERS, espn_row, games as slate_games, run_scan

TEAMS.update({
    "HOU": {"abbr": "HOU", "name": "Houston Rockets", "short": "Rockets", "color": "ce1141", "alt_color": "000000"},
    "PHX": {"abbr": "PHX", "name": "Phoenix Suns", "short": "Suns", "color": "1d1160", "alt_color": "e56020"},
    "MIN": {"abbr": "MIN", "name": "Minnesota Timberwolves", "short": "Timberwolves", "color": "0c2340", "alt_color": "236192"},
    "BOS": {"abbr": "BOS", "name": "Boston Celtics", "short": "Celtics", "color": "007a33", "alt_color": "ba9653"},
    "ATL": {"abbr": "ATL", "name": "Atlanta Hawks", "short": "Hawks", "color": "c8102e", "alt_color": "fdb927"},
    "DET": {"abbr": "DET", "name": "Detroit Pistons", "short": "Pistons", "color": "c8102e", "alt_color": "1d42ba"},
    "SAS": {"abbr": "SAS", "name": "San Antonio Spurs", "short": "Spurs", "color": "000000", "alt_color": "c4ced4"},
    "MEM": {"abbr": "MEM", "name": "Memphis Grizzlies", "short": "Grizzlies", "color": "5d76a9", "alt_color": "12173f"},
})
ALL = list(TEAMS.values())
CFG = config.DEFAULTS
ET = ZoneInfo("America/New_York")


def iso(d):
    return d.isoformat() + "Z"


def et_day(days, hour, minute=0):
    d = datetime.now(ET).replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=days)
    return d.astimezone(timezone.utc).replace(tzinfo=None)


def item(pid, name, status, note=None, fantasy=None, when=None):
    out = {"athlete": {"id": pid, "displayName": name}, "status": status, "details": {"type": "Knee"}}
    if fantasy:
        out["details"]["fantasyStatus"] = {"description": fantasy}
    if note:
        out["shortComment"] = note
    if when:
        out["date"] = iso(when)
    return out


# ---------------------------------------------------------
# 1. Injury designations
# ---------------------------------------------------------

def test_every_designation_is_read_and_kept():
    for raw, key in (("Out", "out"), ("Doubtful", "doubtful"), ("Questionable", "questionable"), ("Probable", "probable"),
                     ("Available", "available"), ("Day-To-Day", "day-to-day"), ("Suspension", "suspended"), ("OUT", "out"),
                     ("GTD", "day-to-day"), ("O", "out"), ("Q", "questionable"), ("D", "doubtful"), ("P", "probable")):
        assert detect_live.norm_status(raw) == key, raw
    for raw in ("", None, "Unclear", "TBD"):
        assert detect_live.norm_status(raw) is None              # unknown is unknown, never "Out"
    cases = {
        "Eason (illness) is questionable for Sunday's game against the Suns.": ("questionable", "sunday"),
        "Crawford (knee) is listed as questionable Sunday's game against Phoenix.": ("questionable", "sunday"),
        "Ball (ankle) is out for Sunday's game against the Clippers.": ("out", "sunday"),
        "Williams (ankle) has been ruled out for Monday's game against the Pacers.": ("out", "monday"),
        "Smith (back) is doubtful for Tuesday's game.": ("doubtful", "tuesday"),
        "Jones (wrist) was upgraded from questionable to probable for Wednesday's game.": ("probable", "wednesday"),
        "Green (knee) will play Thursday against Utah.": ("available", "thursday"),
        "Brown (illness) is available for Friday's matchup.": ("available", "friday"),
        "Dort (shoulder) won't return to Friday's game against the 76ers.": (None, None),          # an in-game exit
        "Edwards (knee) had a successful arthroscopic procedure on his right knee.": (None, None),  # no designation
    }
    for note, want in cases.items():
        assert detect_live.note_designation(note) == want, note


def test_reports_use_the_game_day_designation_and_never_default_to_out():
    sunday = et_day(1, 19)
    day = sunday.replace(tzinfo=timezone.utc).astimezone(ET).strftime("%A")
    feed = {"injuries": [
        {"displayName": "Houston Rockets", "injuries": [
            item("31", "Tari Eason", "Day-To-Day", f"Eason (illness) is questionable for {day}'s game against the Suns.", "GTD", sunday - timedelta(hours=20)),
            item("32", "Old Note", "Day-To-Day", "Note (hamstring) is out for a game nine days ago against Atlanta.", "GTD", sunday - timedelta(days=9)),
            item("33", "Long Term", "Out", "Term (knee) had surgery and will be re-evaluated in two weeks.", "OUT", sunday - timedelta(days=12)),
            item("34", "Blank Status", "", None, None)]},
        {"displayName": "Phoenix Suns", "injuries": [
            item("41", "Gets Out", "Day-To-Day", f"Out (ankle) is out for {day}'s game against Houston.", "GTD", sunday - timedelta(hours=6)),
            item("42", "Will Play", "Day-To-Day", f"Play (back) will play {day} against Houston.", "GTD", sunday - timedelta(hours=3))]}]}
    rows = detect_live.parse_injury_feed(feed, ALL)
    known, unclear = detect_live.for_game(rows["HOU"], sunday)
    got = {x["name"]: x["status"] for x in known}
    assert got == {"Tari Eason": "questionable", "Old Note": "day-to-day", "Long Term": "out"}      # ESPN's own status kept as given
    assert [x["name"] for x in unclear] == ["Blank Status"]
    known, _ = detect_live.for_game(rows["PHX"], sunday)
    assert {x["name"]: x["status"] for x in known} == {"Gets Out": "out", "Will Play": "available"}
    # A matchup report built from it: real designations, the unreadable one flags the report for review.
    rosters = {"HOU": {"players": [{"id": i, "name": n} for i, n in (("31", "Tari Eason"), ("32", "Old Note"), ("33", "Long Term"), ("34", "Blank Status"))]},
               "PHX": {"players": [{"id": "41", "name": "Gets Out"}, {"id": "42", "name": "Will Play"}]}}
    g = [{"id": "g9", "scheduled_start": iso(sunday), "status_state": "scheduled", "visitor_abbreviation": "PHX", "home_abbreviation": "HOU"}]
    now = sunday - timedelta(hours=1)
    rep = detect_live.matchup_reports(g, {"injuries": rows, "injuries_at": now - timedelta(minutes=2)}, rosters, ctx(), CFG, now)[0]["facts"]
    labels = {p["name"]: p["status_label"] for side in (rep["away"], rep["home"]) for p in side["players"]}
    assert labels == {"Gets Out": "Out", "Will Play": "Available", "Tari Eason": "Questionable", "Old Note": "Day-To-Day", "Long Term": "Out"}
    assert rep["verified"] is False and "Blank Status's designation couldn't be read" in " ".join(rep["verify_notes"])
    cap = writer.template_write(rep, "k")["caption"]
    assert "Tari Eason - Questionable" in cap and "Will Play - Available" in cap and "Blank Status" not in cap


def test_a_changed_designation_becomes_a_status_update_with_the_team_first():
    now = utcnow().replace(microsecond=0)
    g = slate_games()                                   # HOU @ PHX and MEM @ SAS later today
    day = g[0]["scheduled_start"]
    local = datetime.fromisoformat(day.replace("Z", "+00:00")).astimezone(ET).strftime("%A")
    def feed(note, at):
        return {"injuries": detect_live.parse_injury_feed({"injuries": [{"displayName": "Houston Rockets", "injuries": [
            item("16", "Steven Adams", "Day-To-Day", note, "GTD", at)]}]}, ALL), "injuries_at": at}
    c = ctx()
    _, snap = detect_live.status_updates(g, feed(f"Adams (ankle) is questionable for {local}'s game.", now), {}, ROSTERS, c, CFG, now)
    assert snap["players"]["16"]["status"] == "questionable"
    later = now + timedelta(minutes=10)
    ev, snap = detect_live.status_updates(g, feed(f"Adams (ankle) has been ruled out for {local}'s game.", later), snap, ROSTERS, c, CFG, later)
    f = ev[0]["facts"]
    assert (f["previous"], f["status"], f["change"]) == ("questionable", "out", "downgraded")
    d = writer.template_write(f, "k")
    assert d["caption"] == f"HOU: Steven Adams (knee) downgraded to out {f['day']}." and d["caption"].count("HOU") == 1
    assert writer.check(d, f, (["Steven Adams"], ALL)) == []
    # An unreadable row is neither a change nor a removal.
    blank = {"injuries": detect_live.parse_injury_feed({"injuries": [{"displayName": "Houston Rockets", "injuries": [
        item("16", "Steven Adams", "")]}]}, ALL), "injuries_at": later + timedelta(minutes=10)}
    for k in (1, 2, 3):
        blank["injuries_at"] = later + timedelta(minutes=10 * k)
        ev, snap = detect_live.status_updates(g, blank, snap, ROSTERS, c, CFG, later + timedelta(minutes=10 * k))
        assert ev == [] and snap["players"]["16"]["status"] == "out"
    # The team vs. team report is already labeled by team: no prefix there.
    rep = detect_live.matchup_reports(slate_games(), {"injuries": detect_live.parse_injury_feed(
        {"injuries": [{"displayName": "Houston Rockets", "injuries": [item("16", "Steven Adams", "Out")]}]}, ALL),
        "injuries_at": now}, ROSTERS, c, CFG, now)[0]["facts"]
    assert writer.template_write(rep, "k")["caption"].startswith("Injury report: Rockets @ Suns")


# ---------------------------------------------------------
# 3. Graphics backfill for earlier stories
# ---------------------------------------------------------

def team_info(a):
    return dict(TEAMS[a])


def old_story(db, kind, facts, **kw):
    when = utcnow() - timedelta(hours=5)
    s = Story(slug=f"o-{secrets.token_hex(3)}", kind=kind, status="published", headline=kw.get("headline", "Old story"),
              description="Kept as written.", caption=kw.get("caption", "Kept as written."), facts_json=json.dumps(facts),
              refs_json="{}", published_at=when, created_at=when, updated_at=when, x_post_id="111", featured_at=kw.get("featured"))
    s.expires_at = when + timedelta(hours=72)
    db.add(s)
    db.commit()
    return s.id


OLD_RESULT = {"kind": "tournament", "final": True, "date": "2026-12-05T00:00:00Z", "game_id": "401", "event": "nba_cup",
              "label": "NBA Cup · Quarterfinal", "year": 2026, "winner": {"abbr": "BOS", "name": "Boston Celtics", "short": "Celtics"},
              "loser": {"abbr": "DET", "name": "Detroit Pistons", "short": "Pistons"}, "score": {"winner": 117, "loser": 103},
              "verified": True, "sub": "cup_result", "stage": "quarterfinal", "next_round": "Semifinals"}


def test_backfill_gives_earlier_stories_their_graphic_once_and_changes_nothing_else(db_url):
    db_module.init_db(db_url)
    lookup = lambda gid: {"home": {"abbr": "BOS", "score": 117}, "away": {"abbr": "DET", "score": 103}, "start": "2026-12-05T00:00:00Z"}  # noqa: E731
    pinned_at = utcnow() - timedelta(hours=1)
    with db_module.SessionLocal() as db:
        sid = old_story(db, "tournament", OLD_RESULT, featured=pinned_at, headline="Celtics advance to the NBA Cup Semifinals")
        before = {k: getattr(db.get(Story, sid), k) for k in ("headline", "caption", "description", "published_at", "updated_at",
                                                                "featured_at", "x_post_id", "slug", "status")}
        assert art.for_story("tournament", OLD_RESULT) is None
        assert service.backfill_art(db, lookup=lookup, games=[], team_info=team_info) == [sid]
        db.commit()
        s = db.get(Story, sid)
        a = art.for_story("tournament", json.loads(s.facts_json))
        assert a["trophy"] == "nba-cup" and a["stage"] == "QUARTERFINALS"
        assert (a["games"][0]["away"]["abbr"], a["games"][0]["home"]["abbr"], a["games"][0]["away"]["score"], a["games"][0]["home"]["score"]) == ("DET", "BOS", 103, 117)
        assert {k: getattr(s, k) for k in before} == before                                   # text, dates, pin, X post untouched
        assert db.scalar(select(StoryPublish).where(StoryPublish.story_id == sid)) is None    # never republished
        facts_once = s.facts_json
        assert service.backfill_art(db, lookup=lookup, games=[], team_info=team_info) == []   # idempotent
        assert db.get(Story, sid).facts_json == facts_once and db.scalar(select(Story.id).where(Story.id != sid)) is None


def test_backfill_leaves_stories_it_cannot_confirm(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        mismatch = old_story(db, "tournament", OLD_RESULT)
        tbd = old_story(db, "tournament", {"kind": "tournament", "sub": "cup_set", "event": "nba_cup", "year": 2026, "stage": "championship",
                                           "matchups": [{"away": {"abbr": "TBD", "name": "TBD"}, "home": {"abbr": "TBD", "name": "TBD"}}]})
        league = old_story(db, "injury_report", {"kind": "injury_report", "teams": []})
        wrong = lambda gid: {"home": {"abbr": "BOS", "score": 120}, "away": {"abbr": "DET", "score": 103}, "start": "2026-12-05T00:00:00Z"}  # noqa: E731
        before = {i: db.get(Story, i).facts_json for i in (mismatch, tbd, league)}
        assert service.backfill_art(db, lookup=wrong, games=[], team_info=team_info) == []
        assert service.backfill_art(db, lookup=lambda gid: None, games=[], team_info=team_info) == []
        assert {i: db.get(Story, i).facts_json for i in before} == before


def test_backfill_fills_a_set_announcement_from_the_schedule(db_url):
    db_module.init_db(db_url)
    start1, start2 = et_day(3, 17, 30), et_day(3, 21)
    games = [{"id": "s1", "scheduled_start": iso(start1), "visitor_abbreviation": "BOS", "home_abbreviation": "ATL", "special": {"kind": "nba_cup"}},
             {"id": "s2", "scheduled_start": iso(start2), "visitor_abbreviation": "SAS", "home_abbreviation": "MEM", "special": {"kind": "nba_cup"}}]
    facts = {"kind": "tournament", "sub": "cup_set", "event": "nba_cup", "year": 2026, "stage": "semifinal",
             "matchups": [{"away": TEAMS["BOS"], "home": TEAMS["ATL"]}, {"away": TEAMS["SAS"], "home": TEAMS["MEM"]}]}
    with db_module.SessionLocal() as db:
        sid = old_story(db, "tournament", facts)
        assert service.backfill_art(db, lookup=lambda g: None, games=games, team_info=team_info) == [sid]
        a = art.for_story("tournament", json.loads(db.get(Story, sid).facts_json))
        assert [x["time"] for x in a["games"]] == ["5:30 PM ET", "9:00 PM ET"] and a["stage"] == "SEMIFINALS"


# ---------------------------------------------------------
# 4. Performance rating and posts
# ---------------------------------------------------------

SENGUN = {"ast": 8, "blk": 0, "fg3a": 5, "fg3m": 1, "fga": 25, "fgm": 15, "fta": 4, "ftm": 4, "min": 37, "pts": 35, "reb": 13, "stl": 1, "to": 3}
BROOKS = {"ast": 0, "blk": 0, "fg3a": 6, "fg3m": 3, "fga": 24, "fgm": 14, "fta": 1, "ftm": 1, "min": 36, "pts": 32, "reb": 2, "stl": 0, "to": 3}
BOOKER = {"ast": 5, "blk": 0, "fg3a": 6, "fg3m": 1, "fga": 17, "fgm": 8, "fta": 15, "ftm": 14, "min": 35, "pts": 31, "reb": 0, "stl": 0, "to": 4}


def test_rating_weights_every_category_and_rewards_efficiency():
    plain = {"pts": 20, "reb": 5, "ast": 5}
    base, _ = performance.rating(plain)
    assert base == 20 + 1.2 * 5 + 1.5 * 5
    assert performance.rating({**plain, "stl": 3})[0] - base == 9 and performance.rating({**plain, "blk": 3})[0] - base == 9
    assert performance.rating({**plain, "reb": 8})[0] - base < 9 and performance.rating({**plain, "ast": 8})[0] - base < 9   # steals/blocks count more
    eff = {"pts": 30, "fgm": 12, "fga": 18, "ftm": 6, "fta": 6}
    vol = {"pts": 30, "fgm": 10, "fga": 30, "ftm": 8, "fta": 10}
    assert performance.rating(eff)[0] > performance.rating(vol)[0]                         # efficient beats volume
    assert performance.rating(vol)[1]["shooting"] < 0
    hot = {"pts": 24, "fgm": 8, "fga": 16, "fg3m": 5, "fg3a": 10}                             # 50% from three
    cold = {**hot, "fg3m": 3, "fg3a": 10}                                                    # 30%
    assert performance.rating(hot)[1]["threes"] == 7 and "threes" not in performance.rating(cold)[1]
    assert performance.rating({"pts": 20, "ftm": 9, "fta": 10, "fga": 12, "fgm": 5})[1]["free_throws"] == 2
    ok, r, _, flags = performance.notable({"pts": 30, "fgm": 10, "fga": 28, "fta": 2, "ftm": 1}, CFG)
    assert ok and r < CFG["performance"]["min_rating"] and flags == ["30+ points"]              # 30+ always reviewed
    assert performance.notable({"pts": 18, "reb": 6, "ast": 4}, CFG)[0] is False


def test_the_stats_that_stand_out_and_the_post_format():
    assert performance.highlights(SENGUN) == ["35 PTS", "13 REB", "8 AST"]
    assert performance.highlights(BROOKS) == ["32 PTS", "14/24 FG", "3/6 3P"]
    assert performance.highlights(BOOKER) == ["31 PTS", "5 AST", "14/15 FT"]          # a thin line gets its support
    for line in (SENGUN, BROOKS, BOOKER):
        assert performance.notable(line, CFG, won=True)[0]


def dec6(game_id="401937096"):
    """The Dec 6 game: Suns at Rockets (121-110), tip 20:30 UTC (2:30 PM CT). Lines from Bluff's own box score."""
    p = lambda pid, name, ln: {"id": pid, "name": name, "line": ln}  # noqa: E731
    b = box(game_id=game_id, home=("HOU", 121), away=("PHX", 110),
            players={"HOU": [p("4871144", "Alperen Sengun", SENGUN), p("3155526", "Dillon Brooks", BROOKS)],
                     "PHX": [p("3136193", "Devin Booker", BOOKER)]})
    b["date"] = "2026-12-06T20:30:00Z"
    return b


def test_dec6_performances_are_detected_and_written():
    evs = detect.detect([dec6()], ctx(avg={}), CFG, {})
    by = {e["dedupe_key"]: e for e in evs}
    duo = by["perf_duo:401937096:3155526:4871144"]["facts"]
    d = writer.template_write(duo, "k")
    assert without_closer(d["caption"]) == ("Alperen Sengun and Dillon Brooks tonight against the Suns:\n\n"
                            "Alperen Sengun: 35 PTS | 13 REB | 8 AST\n\nDillon Brooks: 32 PTS | 14/24 FG | 3/6 3P")
    assert writer.check(d, duo, (["Alperen Sengun", "Dillon Brooks"], ALL)) == []
    assert by["perf:401937096:4871144"]["covered_by"] and by["perf:401937096:3155526"]["covered_by"]
    booker = by["perf:401937096:3136193"]
    bd = writer.template_write(booker["facts"], "k")
    assert without_closer(bd["caption"]) == "Devin Booker tonight vs. the Rockets:\n\n31 PTS | 5 AST | 14/15 FT" and "covered_by" not in booker
    assert booker["facts"]["review_flags"] == ["30+ points"] and booker["score"] >= CFG["min_score"]
    assert bd["headline"] == "Devin Booker scores 31, goes 14-for-15 at the line"
    one = writer.template_write({**by["perf:401937096:4871144"]["facts"]}, "k")
    assert without_closer(one["caption"]) == "Alperen Sengun tonight vs. the Suns:\n\n35 PTS | 13 REB | 8 AST"    # individual form still exists
    assert one["headline"] == "Sengun's 35-13-8 night vs. the Suns"


def test_one_qualifying_teammate_is_not_a_two_player_story():
    b = dec6()
    b["teams"]["HOU"][1]["line"] = {"pts": 14, "reb": 3, "ast": 2, "fgm": 5, "fga": 12}
    keys = [e["dedupe_key"] for e in detect.detect([b], ctx(avg={}), CFG, {})]
    assert not any(k.startswith("perf_duo") for k in keys) and "perf:401937096:4871144" in keys


def test_dec6_regression_reaches_review_after_the_fresh_start(db_url, monkeypatch):
    """What happened: the game tipped at 20:30 UTC, the fresh start was set at 22:57, the final was detected
    at 23:02 and the old check (tip-off < fresh start) set Sengun and Brooks aside as "before the fresh start".
    Now the game's end time is used, the wrongly skipped events come back, and the stories reach Pending."""
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    base = datetime(2026, 12, 6, 22, 57, 43)
    seen = datetime(2026, 12, 6, 23, 2, 23)
    with db_module.SessionLocal() as db:
        detect.fresh_start(db, now=base)
        # The rows the old code wrote at 23:02.
        for pid, score in (("4871144", 75), ("3155526", 98)):
            db.add(StoryEvent(dedupe_key=f"perf:401937096:{pid}", kind="breakout", score=score, facts_json="{}",
                              status="skipped", reason="Before the fresh start: not new", detected_at=seen))
        db.commit()
        evs = detect.detect([dec6()], ctx(avg={}), CFG, {})
        assert all(detect.too_old(e, CFG, base, seen) is None for e in evs)                   # end time is after the fresh start
        detect.record(db, evs, CFG, now=seen + timedelta(minutes=10))
        db.commit()
        rows = {r.dedupe_key: (r.status, r.reason) for r in db.scalars(select(StoryEvent))}
        assert rows["perf_duo:401937096:3155526:4871144"] == ("new", None)
        assert rows["perf:401937096:3136193"] == ("new", None)
        assert rows["perf:401937096:4871144"][1] == "Before the fresh start: not new"         # covered by the duo: not revived
        monkeypatch.setattr(service, "utcnow", lambda: seen + timedelta(minutes=10))         # replay that night's clock
        assert service.draft_pending(db) == 2
        db.commit()
        stories = {s.kind: s for s in db.scalars(select(Story))}
        assert set(stories) == {"duo", "statline"} and all(s.status == "draft" for s in stories.values())
        assert x.posts == []                                  # performances wait for approval; nothing went to X
        # Scanning again: nothing new.
        detect.record(db, detect.detect([dec6()], ctx(avg={}), CFG, {}), CFG, now=seen + timedelta(minutes=20))
        assert service.draft_pending(db) == 0


def test_skips_that_said_nothing_about_the_performance_get_a_second_look(db_url):
    db_module.init_db(db_url)
    now = utcnow()
    with db_module.SessionLocal() as db:
        b = dec6("777")
        b["date"] = iso(now - timedelta(hours=3))
        evs = [e for e in detect.detect([b], ctx(avg={}), CFG, {}) if e["dedupe_key"] == "perf:777:3136193"]
        db.add(StoryEvent(dedupe_key="perf:777:3136193", kind="statline", score=40, facts_json="{}", status="skipped",
                          reason="Below the priority bar (40 < 55)"))
        db.add(StoryEvent(dedupe_key="perf:888:3136193", kind="statline", score=60, facts_json="{}", status="skipped",
                          reason="Draft failed: timeout"))
        db.add(StoryEvent(dedupe_key="perf:999:3136193", kind="statline", score=60, facts_json="{}", status="skipped",
                          reason="Old news: it happened 20h ago"))
        db.commit()
        detect.record(db, evs, CFG, now=now)
        b2 = dec6("888"); b2["date"] = iso(now - timedelta(hours=3))
        b3 = dec6("999"); b3["date"] = iso(now - timedelta(hours=30))
        detect.record(db, detect.detect([b2, b3], ctx(avg={}), CFG, {}), CFG, now=now)
        db.commit()
        st = {r.dedupe_key: r.status for r in db.scalars(select(StoryEvent)) if r.dedupe_key.endswith(":3136193")}
        assert st == {"perf:777:3136193": "new", "perf:888:3136193": "new", "perf:999:3136193": "skipped"}


def live_box(pts, period, detail="", reb=5, ast=4, game="555"):
    b = dec6(game)
    b["final"] = False
    b["period"], b["detail"] = period, detail
    b["teams"] = {"PHX": [{"id": "3136193", "name": "Devin Booker", "line": {**BOOKER, "pts": pts, "reb": reb, "ast": ast}}]}
    return b


def test_live_posts_only_in_the_first_quarter_or_at_halftime_then_the_final(db_url):
    db_module.init_db(db_url)
    now = utcnow()
    with db_module.SessionLocal() as db:
        def scan(b):
            return [r.dedupe_key for r in detect.record(db, performance.live_events(b, ctx(), CFG, detect._base_facts, now=now), CFG, now=now)]
        assert scan(live_box(42, 2, "5:12 - 2nd")) == []                       # second quarter: wait for the half
        assert scan(live_box(44, 2, "Halftime")) == ["perf_live:555:3136193:half"]
        assert scan(live_box(45, 2, "Halftime")) == []                          # the next refresh at the half
        for detail in ("8:01 - 3rd", "End of 3rd", "2:10 - 4th"):
            assert scan(live_box(55, 3 if "3rd" in detail else 4, detail)) == []   # never from the 3rd quarter on
        db.commit()
        f = json.loads(db.scalar(select(StoryEvent.facts_json).where(StoryEvent.dedupe_key == "perf_live:555:3136193:half")))
        d = writer.template_write(f, "k")
        assert d["caption"].startswith("Live: Devin Booker vs. the Rockets:\n\n44 PTS | 5 REB | 4 AST | 14/15 FT\n\nAt ")
        assert "so far" not in d["caption"] and "at the half" in d["headline"].lower()
        assert writer.check(d, f, (["Devin Booker"], ALL)) == []
        # After the game: the normal final post, since it's well beyond the halftime post.
        fin = dec6("555")
        fin["date"] = iso(now - timedelta(hours=3))
        fin["teams"] = {"PHX": [{"id": "3136193", "name": "Devin Booker", "line": {**BOOKER, "pts": 55}}]}
        rows = detect.record(db, detect.detect([fin], ctx(avg={}), CFG, {}), CFG, now=now)
        assert [(r.dedupe_key, r.status) for r in rows] == [("perf:555:3136193", "new")]
        # A final that barely adds to the live post isn't posted again.
        fin2 = dec6("556"); fin2["date"] = iso(now - timedelta(hours=3))
        fin2["teams"] = {"PHX": [{"id": "3136193", "name": "Devin Booker", "line": {**BOOKER, "pts": 47}}]}
        assert scan(live_box(44, 2, "Halftime", game="556")) == ["perf_live:556:3136193:half"]
        rows = detect.record(db, detect.detect([fin2], ctx(avg={}), CFG, {}), CFG, now=now)
        assert rows[0].reason == "Covered by the live post during the game"


def test_first_quarter_post_and_a_second_only_for_a_much_bigger_half(db_url):
    db_module.init_db(db_url)
    now = utcnow()
    with db_module.SessionLocal() as db:
        def scan(b):
            return [r.dedupe_key for r in detect.record(db, performance.live_events(b, ctx(), CFG, detect._base_facts, now=now), CFG, now=now)]
        # Game 1: a triple-double in the first quarter, then 40 by the half: a higher milestone, so a second post.
        assert scan(live_box(12, 1, "1:40 - 1st", reb=10, ast=10, game="601")) == ["perf_live:601:3136193:q1"]
        q1 = json.loads(db.scalar(select(StoryEvent.facts_json).where(StoryEvent.dedupe_key == "perf_live:601:3136193:q1")))
        assert "first quarter" in writer.template_write(q1, "k")["caption"].split("\n\n")[-1].lower()
        assert scan(live_box(41, 2, "Halftime", reb=12, ast=11, game="601")) == ["perf_live:601:3136193:half"]
        assert scan(live_box(41, 2, "Halftime", reb=12, ast=11, game="601")) == []          # never a third
        # Game 2: 40 in the first quarter, 44 at the half: same milestone, not 15 more: one post only.
        assert scan(live_box(40, 1, "End of 1st", game="602")) == ["perf_live:602:3136193:q1"]
        rows = detect.record(db, performance.live_events(live_box(44, 2, "Halftime", game="602"), ctx(), CFG, detect._base_facts, now=now), CFG, now=now)
        assert [(r.status, r.reason) for r in rows] == [("skipped", "Already a live post for him in this game (the half didn't add enough)")]
        # Game 3: 40 in the first quarter, 55 at the half: 15 more points (and 50): a second post.
        assert scan(live_box(40, 1, "0:30 - 1st", game="603")) == ["perf_live:603:3136193:q1"]
        assert scan(live_box(55, 2, "Halftime", game="603")) == ["perf_live:603:3136193:half"]
        # Game 4: a halftime post first: nothing more during the game.
        assert scan(live_box(41, 2, "Halftime", game="604")) == ["perf_live:604:3136193:half"]
        db.commit()
        # A restart: the same scans again add nothing (kept in the database).
        for b in (live_box(41, 2, "Halftime", game="604"), live_box(40, 1, "End of 1st", game="602")):
            assert scan(b) == []


# ---------------------------------------------------------
# X publishing: no daily quota, safeguards intact, retries on X limits
# ---------------------------------------------------------

def test_many_qualifying_posts_in_one_day_all_publish(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    with db_module.SessionLocal() as db:
        # 30 auto-publish stories in one day (more than any old cap), across categories.
        events = []
        for i in range(30):
            kind = ("lineup", "tournament", "matchup_injury_report")[i % 3]
            facts = {"kind": "standings", "sub": "top_seed", "final": True, "date": iso(utcnow()), "team": TEAMS["HOU"],
                     "conference": "Western", "seed": 1, "previous_seed": 2, "record": {"wins": 19 + i, "losses": 7}, "verified": True}
            events.append({"dedupe_key": f"standings:{i}", "kind": "standings", "score": 70, "game_id": None, "player_id": None,
                           "team_abbr": "HOU", "facts": facts})
        config.save(db, {"auto_publish": {"standings": True}})
        db.commit()
        detect.record(db, events, config.load(db))
        db.commit()
        assert service.draft_pending(db) == 30
        assert len(x.posts) == 30 and len({p["text"] for p in x.posts}) == 30
        # Safeguards: the same event again posts nothing; the Kill Switch stops everything; manual stays manual.
        detect.record(db, events, config.load(db))
        assert service.draft_pending(db) == 0 and len(x.posts) == 30
        config.save(db, {"auto_publish_paused": True})
        db.commit()
        more = [dict(events[0], dedupe_key="standings:held", facts=dict(events[0]["facts"], record={"wins": 99, "losses": 7}))]
        detect.record(db, more, config.load(db))
        service.draft_pending(db)
        assert len(x.posts) == 30 and db.scalar(select(Story).where(Story.status == "draft")) is not None


def test_x_rate_limits_are_retried_later_and_unknown_outcomes_never_are(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    calls = {"n": 0}
    def limited(db, text, reply_to=None):
        calls["n"] += 1
        raise xclient.XError("X refused the post (429): Too Many Requests", status=429)
    monkeypatch.setattr(xclient, "create_post", limited)
    with db_module.SessionLocal() as db:
        run_scan(db, BASE, utcnow().replace(microsecond=0), gs=[slate_games()[0]])
        s = db.scalars(select(Story).where(Story.kind == "matchup_injury_report")).one()
        assert s.status == "failed" and s.approved_by == "auto"
        assert service.retry_auto_failures(db) == 0                                   # too soon
        monkeypatch.setattr(xclient, "create_post", x.create)
        later = utcnow() + timedelta(minutes=11)
        assert service.retry_auto_failures(db, now=later) == 1
        db.refresh(s)
        assert s.status == "published" and len(x.posts) == 1
        # An unknown outcome (timeout): never retried by itself.
        sid2 = old_story(db, "lineup", {"kind": "lineup"})
        st = db.get(Story, sid2)
        st.status, st.approved_by = "failed", "auto"
        db.add(StoryPublish(story_id=sid2, attempt_key=f"story:{sid2}:1", status="unknown", error="X didn't answer in time.",
                            finished_at=utcnow() - timedelta(hours=1)))
        db.commit()
        assert service.retry_auto_failures(db, now=later) == 0 and len(x.posts) == 1
        # Kill Switch: no retries either.
        config.save(db, {"auto_publish_paused": True})
        db.commit()
        assert service.retry_auto_failures(db, now=later + timedelta(hours=1)) == 0


# ---------------------------------------------------------
# Never a one-stat performance post; posters
# ---------------------------------------------------------

def test_a_performance_post_never_shows_a_single_stat():
    hayes = {"pts": 18, "reb": 9, "ast": 1, "stl": 0, "blk": 2, "fgm": 7, "fga": 9, "fg3m": 0, "fg3a": 1, "ftm": 4, "fta": 6}
    assert performance.highlights(hayes) == ["18 PTS", "9 REB", "2 BLK", "7/9 FG"]       # every relevant stat was considered
    for ln in (SENGUN, BROOKS, BOOKER, hayes):
        assert len(performance.highlights(ln)) >= 2
    assert performance.highlights({"pts": 41, "reb": 2, "ast": 1, "fgm": 15, "fga": 33, "fta": 6, "ftm": 4}) == ["41 PTS"]   # volume only: no post
    # Only points to show: no post, standalone or as part of a two-player story.
    bare = {"pts": 33, "reb": 1, "ast": 1, "stl": 0, "blk": 0, "fgm": 12, "fga": 31, "fg3m": 1, "fg3a": 9, "ftm": 8, "fta": 12}
    assert performance.highlights(bare) == ["33 PTS"] and not performance.complete(performance.highlights(bare))
    b = dec6("321")
    b["teams"]["HOU"][1]["line"] = bare
    evs = detect.detect([b], ctx(avg={}), CFG, {})
    assert not any(e["player_id"] == "3155526" for e in evs) and not any(e["kind"] == "duo" for e in evs)
    # A one-stat line can't get through the checks either (an edit, or an AI draft).
    f = {**[e for e in detect.detect([dec6()], ctx(avg={}), CFG, {}) if e["dedupe_key"] == "perf:401937096:3136193"][0]["facts"]}
    bad = {"headline": "Booker scores 31", "description": "", "caption": "Devin Booker tonight vs. the Rockets:\n\n31 PTS", "hashtags": []}
    assert any("only one stat" in p for p in writer.check(bad, f, (["Devin Booker"], ALL)))
    duo = [e for e in detect.detect([dec6()], ctx(avg={}), CFG, {}) if e["kind"] == "duo"][0]["facts"]
    thin = {"headline": "Sengun and Brooks combine", "description": "", "hashtags": [],
            "caption": "Alperen Sengun and Dillon Brooks tonight against the Suns:\n\nAlperen Sengun: 35 PTS | 13 REB\n\nDillon Brooks: 32 PTS"}
    assert any("only one stat" in p for p in writer.check(thin, duo, (["Alperen Sengun", "Dillon Brooks"], ALL)))


def test_performance_posters_show_the_game_and_lineups_get_a_team_poster():
    evs = {e["dedupe_key"]: e for e in detect.detect([dec6()], ctx(avg={}), CFG, {})}
    a = art.for_story("statline", evs["perf:401937096:3136193"]["facts"])
    assert a["game"] == {"away": {**art.team(TEAMS["PHX"]), "score": 110}, "home": {**art.team(TEAMS["HOU"]), "score": 121}, "state": "FINAL"}
    d = art.for_story("duo", evs["perf_duo:401937096:3155526:4871144"]["facts"])
    assert d["game"]["home"]["score"] == 121 and d["game"]["away"]["abbr"] == "PHX"
    # No confirmed score: no score bar (the poster still works).
    f = dict(evs["perf:401937096:3136193"]["facts"], score={"team": None, "opp": None})
    assert "game" not in art.for_story("statline", f)
    lu = art.for_story("lineup", {"kind": "lineup", "team": TEAMS["MIN"], "valid_until": "2026-12-07T01:00:00Z"})
    assert lu["type"] == "lineup" and lu["team"]["abbr"] == "MIN" and lu["date"] == "SUN, DEC 6"
    assert art.for_story("lineup", {"kind": "lineup", "team": {"abbr": "TBD", "name": "TBD"}}) is None
