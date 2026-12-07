"""Sportsroom: accurate news, publishing controls, story management and website-only graphics.

Covers: placeholders (TBD) never posted; a fresh-start baseline so old news is never published; whole-number
scores; tournament previews (one or two games per story, 3+ split); the Kill Switch over per-category
auto-publishing; admin-only delete; one pinned Top Story; the homepage limit; 72-hour expiry with relevance
retention; website graphics for each format; X posts staying text-only.
"""

import inspect
import json
import re
import secrets
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
from models import Story, StoryEvent, utcnow
from sportsroom import art, config, detect, detect_live, service, writer, xclient
from tests.test_groups import user
from tests.test_sportsroom import TEAMS, app, box, client, ctx  # noqa: F401  (fixtures)
from tests.test_sportsroom_live import BASE, FakeX, espn_row, games as slate_games, run_scan

TEAMS.update({
    "BOS": {"abbr": "BOS", "name": "Boston Celtics", "short": "Celtics", "color": "007a33", "alt_color": "ba9653"},
    "ATL": {"abbr": "ATL", "name": "Atlanta Hawks", "short": "Hawks", "color": "c8102e", "alt_color": "fdb927"},
    "SAS": {"abbr": "SAS", "name": "San Antonio Spurs", "short": "Spurs", "color": "000000", "alt_color": "c4ced4"},
    "MEM": {"abbr": "MEM", "name": "Memphis Grizzlies", "short": "Grizzlies", "color": "5d76a9", "alt_color": "12173f"},
    "DAL": {"abbr": "DAL", "name": "Dallas Mavericks", "short": "Mavericks", "color": "0064b1", "alt_color": "bbc4ca"},
    "NYK": {"abbr": "NYK", "name": "New York Knicks", "short": "Knicks", "color": "006bb6", "alt_color": "f58426"},
    "POR": {"abbr": "POR", "name": "Portland Trail Blazers", "short": "Trail Blazers", "color": "e03a3e", "alt_color": "000000"},
    "DET": {"abbr": "DET", "name": "Detroit Pistons", "short": "Pistons", "color": "c8102e", "alt_color": "1d42ba"},
})
CFG = config.DEFAULTS
REAL_CREATE_POST = xclient.create_post


