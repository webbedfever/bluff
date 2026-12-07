"""Sportsroom round 5: multi-game posts, injury report / status update order, publishing timeliness,
and the Cup poster date. Historical examples are replayed only inside the test database; nothing here
reaches X (FakeX records the posts instead) and no public story is created."""
import json
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
from models import Story, StoryEvent, utcnow
from sportsroom import art, config, detect, detect_live, detect_more, performance, service, writer
from tests.test_groups import user
from tests.test_sportsroom import TEAMS, app, box, client, ctx  # noqa: F401  (fixtures)
from tests.test_sportsroom_live import BASE, FakeX, espn_row, run_scan
from tests.test_sportsroom_v4 import dec6

CFG = config.DEFAULTS
TEAMS.update({
    "CLE": {"abbr": "CLE", "name": "Cleveland Cavaliers", "short": "Cavaliers", "color": "860038", "alt_color": "fdbb30"},
    "ORL": {"abbr": "ORL", "name": "Orlando Magic", "short": "Magic", "color": "0077c0", "alt_color": "c4ced4"},
    "MIN": {"abbr": "MIN", "name": "Minnesota Timberwolves", "short": "Timberwolves", "color": "0c2340", "alt_color": "236192"},
    "MEM": {"abbr": "MEM", "name": "Memphis Grizzlies", "short": "Grizzlies", "color": "5d76a9", "alt_color": "12173f"},
})


def iso(d):
    return d.isoformat() + "Z"


def full(pts, reb, ast, stl=0, blk=0, to=2, fgm=None, fga=None, fg3m=None, fg3a=None, ftm=None, fta=None):
    return {"pts": pts, "reb": reb, "ast": ast, "stl": stl, "blk": blk, "to": to, "min": 34, "fgm": fgm, "fga": fga,
            "fg3m": fg3m, "fg3a": fg3a, "ftm": ftm, "fta": fta}


# ---------------------------------------------------------
# 1. Multi-game posts
# ---------------------------------------------------------

MITCHELL = "3908809"
# Most recent first. "at_vs" mixes home and away on purpose: the post shows "@" for all of them.
RUN = [("ORL", "@", 31, 5, 8, 11, 22), ("ATL", "vs", 28, 4, 6, 10, 21), ("DET", "@", 34, 6, 5, 12, 23),
       ("BOS", "vs", 26, 7, 9, 9, 18), ("MIA", "vs", 29, 3, 7, 11, 20), ("NYK", "@", 30, 5, 6, 11, 21)]


def mitchell_log(rows=RUN, tonight="7001"):
    out = []
    for i, (opp, at_vs, pts, reb, ast, fgm, fga) in enumerate(rows):
        out.append({"event_id": tonight if i == 0 else f"70{i:02d}", "date": f"2026-12-0{7 - i}T00:30Z", "opponent": opp,
                    "at_vs": at_vs, "result": "W",
                    "stats": {"pts": pts, "reb": reb, "ast": ast, "stl": 1, "blk": 0, "to": 2, "fgm": fgm, "fga": fga}})
    return out


def mitchell_box(rows=RUN):
    me = {"id": MITCHELL, "name": "Donovan Mitchell", "line": full(*rows[0][2:5], fgm=rows[0][5], fga=rows[0][6])}
    return box(game_id="7001", home=("ORL", 110), away=("CLE", 118), players={"CLE": [me]})


def test_multi_game_post_format_and_order():
    c = ctx(avg={MITCHELL: {"pts": 26.0, "reb": 4, "ast": 5, "gp": 20}}, logs={MITCHELL: (mitchell_log(), 20)})
    ev = detect_more.stretch_events([mitchell_box()], c, CFG)
    assert len(ev) == 1
    f = ev[0]["facts"]
    d = writer.template_write(f, "k")
    assert d["caption"] == ("Donovan Mitchell over his last 6 games:\n\n"
                            "31 PTS, 5 REB, 8 AST @ ORL\n28 PTS, 4 REB, 6 AST @ ATL\n34 PTS, 6 REB, 5 AST @ DET\n"
                            "26 PTS, 7 REB, 9 AST @ BOS\n29 PTS, 3 REB, 7 AST @ MIA\n30 PTS, 5 REB, 6 AST @ NYK")
    assert " vs" not in d["caption"] and writer.check(d, f, (["Donovan Mitchell"], list(TEAMS.values()))) == []
    assert f["games"][0]["opponent"] == "ORL"                               # most recent first
    # An edit that slips "vs." into a multi-game post is flagged.
    bad = dict(d, caption=d["caption"].replace("@ ATL", "vs. ATL"))
    assert any('"@"' in p for p in writer.check(bad, f, (["Donovan Mitchell"], list(TEAMS.values()))))


def test_multi_game_noteworthiness_is_all_around_and_explainable():
    # 21 a night isn't a scoring run, but 21/9/8 every night on good shooting is a consistent run.
    rows = [(o, a, 21, 9, 8, 8, 15) for o, a, *_ in RUN]
    c = ctx(avg={MITCHELL: {"pts": 20.0, "gp": 20}}, logs={MITCHELL: (mitchell_log(rows), 20)})
    ev = detect_more.stretch_events([mitchell_box(rows)], c, CFG)
    assert len(ev) == 1 and ev[0]["facts"]["reasons"] == ["consistent"]
    r = ev[0]["facts"]["rating"]
    assert r["avg"] >= CFG["stretch"]["min_avg_rating"] and r["floor"] >= CFG["stretch"]["min_floor"]
    # Playing several games isn't enough: an ordinary run posts nothing.
    plain = [(o, a, 14, 4, 3, 5, 12) for o, a, *_ in RUN]
    c2 = ctx(avg={MITCHELL: {"pts": 14.0, "gp": 20}}, logs={MITCHELL: (mitchell_log(plain), 20)})
    assert detect_more.stretch_events([mitchell_box(plain)], c2, CFG) == []
    # The thresholds are settings.
    strict = json.loads(json.dumps(CFG))
    strict["stretch"]["min_avg_rating"] = 99
    assert detect_more.stretch_events([mitchell_box(rows)], c, strict) == []


def test_multi_game_post_needs_every_game_complete_and_comes_once():
    log = mitchell_log()
    del log[3]["stats"]["reb"]                                              # one game missing a number
    c = ctx(avg={MITCHELL: {"pts": 26.0, "gp": 20}}, logs={MITCHELL: (log, 20)})
    assert detect_more.stretch_events([mitchell_box()], c, CFG) == []
    short = ctx(avg={MITCHELL: {"pts": 26.0, "gp": 20}}, logs={MITCHELL: (mitchell_log()[:4], 20)})
    assert detect_more.stretch_events([mitchell_box()], short, CFG) == []   # fewer games than the title would claim
    ok = ctx(avg={MITCHELL: {"pts": 26.0, "gp": 20}}, logs={MITCHELL: (mitchell_log(), 20)})
    assert detect_more.stretch_events([mitchell_box()], ok, CFG, lambda pid: True) == []   # cooldown


def test_other_formats_are_unchanged():
    evs = {e["dedupe_key"]: e for e in detect.detect([dec6()], ctx(avg={}), CFG, {})}
    single = writer.template_write(evs["perf:401937096:3136193"]["facts"], "k")
    assert single["caption"] == "Devin Booker tonight vs. the Rockets:\n\n31 PTS | 5 AST | 14/15 FT"
    duo = writer.template_write(evs["perf_duo:401937096:3155526:4871144"]["facts"], "k")
    assert duo["caption"].startswith("Alperen Sengun and Dillon Brooks tonight against the Suns:")


# ---------------------------------------------------------
# 3. Timeliness: the Dec 6-7 regressions
# ---------------------------------------------------------

LUKA, REAVES, HYLAND = "3945274", "4066457", "4278066"
# Opponents and scores are stand-ins; the stat lines are the ones Bluff posted.
LUKA_LINE = full(27, 10, 8, stl=1, to=4, fgm=8, fga=22, fg3m=3, fg3a=10, ftm=8, fta=9)
REAVES_LINE = full(26, 5, 6, stl=2, to=2, fgm=9, fga=17, fg3m=2, fg3a=7, ftm=6, fta=7)