def et(days, hour, minute=0):
    """Naive UTC for an Eastern clock time `days` from today (keeps a slate on one Eastern date)."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    z = ZoneInfo("America/New_York")
    d = datetime.now(z).replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=days)
    return d.astimezone(timezone.utc).replace(tzinfo=None)


def iso(d):
    return d.isoformat() + "Z"


def tgame(gid, away, home, start, kind="nba_cup", label="NBA Cup · Quarterfinal", state="pre"):
    return {"id": gid, "scheduled_start": iso(start), "status_state": state, "visitor_abbreviation": away, "home_abbreviation": home,
            "special": {"kind": kind, "label": label}}


def day_at(hours_from_now):
    return utcnow().replace(microsecond=0) + timedelta(hours=hours_from_now)


# ---------------------------------------------------------
# 1. Placeholders are never posted
# ---------------------------------------------------------

def test_tbd_matchups_are_never_announced():
    now = utcnow().replace(hour=15, minute=0, second=0, microsecond=0)   # 10 AM ET: both games fall on the same ET day
    final = [tgame("c9", "TBD", "TBD", now + timedelta(hours=10), label="NBA Cup · Championship")]
    assert detect_live.tournament_events(final, [], ctx(), CFG, now) == []
    half = [tgame("c1", "BOS", "ATL", now + timedelta(hours=10), label="NBA Cup · Semifinal"),
            tgame("c2", "TBD", "MEM", now + timedelta(hours=13), label="NBA Cup · Semifinal")]
    assert detect_live.tournament_events(half, [], ctx(), CFG, now) == []          # wait for the whole day, never half of it
    for text in ("The 2026 NBA Cup Championship is set:\n\nTBD @ TBD", "Celtics @ TBA tonight", "Lineup alert: None will start",
                 "Spurs @ {home} at 7"):
        assert writer.incomplete(text), text
    assert writer.incomplete("MEM:\nNone\n\nSAS:\nVictor Wembanyama - Out") == []   # the injury report's "nobody listed"
    assert not detect.real_team(ctx(), "TBD") and not detect.real_team(ctx(), "") and detect.real_team(ctx(), "BOS")


def test_a_placeholder_story_can_never_be_approved(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        s = Story(slug="t-1", kind="manual", status="draft", headline="NBA Cup Championship set: TBD @ TBD",
                  caption="The 2026 NBA Cup Championship is set:\n\nTBD @ TBD", facts_json="{}", refs_json="{}")
        db.add(s)
        db.commit()
        assert any("placeholder" in p for p in service.quality_problems(s, db))


# ---------------------------------------------------------
# 2. Fresh start: old news is never published
# ---------------------------------------------------------

def ev(key, when, kind="scoring", score=80):
    return {"dedupe_key": key, "kind": kind, "score": score, "game_id": key, "player_id": None, "team_abbr": "LAL",
            "facts": {"date": iso(when), "kind": kind}}


def test_fresh_start_baseline_and_old_news(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        now = utcnow()
        # Before this version: an event was waiting and the detector had an unreviewed draft. A manual draft too.
        db.add(StoryEvent(dedupe_key="old-wait", kind="tournament", score=92, facts_json="{}", status="new"))
        db.add(Story(slug="d-1", kind="tournament", status="draft", headline="Grizzlies advance", caption="x", facts_json="{}", refs_json="{}"))
        db.add(Story(slug="d-2", kind="manual", status="draft", headline="Mine", caption="x", facts_json="{}", refs_json="{}", created_by="7"))
        db.add(Story(slug="p-1", kind="scoring", status="published", headline="Old but published", caption="x", facts_json="{}",
                     refs_json="{}", published_at=now - timedelta(hours=2)))
        db.commit()
        out = detect.ensure_baseline(db)
        db.commit()
        assert out["events"] == 1 and out["drafts"] == 1 and detect.ensure_baseline(db) is None      # only once
        statuses = {s.slug: s.status for s in db.scalars(select(Story))}
        assert statuses == {"d-1": "rejected", "d-2": "draft", "p-1": "published"}                     # history kept
        assert db.scalar(select(StoryEvent).where(StoryEvent.dedupe_key == "old-wait")).status == "skipped"
        base = detect.baseline(db)
        rows = detect.record(db, [ev("yesterday", now - timedelta(hours=20)), ev("before", base - timedelta(minutes=30)),
                                  ev("after", base + timedelta(seconds=1))], CFG, now=base + timedelta(minutes=5))
        db.commit()
        got = {r.dedupe_key: (r.status, r.reason) for r in rows}
        assert got["after"] == ("new", None)
        assert got["before"][0] == got["yesterday"][0] == "skipped" and "fresh start" in got["before"][1].lower()
        # Seen again on the next scan: still not new (the key is known).
        assert detect.record(db, [ev("before", base - timedelta(minutes=30))], CFG) == []
        assert db.scalars(select(StoryEvent.dedupe_key).where(StoryEvent.status == "new")).all() == ["after"]


def test_old_results_from_yesterday_are_not_news(db_url):
    """The bug: yesterday's NBA Cup quarterfinals were posted as new the next day."""
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        now = utcnow()
        detect.fresh_start(db, now=now - timedelta(days=3))                     # an older baseline: only the age rule applies
        yday = now - timedelta(hours=22)
        g = tgame("401", "POR", "MEM", yday, state="final")
        b = box(game_id="401", home=("MEM", 102.0), away=("POR", 88.0))
        b["date"] = iso(yday)
        evs = detect_live.tournament_events([g], [b], ctx(), CFG, now)
        assert len(evs) == 1
        row = detect.record(db, evs, CFG, now=now)[0]
        assert row.status == "skipped" and row.reason.startswith("Old news")


# ---------------------------------------------------------
# 3. Whole-number scores
# ---------------------------------------------------------