def lakers(start, luka=LUKA_LINE, reaves=REAVES_LINE):
    b = box(game_id="401937101", home=("LAL", 118), away=("MEM", 109),
            players={"LAL": [{"id": LUKA, "name": "Luka Doncic", "line": luka}, {"id": REAVES, "name": "Austin Reaves", "line": reaves}]})
    b["date"] = iso(start)
    return b


def test_luka_reaves_duo_is_posted_once_even_when_corrections_flip_the_order(db_url):
    """Dec 7: the duo went out at 02:29:30Z ('Reaves and Doncic combine for 53'). After the 05:40 redeploy the
    final box score was read again with ESPN's corrections, the order of the two flipped, the two-player ID
    changed and 'Doncic and Reaves combine for 53' went out at 05:42:09Z. Now the ID doesn't depend on the
    order, and a player already covered for a game isn't covered again."""
    db_module.init_db(db_url)
    start = utcnow() - timedelta(hours=3)
    with db_module.SessionLocal() as db:
        first = detect.detect([lakers(start)], ctx(avg={}), CFG, {})
        made = detect.record(db, first, CFG)
        assert [r.dedupe_key for r in made if r.status == "new"] == [f"perf_duo:401937101:{LUKA}:{REAVES}"]
        db.commit()
        corrected = dict(REAVES_LINE, ast=7, stl=3)                                       # Reaves now rates higher
        assert performance.rating(corrected, True)[0] > performance.rating(LUKA_LINE, True)[0]
        again = detect.detect([lakers(start, reaves=corrected)], ctx(avg={}), CFG, {})
        assert any(e["dedupe_key"] == f"perf_duo:401937101:{LUKA}:{REAVES}" for e in again)  # same ID as before
        assert [r for r in detect.record(db, again, CFG) if r.status == "new"] == []


def test_a_duo_already_posted_under_the_old_id_blocks_the_repeat(db_url):
    """The live database still has the first duo under the old, order-dependent ID."""
    db_module.init_db(db_url)
    start = utcnow() - timedelta(hours=3)
    with db_module.SessionLocal() as db:
        old = next(e for e in detect.detect([lakers(start)], ctx(avg={}), CFG, {}) if e["kind"] == "duo")
        db.add(StoryEvent(dedupe_key=f"perf_duo:401937101:{REAVES}:{LUKA}", kind="duo", score=80, game_id="401937101",
                          facts_json=json.dumps(old["facts"]), status="drafted"))
        db.commit()
        rows = detect.record(db, detect.detect([lakers(start)], ctx(avg={}), CFG, {}), CFG)
        duo = next(r for r in rows if r.kind == "duo")
        assert duo.status == "skipped" and duo.reason == "Already covered for this game"


def hyland_box(start):
    line = full(17, 5, 4, stl=2, blk=1, to=1, fgm=6, fga=12, fg3m=3, fg3a=7, ftm=2, fta=2)
    b = box(game_id="401937100", home=("MIN", 115), away=("MEM", 104), players={"MIN": [{"id": HYLAND, "name": "Bones Hyland", "line": line}]})
    b["date"] = iso(start)
    return b


def test_hyland_late_post_is_never_published(db_url, monkeypatch):
    """Dec 7: the game tipped at 00:00Z and ended around 02:30Z. Hyland's line only qualified after the 05:40
    redeploy re-read the corrected box score; detected 05:42:05Z, drafted 05:42:10Z and auto-published at
    05:42:11Z, about three hours late. Now the post's moment ends performance.fresh_hours after the game
    ended (when Bluff first saw it final), so the late find is set aside and never drafted."""
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    start = utcnow() - timedelta(hours=5, minutes=42)
    with db_module.SessionLocal() as db:
        config.save(db, {"auto_publish": {"performances": True}})
        db.commit()
        b = hyland_box(start)
        detect.mark_final(db, [b], now=start + timedelta(hours=2, minutes=30))          # seen final before the restart
        db.commit()
        restart = hyland_box(start)
        detect.mark_final(db, [restart])                                                # restart: the sighting is kept
        assert restart["final_at"] == iso(start + timedelta(hours=2, minutes=30))
        evs = [e for e in detect.detect([restart], ctx(avg={}), CFG, {}) if e.get("player_id") == HYLAND]
        assert evs and evs[0]["facts"]["valid_until"] == iso(start + timedelta(hours=4, minutes=30))
        rows = detect.record(db, evs, CFG)
        assert rows[0].status == "skipped" and rows[0].reason.startswith("Too late")
        db.commit()
        assert service.draft_pending(db) == 0 and x.posts == []