def test_scores_are_whole_numbers():
    assert detect.score(102.0) == 102 and detect.score("117") == 117 and detect.score(None) is None
    now = utcnow()
    g = tgame("402", "DET", "BOS", now - timedelta(hours=3), state="final")
    b = box(game_id="402", home=("BOS", 117.0), away=("DET", 103.0))
    f = detect_live.tournament_events([g], [b], ctx(), CFG, now)[0]["facts"]
    d = writer.template_write(f, "k")
    assert d["caption"] == f"The Celtics beat the Pistons 117-103 to advance to the {f['year']} NBA Cup Semifinals."
    assert ".0" not in json.dumps(d) and writer.check(d, f, ([], list(TEAMS.values()))) == []
    assert writer.incomplete("The Grizzlies beat the Trail Blazers 102.0-88.0") == ["a score has decimals (scores are whole numbers)"]


# ---------------------------------------------------------
# Tournament previews: one story per game, or two same-day games together
# ---------------------------------------------------------

def test_tournament_previews_group_by_day():
    now = et(1, 12)                                                            # noon Eastern, game day
    two = [tgame("q1", "BOS", "ATL", et(1, 19)), tgame("q2", "SAS", "DAL", et(1, 21, 30))]
    evs = detect_live.tournament_events(two, [], ctx(), CFG, now)
    assert len(evs) == 1 and [g["game_id"] for g in evs[0]["facts"]["games"]] == ["q1", "q2"]
    f = evs[0]["facts"]
    d = writer.template_write(f, "k")
    assert d["caption"] == f"NBA Cup Quarterfinals, {f['day']}:\n\nCeltics @ Hawks, 7:00 PM ET\nSpurs @ Mavericks, 9:30 PM ET"
    assert writer.check(d, f, ([], list(TEAMS.values()))) == []
    assert f["relevant_until"] > f["valid_until"]                              # stays relevant until the games are played
    # Three on one day: three stories, never squeezed into two-game graphics.
    three = two + [tgame("q3", "NYK", "MEM", et(1, 22))]
    evs = detect_live.tournament_events(three, [], ctx(), CFG, now)
    assert sorted(len(e["facts"]["games"]) for e in evs) == [1, 1, 1]
    # Different days: each day its own story, posted as that day approaches.
    split = [tgame("s1", "BOS", "ATL", et(1, 19), label="NBA Cup · Semifinal"),
             tgame("s2", "SAS", "MEM", et(3, 19), label="NBA Cup · Semifinal")]
    evs = detect_live.tournament_events(split, [], ctx(), CFG, now)
    assert [e["facts"]["games"][0]["game_id"] for e in evs] == ["s1"]
    one = detect_live.tournament_events(split, [], ctx(), CFG, et(3, 10))
    assert [e["facts"]["games"][0]["game_id"] for e in one] == ["s2"]
    po = detect_live.tournament_events([tgame("p1", "BOS", "NYK", et(1, 19, 30), kind="playoffs", label="Playoffs - Round 2, Game 3")],
                                       [], ctx(), CFG, now)[0]["facts"]
    assert po["games"][0]["time"] == "7:30 PM ET" and writer.template_write(po, "k")["caption"] == f"NBA Playoffs, Round 2, Game 3: Celtics @ Knicks, {po['day']} at {po['games'][0]['time']}."


# ---------------------------------------------------------
# 4-6. Kill Switch, categories, manual approval
# ---------------------------------------------------------

def test_kill_switch_stops_every_automatic_post_and_keeps_category_choices(db_url, monkeypatch, client, outbox):  # noqa: F811
    x = FakeX(monkeypatch)
    boss = user(TestClient(client.app), outbox, "Admin")
    r = client.put("/api/studio/config", json={"auto_publish_paused": True}, headers=boss)
    assert r.status_code == 200 and r.json()["config"]["auto_publish_paused"] is True
    ov = client.get("/api/studio/overview", headers=boss).json()
    assert ov["paused"] is True and {c["key"]: c["auto"] for c in ov["categories"]}["injury_reports"] is True   # choices kept
    with db_module.SessionLocal() as db:
        run_scan(db, BASE, utcnow().replace(microsecond=0), gs=[slate_games()[0]])
        held = db.scalars(select(Story).where(Story.kind == "matchup_injury_report")).one()
        assert held.status == "draft" and any("Kill Switch" in f["text"] for f in json.loads(held.review_json))
    assert x.posts == []                                                       # detected and drafted, not posted
    # Manual approval still works while paused.
    assert client.post(f"/api/studio/stories/{held.id}/decision", json={"action": "approve"}, headers=boss).status_code == 200
    assert client.post(f"/api/studio/stories/{held.id}/publish", json={}, headers=boss).status_code == 200
    assert len(x.posts) == 1
    # Off again: categories work as configured, untouched.
    client.put("/api/studio/config", json={"auto_publish_paused": False}, headers=boss)
    cfg = client.get("/api/studio/config", headers=boss).json()["config"]
    assert cfg["auto_publish"] == config.DEFAULTS["auto_publish"] and cfg["auto_publish_paused"] is False
    with db_module.SessionLocal() as db:
        run_scan(db, dict(BASE, HOU=[espn_row("16", "Steven Adams", "Doubtful", "Ankle")]), utcnow().replace(microsecond=0) + timedelta(minutes=10),
                 gs=[slate_games()[0]])
        upd = db.scalars(select(Story).where(Story.kind == "player_status")).one()
        assert upd.status == "published" and len(x.posts) == 2
    # A category switched off: drafted for approval, not posted.
    client.put("/api/studio/config", json={"auto_publish": {"player_status": False}}, headers=boss)
    with db_module.SessionLocal() as db:
        run_scan(db, dict(BASE, HOU=[espn_row("16", "Steven Adams", "Out", "Ankle")]), utcnow().replace(microsecond=0) + timedelta(minutes=20),
                 gs=[slate_games()[0]])
        last = db.scalars(select(Story).where(Story.kind == "player_status").order_by(Story.id.desc())).first()
        assert last.status == "draft" and len(x.posts) == 2


# ---------------------------------------------------------
# 7-13. Delete, pin, homepage limit, Stories page, expiry
# ---------------------------------------------------------

def published(db, headline, minutes_ago=10, kind="manual", facts=None, ttl=72):
    when = utcnow() - timedelta(minutes=minutes_ago)
    s = Story(slug=f"s-{secrets.token_hex(4)}", kind=kind, status="published", headline=headline, description="d", caption=headline,
              facts_json=json.dumps(facts or {}), refs_json="{}", published_at=when, created_at=when, updated_at=when)
    s.expires_at = service.expiry_for(s, ttl)
    db.add(s)
    db.commit()
    return s.id


def test_only_admins_delete_stories_and_deleted_stories_are_gone(client, outbox):  # noqa: F811
    boss = user(TestClient(client.app), outbox, "Admin")
    fan = user(TestClient(client.app), outbox, "Fan")
    with db_module.SessionLocal() as db:
        db.add(StoryEvent(dedupe_key="e-del", kind="scoring", score=90, facts_json="{}", status="drafted"))
        db.commit()
        eid = db.scalar(select(StoryEvent.id).where(StoryEvent.dedupe_key == "e-del"))
        sid = published(db, "Delete me")
        db.get(Story, sid).event_id = eid
        db.commit()
    slug = client.get("/api/stories").json()["stories"][0]["slug"]
    assert client.delete(f"/api/studio/stories/{sid}?confirm=true", headers=fan).status_code == 403
    assert client.delete(f"/api/studio/stories/{sid}?confirm=true").status_code == 401
    assert client.delete(f"/api/studio/stories/{sid}", headers=boss).status_code == 409             # needs confirmation
    assert client.delete(f"/api/studio/stories/{sid}?confirm=true", headers=boss).status_code == 204
    assert client.get("/api/stories").json()["stories"] == [] and client.get(f"/api/stories/{slug}").status_code == 404
    with db_module.SessionLocal() as db:
        assert db.get(Story, sid) is None
        assert db.scalar(select(StoryEvent).where(StoryEvent.id == eid)).status == "skipped"           # never drafted again