def test_a_game_first_seen_after_an_outage_still_counts_as_ended_on_time(db_url):
    """No sighting at all (Bluff was down when the game ended): the end is capped at 3h15m after tip-off,
    so a restart can't make an old game look fresh."""
    db_module.init_db(db_url)
    start = utcnow() - timedelta(hours=5, minutes=42)
    with db_module.SessionLocal() as db:
        b = hyland_box(start)
        detect.mark_final(db, [b])
        assert detect.final_time(b) == iso(start + timedelta(hours=3, minutes=15))
        evs = [e for e in detect.detect([b], ctx(avg={}), CFG, {}) if e.get("player_id") == HYLAND]
        assert detect.record(db, evs, CFG)[0].reason.startswith("Too late")


def test_a_prompt_find_is_timely_and_not_overly_strict(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    start = utcnow() - timedelta(hours=2, minutes=40)
    with db_module.SessionLocal() as db:
        config.save(db, {"auto_publish": {"performances": True}})
        db.commit()
        b = hyland_box(start)
        detect.mark_final(db, [b])                                                      # just went final
        rows = detect.record(db, [e for e in detect.detect([b], ctx(avg={}), CFG, {}) if e.get("player_id") == HYLAND], CFG)
        assert rows[0].status == "new"
        db.commit()
        assert service.draft_pending(db) == 1 and len(x.posts) == 1                     # posted at once


def test_live_and_final_posts_dont_repeat_each_other(db_url):
    db_module.init_db(db_url)
    now = utcnow()
    def live(pts):
        b = dec6("556")
        b["final"] = False
        b["teams"] = {"PHX": [{"id": "3136193", "name": "Devin Booker", "line": {**dec6()["teams"]["PHX"][0]["line"], "pts": pts}}]}
        return b
    def final(pts):
        b = dec6("556")
        b["date"] = iso(now - timedelta(hours=3))
        b["teams"] = {"PHX": [{"id": "3136193", "name": "Devin Booker", "line": {**dec6()["teams"]["PHX"][0]["line"], "pts": pts}}]}
        return b
    with db_module.SessionLocal() as db:
        detect.record(db, performance.live_events(live(41), ctx(), CFG, detect._base_facts, now=now), CFG, now=now)
        db.commit()
        rows = detect.record(db, detect.detect([final(43)], ctx(avg={}), CFG, {}), CFG, now=now)
        assert rows[0].status == "skipped" and rows[0].reason == "Covered by the live post during the game"
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        db.query(StoryEvent).delete()
        db.commit()
        detect.record(db, performance.live_events(live(41), ctx(), CFG, detect._base_facts, now=now), CFG, now=now)
        db.commit()
        rows = detect.record(db, detect.detect([final(52)], ctx(avg={}), CFG, {}), CFG, now=now)
        assert rows[0].status == "new"                          # much more notable than the live post: a real follow-up


def stale_story(db, kind="statline", hours_ago=1, status="draft"):
    facts = {"kind": kind, "final": True, "valid_until": iso(utcnow() - timedelta(hours=hours_ago)),
             "player": {"id": HYLAND, "name": "Bones Hyland", "team": "MIN"}, "opponent": TEAMS["MEM"],
             "line": full(17, 5, 4, stl=2, fgm=6, fga=12, fg3m=3, fg3a=7)}
    s = Story(slug=f"t-{kind}-{status}-{hours_ago}", kind=kind, status=status, headline="Bones Hyland scores 17",
              description="d", caption="Bones Hyland tonight vs. the Grizzlies:\n\n17 PTS | 4 AST | 2 STL | 3/7 3P",
              hashtags="", facts_json=json.dumps(facts), refs_json="{}", writer="template", data_state="final")
    db.add(s)
    db.commit()
    return s.id


def test_stale_stories_leave_the_queue_and_auto_never_posts_them(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    with db_module.SessionLocal() as db:
        sid = stale_story(db)
        fresh = stale_story(db, hours_ago=-1)
        assert service.stale(db.get(Story, sid)).startswith("Stale") and service.stale(db.get(Story, fresh)) is None
        assert service.retire_stale(db) == 1
        db.commit()
        s = db.get(Story, sid)
        assert s.status == "rejected" and s.reject_reason.startswith("Stale")
        assert db.get(Story, fresh).status == "draft"
        a = stale_story(db, hours_ago=2, status="approved")
        st = db.get(Story, a)
        st.approved_by = service.AUTO.id
        db.commit()
        try:
            service.publish(db, a, service.AUTO)
            raise AssertionError("published a stale story")
        except service.StudioError as e:
            assert e.status == 409
        assert x.posts == []


def test_admin_sees_the_stale_warning_and_must_confirm(client, outbox, monkeypatch):
    x = FakeX(monkeypatch)
    boss = user(TestClient(client.app), outbox, "Admin")
    with db_module.SessionLocal() as db:
        sid = stale_story(db)
    s = client.get(f"/api/studio/stories/{sid}", headers=boss).json()
    assert s["stale"].startswith("Stale")
    r = client.post(f"/api/studio/stories/{sid}/decision", json={"action": "approve"}, headers=boss)
    assert r.status_code == 409 and r.json()["detail"].startswith("STALE:")
    r = client.post(f"/api/studio/stories/{sid}/decision", json={"action": "approve", "override_stale": True}, headers=boss)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    r = client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss)          # confirmed once: not asked again
    assert r.status_code == 200 and r.json()["status"] == "published" and len(x.posts) == 1


# ---------------------------------------------------------
# 2. Injury report first, then status updates
# ---------------------------------------------------------

def test_changes_before_the_report_window_go_into_the_report(db_url, monkeypatch):
    """Dec 7, 05:01Z: five status updates went out for games about 20 hours away, before any report. Now a
    change before the window opens isn't an update; the report carries it."""
    from tests.test_sportsroom_live import NOW, games
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    early = NOW - timedelta(hours=6)                         # the slate's games are hours away
    with db_module.SessionLocal() as db:
        run_scan(db, BASE, early - timedelta(minutes=10))
        run_scan(db, dict(BASE, SAS=[espn_row("41", "Victor Wembanyama", "Out", "Calf")]), early)
        assert db.scalars(select(Story).where(Story.kind == "player_status")).all() == []
        assert x.posts == []
        run_scan(db, dict(BASE, SAS=[espn_row("41", "Victor Wembanyama", "Out", "Calf")]), NOW)   # window open
        reports = db.scalars(select(Story).where(Story.kind == "matchup_injury_report")).all()
        assert reports and any("Wembanyama" in r.caption and "Out" in r.caption for r in reports)
        assert db.scalars(select(Story).where(Story.kind == "player_status")).all() == []


def test_status_update_waits_for_its_report_then_never_duplicates(db_url, monkeypatch):
    from tests.test_sportsroom_live import NOW
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    with db_module.SessionLocal() as db:
        config.save(db, {"auto_publish": {"injury_reports": False}})
        db.commit()
        run_scan(db, BASE, NOW)
        out = dict(BASE, SAS=[espn_row("41", "Victor Wembanyama", "Out", "Calf")])
        run_scan(db, out, NOW + timedelta(minutes=5))
        assert db.scalars(select(Story).where(Story.kind == "player_status")).all() == []   # waiting
        # The report is rejected: the update goes on its own right away.
        for r in db.scalars(select(Story).where(Story.kind == "matchup_injury_report")):
            r.status = "rejected"
        db.commit()
        service.draft_pending(db)
        db.commit()
        upd = db.scalars(select(Story).where(Story.kind == "player_status")).one()
        assert upd.status == "published" and len(x.posts) == 1
        run_scan(db, out, NOW + timedelta(minutes=15))                                        # same feed again
        assert len(db.scalars(select(Story).where(Story.kind == "player_status")).all()) == 1 and len(x.posts) == 1


def test_no_report_at_all_never_holds_an_update(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        assert service.waiting_for_report(db, "123", CFG) is False


# ---------------------------------------------------------
# Cup poster date
# ---------------------------------------------------------

def test_cup_poster_shows_the_game_day_not_the_day_the_story_was_made():
    """The pinned 'Semifinals are set' story was made on Dec 6; both games are on Dec 8 (ET)."""
    facts = {"kind": "tournament", "sub": "cup_set", "event": "nba_cup", "stage_label": "Semifinals",
             "date": "2026-12-06T23:10:00Z", "date_label": "Dec 6",
             "games": [{"away": TEAMS["ORL"], "home": TEAMS["CLE"], "start": "2026-12-08T22:30:00Z", "time": "5:30 PM ET"},
                       {"away": TEAMS["MEM"], "home": TEAMS["MIN"], "start": "2026-12-09T02:00:00Z", "time": "9:00 PM ET"}]}
    a = art.for_story("tournament", facts)
    assert a["date"] == "TUE, DEC 8"


def test_drafting_keeps_the_game_day_label(db_url, monkeypatch):
    db_module.init_db(db_url)
    seen = {}
    def fake_write(facts, *a, **k):
        seen.update(facts)
        return {"headline": "Semifinals are set", "description": "d", "caption": "c", "hashtags": []}, "template", []
    monkeypatch.setattr(writer, "write", fake_write)
    with db_module.SessionLocal() as db:
        facts = {"kind": "tournament", "sub": "cup_set", "date": "2026-12-06T23:10:00Z", "date_label": "TUE, DEC 8", "verified": True}
        db.add(StoryEvent(dedupe_key="tournament:cup_set:x", kind="tournament", score=90, facts_json=json.dumps(facts), status="new"))
        db.commit()
        service.create_from_event(db, db.scalar(select(StoryEvent)))
        assert seen["date_label"] == "TUE, DEC 8"


def test_report_goes_before_its_updates_even_found_in_the_same_scan(db_url, monkeypatch):
    """Dec 7: Gary Payton II's update (9:12 AM CT) went out 10 hours before GSW at NOP and before any report,
    under the old all-day rule (round 5 went live at 11:20 AM CT). Now: no update before the report window,
    and at the window the report is drafted before the game's updates, whatever their scores."""
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        db.add(StoryEvent(dedupe_key="status:1:g1:none>out", kind="player_status", score=99, game_id="g1",
                          facts_json=json.dumps({"kind": "player_status", "game_id": "g1"}), status="new"))
        db.add(StoryEvent(dedupe_key="matchup_injuries:g1", kind="matchup_injury_report", score=10, game_id="g1",
                          facts_json=json.dumps({"kind": "matchup_injury_report", "game_id": "g1"}), status="new"))
        db.commit()
        order = []
        monkeypatch.setattr(service, "create_from_event", lambda db, e, cfg=None: order.append(e.kind))
        monkeypatch.setattr(service, "auto_publish", lambda *a, **k: None)
        service.draft_pending(db)
        assert order[0] == "matchup_injury_report"


def test_update_waits_for_a_report_found_but_not_drafted_yet(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        db.add(StoryEvent(dedupe_key="matchup_injuries:g2", kind="matchup_injury_report", score=95, game_id="g2",
                          facts_json="{}", status="new"))
        db.commit()
        assert service.waiting_for_report(db, "g2", CFG) is True
        later = utcnow() + timedelta(minutes=CFG["player_status"]["report_hold_minutes"] + 1)
        assert service.waiting_for_report(db, "g2", CFG, now=later) is False          # never held for long
        db.scalar(select(StoryEvent)).status = "skipped"                               # the report won't come
        db.commit()
        assert service.waiting_for_report(db, "g2", CFG) is False