def test_one_pinned_top_story_and_the_homepage_limit(client, outbox):  # noqa: F811
    boss = user(TestClient(client.app), outbox, "Admin")
    with db_module.SessionLocal() as db:
        ids = [published(db, f"Story {i}", minutes_ago=100 - i) for i in range(8)]      # Story 7 is newest
    pin = lambda sid, action="feature": client.post(f"/api/studio/stories/{sid}/decision", json={"action": action}, headers=boss)  # noqa: E731
    assert pin(ids[2]).status_code == 200
    home = client.get("/api/stories?home=true").json()["stories"]
    assert len(home) == config.DEFAULTS["home_limit"] == 5 and home[0]["headline"] == "Story 2" and home[0]["pinned"]
    assert pin(ids[5]).status_code == 200                                     # replaces the pin
    home = client.get("/api/stories?home=true").json()["stories"]
    assert home[0]["headline"] == "Story 5" and [s["pinned"] for s in home].count(True) == 1
    assert client.get("/api/studio/overview", headers=boss).json()["pinned"]["id"] == ids[5]
    assert pin(ids[5], "unfeature").status_code == 200
    assert client.get("/api/stories?home=true").json()["stories"][0]["headline"] == "Story 7"     # newest leads again
    client.put("/api/studio/config", json={"home_limit": 3}, headers=boss)
    assert len(client.get("/api/stories?home=true").json()["stories"]) == 3
    # The Stories page still has every story.
    first = client.get("/api/stories?limit=5").json()
    rest = client.get("/api/stories?limit=5&offset=5").json()
    assert first["more"] and not rest["more"] and len(first["stories"]) + len(rest["stories"]) == 8


def test_stories_expire_after_72_hours_unless_still_relevant(client, outbox):  # noqa: F811
    boss = user(TestClient(client.app), outbox, "Admin")
    with db_module.SessionLocal() as db:
        fresh = published(db, "Fresh")
        old = published(db, "Old result", minutes_ago=73 * 60)
        later = utcnow() + timedelta(hours=30)
        upcoming = published(db, "Semifinals preview", minutes_ago=80 * 60, kind="tournament",
                             facts={"relevant_until": iso(later)})
        played = published(db, "Preview, games done", minutes_ago=10 * 60, kind="tournament",
                           facts={"relevant_until": iso(utcnow() - timedelta(hours=1))})
        s = db.get(Story, fresh)
        assert abs((s.expires_at - s.published_at) - timedelta(hours=72)) < timedelta(seconds=1)
        assert db.get(Story, upcoming).expires_at > db.get(Story, upcoming).published_at + timedelta(hours=72)
    pin = client.post(f"/api/studio/stories/{old}/decision", json={"action": "feature"}, headers=boss)
    assert pin.status_code == 409                                                # expired: can't be pinned
    # Not shown even before the cleanup runs...
    heads = {x["headline"] for x in client.get("/api/stories").json()["stories"]}
    assert heads == {"Fresh", "Semifinals preview"}
    # ...and the cleanup moves them out for good (kept for the record, off the site, never pinned).
    with db_module.SessionLocal() as db:
        db.get(Story, fresh).featured_at = utcnow()
        db.get(Story, played).featured_at = utcnow()
        db.commit()
        assert service.expire_stories(db) == 2
        db.commit()
        gone = db.get(Story, played)
        assert gone.status == "expired" and gone.featured_at is None and db.get(Story, old).status == "expired"
        slug = gone.slug
    assert client.get(f"/api/stories/{slug}").status_code == 404
    assert {x["id"] for x in client.get("/api/studio/stories?status=expired", headers=boss).json()["stories"]} == {old, played}


def test_auto_published_stories_get_their_expiry(db_url, monkeypatch):
    db_module.init_db(db_url)
    FakeX(monkeypatch)
    with db_module.SessionLocal() as db:
        run_scan(db, BASE, utcnow().replace(microsecond=0), gs=[slate_games()[0]])
        s = db.scalars(select(Story).where(Story.kind == "matchup_injury_report")).one()
        assert s.status == "published" and s.expires_at - s.published_at == timedelta(hours=72)


# ---------------------------------------------------------
# 14-15. Website graphics; X stays text-only
# ---------------------------------------------------------

def test_website_graphics_for_each_format():
    now = et(1, 12)
    cup = detect_live.tournament_events([tgame("q1", "BOS", "ATL", et(1, 19)), tgame("q2", "SAS", "DAL", et(1, 21, 30))],
                                        [], ctx(), CFG, now)[0]["facts"]
    a = art.for_story("tournament", cup)
    assert a["type"] == "tournament" and a["trophy"] == "nba-cup" and a["stage"] == "QUARTERFINALS" and len(a["games"]) == 2
    assert [g["away"]["abbr"] + "@" + g["home"]["abbr"] for g in a["games"]] == ["BOS@ATL", "SAS@DAL"]       # visitor left, home right
    assert all(g["time"].endswith(" ET") for g in a["games"]) and a["date"] == cup["date_label"]
    po = detect_live.tournament_events([tgame("p1", "BOS", "NYK", et(1, 19), kind="playoffs", label="Playoffs - Round 2, Game 3")],
                                       [], ctx(), CFG, now)[0]["facts"]
    assert art.for_story("tournament", po)["trophy"] == "larry-obrien"
    res = detect_live.tournament_events([tgame("r1", "DET", "BOS", utcnow() - timedelta(hours=3), state="final")],
                                        [box(game_id="r1", home=("BOS", 117.0), away=("DET", 103.0))], ctx(), CFG, utcnow())[0]["facts"]
    g = art.for_story("tournament", res)["games"][0]
    assert g["final"] and (g["away"]["score"], g["home"]["score"]) == (103, 117)
    report = {"away": dict(TEAMS["MIL"] if "MIL" in TEAMS else TEAMS["BOS"]), "home": dict(TEAMS["ATL"]), "start": iso(now)}
    m = art.for_story("matchup_injury_report", report)
    assert m["type"] == "matchup" and m["label"] == "INJURY REPORT"
    ps = art.for_story("player_status", {"player": {"id": "41", "name": "Victor Wembanyama"}, "team": dict(TEAMS["SAS"]),
                                         "status_label": "Doubtful", "change": "downgraded"})
    assert ps == {"type": "player", "player": {"id": "41", "name": "Victor Wembanyama"}, "team": art.team(TEAMS["SAS"]), "label": "DOUBTFUL"}
    perf = art.for_story("scoring", {"player": {"id": "77", "name": "Luka Doncic"}, "team": dict(TEAMS["LAL"]),
                                     "line": {"pts": 45, "reb": 12, "ast": 11, "stl": 1, "blk": 0}})
    assert perf["label"] == "45 PTS · 12 REB · 11 AST" and perf["team"]["color"] == TEAMS["LAL"]["color"]
    # Anything missing or a placeholder: no graphic (the site falls back to the plain card).
    assert art.for_story("matchup_injury_report", {"away": {"abbr": "TBD", "name": "TBD"}, "home": dict(TEAMS["ATL"])}) is None
    assert art.for_story("tournament", {"event": "nba_cup", "stage_label": "Final", "sub": "preview",
                                        "games": [{"away": {"abbr": "TBD", "name": "TBD"}, "home": {"abbr": "TBD", "name": "TBD"}, "time": "8:30 PM ET"}]}) is None
    assert art.for_story("night", {}) is None


def test_x_posts_stay_text_only(db_url, monkeypatch, client, outbox):  # noqa: F811
    x = FakeX(monkeypatch)
    with db_module.SessionLocal() as db:
        run_scan(db, BASE, utcnow().replace(microsecond=0), gs=[slate_games()[0]])
        s = db.scalars(select(Story).where(Story.kind == "matchup_injury_report")).one()
    assert s.status == "published" and json.loads(client.get(f"/api/stories/{s.slug}").content)["art"]["type"] == "matchup"   # site: graphic
    assert x.posts == [{"text": s.caption, "reply_to": None, "extra": {}}]                                                        # X: text
    params = inspect.signature(REAL_CREATE_POST).parameters
    assert list(params) == ["db", "text", "reply_to"]
    assert not any(hasattr(xclient, n) for n in ("upload_image", "upload_media", "media_upload"))
    assert not re.search(r"\b(art|story_art|trophy|headshot|logo)\b", inspect.getsource(xclient))
