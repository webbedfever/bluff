"""Time-sensitive Sportsroom posts and automatic publishing.

Team vs. team injury reports (several games, only the two teams of each game, free-tier length),
player status updates as their own standalone posts (any rostered player, whatever his stats), confirmed
lineups, tournament updates, standings, surprising records, and per-category auto-publishing that
never publishes unverified data and never posts twice.
"""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
from models import Story, StoryPublish, utcnow
from sportsroom import config, detect, detect_live, service, writer, xclient
from tests.test_groups import user
from tests.test_sportsroom import TEAMS, app, box, client, ctx  # noqa: F401  (fixtures)

TEAMS.update({
    "HOU": {"abbr": "HOU", "name": "Houston Rockets", "short": "Rockets"},
    "PHX": {"abbr": "PHX", "name": "Phoenix Suns", "short": "Suns"},
    "MEM": {"abbr": "MEM", "name": "Memphis Grizzlies", "short": "Grizzlies"},
    "SAS": {"abbr": "SAS", "name": "San Antonio Spurs", "short": "Spurs"},
    "BOS": {"abbr": "BOS", "name": "Boston Celtics", "short": "Celtics"},
    "ATL": {"abbr": "ATL", "name": "Atlanta Hawks", "short": "Hawks"},
})
ALL = list(TEAMS.values())
NOW = utcnow().replace(microsecond=0)


def iso(d):
    return d.isoformat() + "Z"


def games(start1=None, start2=None):
    """Two games later today (Eastern), always in the future relative to the real clock."""
    s1 = start1 or NOW + timedelta(minutes=90)
    s2 = start2 or NOW + timedelta(minutes=100)
    return [{"id": "g1", "scheduled_start": iso(s1), "status_state": "pre", "visitor_abbreviation": "HOU", "home_abbreviation": "PHX"},
            {"id": "g2", "scheduled_start": iso(s2), "status_state": "pre", "visitor_abbreviation": "MEM", "home_abbreviation": "SAS"}]


def espn_row(pid, name, status, body=None):
    return {"athlete": {"id": pid, "displayName": name}, "status": status, "details": {"type": body} if body else {}}


def espn_feed(rows_by_team):
    return {"injuries": [{"displayName": TEAMS[abbr]["name"], "injuries": rows} for abbr, rows in rows_by_team.items()]}


ROSTER_NAMES = {"HOU": [("11", "Fred VanVleet"), ("12", "Amen Thompson"), ("13", "Kevin Durant"), ("14", "Jabari Smith Jr."), ("15", "Alperen Sengun"), ("16", "Steven Adams")],
                "PHX": [("21", "Devin Booker"), ("22", "Mark Williams")],
                "MEM": [("31", "Cam Spencer"), ("32", "Ja Morant")],
                "SAS": [("41", "Victor Wembanyama"), ("42", "De'Aaron Fox")],
                "LAL": [("51", "LeBron James")]}
ROSTERS = {abbr: {"players": [{"id": pid, "name": n} for pid, n in rows]} for abbr, rows in ROSTER_NAMES.items()}
AVG = {pid: {"pts": 18.0, "gp": 20} for rows in ROSTER_NAMES.values() for pid, _ in rows}


def feeds(rows_by_team, age_min=3):
    return {"injuries": detect_live.parse_injury_feed(espn_feed(rows_by_team), ALL), "injuries_at": NOW - timedelta(minutes=age_min),
            "lineups": [], "lineups_at": None}


BASE = {"HOU": [espn_row("16", "Steven Adams", "Out", "Ankle")], "PHX": [espn_row("22", "Mark Williams", "Out", "Knee")],
        "MEM": [espn_row("31", "Cam Spencer", "Questionable", "Back")], "SAS": [espn_row("41", "Victor Wembanyama", "Questionable", "Calf")],
        "LAL": [espn_row("51", "LeBron James", "Out", "Foot")]}


# ---------------------------------------------------------
# Team vs. team injury reports
# ---------------------------------------------------------

def test_one_report_per_game_with_only_its_two_teams():
    c = ctx(avg=AVG)
    events = detect_live.matchup_reports(games(), feeds(BASE), ROSTERS, c, config.DEFAULTS, NOW)
    assert [e["dedupe_key"] for e in events] == ["matchup_injuries:g1", "matchup_injuries:g2"]
    mem_sas = events[1]["facts"]
    assert mem_sas["verified"] is True and [s["abbr"] for s in (mem_sas["away"], mem_sas["home"])] == ["MEM", "SAS"]
    d = writer.template_write(mem_sas, "k")
    assert d["caption"] == (f"Injury report: Grizzlies @ Spurs ({mem_sas['date_short']})\n\nMEM:\nCam Spencer - Questionable\n\n"
                            "SAS:\nVictor Wembanyama - Questionable")
    assert "LeBron" not in json.dumps([e["facts"] for e in events])           # LAL doesn't play today
    assert writer.check(d, mem_sas, (["Cam Spencer", "Victor Wembanyama", "LeBron James"], ALL)) == []
    # Too early (more than 2 hours before tip) -> nothing yet; a game with nobody listed -> no report.
    assert detect_live.matchup_reports(games(NOW + timedelta(hours=5), NOW + timedelta(hours=5)), feeds(BASE), ROSTERS, c, config.DEFAULTS, NOW) == []
    quiet = {k: v for k, v in BASE.items() if k not in ("HOU", "PHX")}
    assert [e["game_id"] for e in detect_live.matchup_reports(games(), feeds(quiet), ROSTERS, c, config.DEFAULTS, NOW)] == ["g2"]


def test_unverifiable_reports_are_flagged_not_trusted():
    c = ctx(avg=AVG)
    stale = detect_live.matchup_reports(games(), feeds(BASE, age_min=90), ROSTERS, c, config.DEFAULTS, NOW)[0]["facts"]
    assert stale["verified"] is False and "minutes old" in stale["verify_notes"][0]
    traded = dict(BASE, PHX=[espn_row("99", "Someone Else", "Out")])          # listed for PHX but not on its roster
    f = detect_live.matchup_reports(games(), feeds(traded), ROSTERS, c, config.DEFAULTS, NOW)[0]["facts"]
    assert f["verified"] is False and "isn't on the PHX roster" in " ".join(f["verify_notes"])
    junk = {"injuries": [{"displayName": "Houston Rockets", "injuries": [{"athlete": {"id": "11", "displayName": "X"}, "status": "Unclear"}]}]}
    assert detect_live.parse_injury_feed(junk, ALL) == {}                     # unreadable status: dropped, never guessed


def test_crowded_reports_still_fit_the_free_tier():
    names = [f"Player Number{i} Longname" for i in range(9)]
    many = {"HOU": [espn_row(str(100 + i), n, "Out" if i % 2 else "Questionable") for i, n in enumerate(names)],
            "PHX": [espn_row("22", "Mark Williams", "Out")]}
    rosters = dict(ROSTERS, HOU={"players": [{"id": str(100 + i), "name": n} for i, n in enumerate(names)]})
    f = detect_live.matchup_reports(games(), feeds(many), rosters, ctx(avg=AVG), config.DEFAULTS, NOW)[0]["facts"]
    d = writer.template_write(f, "k")
    assert writer.x_length(d["caption"]) <= writer.CAPTION_MAX
    assert all(n.split()[-1] in d["caption"] for n in names)                  # everyone is still in it
    assert "Out: " in d["caption"] and "Questionable: " in d["caption"]


# ---------------------------------------------------------
# Player status updates
# ---------------------------------------------------------

def test_status_changes_become_their_own_short_posts():
    c = ctx(avg={**AVG, "16": {"pts": 2.0}})          # Adams averages 2 points: still covered
    first, snap = detect_live.status_updates(games(), feeds(BASE), {}, ROSTERS, c, config.DEFAULTS, NOW)
    assert first == [] and snap["players"]["41"]["status"] == "questionable"   # first look: snapshot only
    later = NOW + timedelta(minutes=10)
    changed = dict(BASE, SAS=[espn_row("41", "Victor Wembanyama", "Doubtful", "Calf")],
                   HOU=[espn_row("16", "Steven Adams", "Questionable", "Ankle")],         # bench player: news too
                   LAL=[espn_row("51", "LeBron James", "Questionable", "Foot")])          # not playing today
    fd = feeds(changed)
    fd["injuries_at"] = later
    ev, snap2 = detect_live.status_updates(games(), fd, snap, ROSTERS, c, config.DEFAULTS, later)
    assert sorted(e["facts"]["player"]["name"] for e in ev) == ["Steven Adams", "Victor Wembanyama"]
    assert len({e["score"] for e in ev}) == 1                                   # no ranking by points either
    adams = next(e["facts"] for e in ev if e["facts"]["player"]["name"] == "Steven Adams")
    assert writer.template_write(adams, "k")["caption"] == f"Steven Adams (ankle) upgraded to questionable {adams['day']}."
    f = next(e["facts"] for e in ev if e["facts"]["player"]["name"] == "Victor Wembanyama")
    assert f["change"] == "downgraded" and f["game_id"] == "g2" and f["verified"] is True
    d = writer.template_write(f, "k")
    assert d["caption"] == f"Victor Wembanyama (calf) downgraded to doubtful {f['day']}."
    assert writer.check(d, f, (["Victor Wembanyama"], ALL)) == []
    # The same feed again: nothing new. Someone off the report must stay off for two checks.
    assert detect_live.status_updates(games(), fd, snap2, ROSTERS, c, config.DEFAULTS, later)[0] == []
    gone = dict(changed, MEM=[])
    for minutes, expect in ((20, []), (30, ["removed"])):
        fd2 = feeds(gone)
        fd2["injuries_at"] = NOW + timedelta(minutes=minutes)
        ev, snap2 = detect_live.status_updates(games(), fd2, snap2, ROSTERS, c, config.DEFAULTS, NOW + timedelta(minutes=minutes))
        assert [e["facts"]["change"] for e in ev] == expect
    assert writer.template_write(ev[0]["facts"], "k")["caption"] == f"Cam Spencer (back) is off the injury report {ev[0]['facts']['day']}."


# ---------------------------------------------------------
# Lineups, tournaments, standings, records
# ---------------------------------------------------------

def lineup_game(status, names):
    return {"game_date": "x", "teams": [{"team_abbr": "HOU", "status": status, "players": [{"name": n, "role": "starter"} for n in names]},
                                        {"team_abbr": "PHX", "status": "expected", "players": []}]}


def test_only_confirmed_lineups_are_posted():
    five = ["Fred VanVleet", "Amen Thompson", "Kevin Durant", "Jabari Smith Jr.", "Alperen Sengun"]
    fd = feeds({})
    fd["lineups"] = [lineup_game("confirmed", five)]
    ev = detect_live.lineup_alerts(games(), fd, ROSTERS, ctx(), config.DEFAULTS, NOW)
    assert len(ev) == 1 and ev[0]["facts"]["verified"] is True                # PHX is only "expected": skipped
    d = writer.template_write(ev[0]["facts"], "k")
    assert d["caption"] == f"Lineup alert: Rockets will start VanVleet, Thompson, Durant, Smith Jr., Sengun on {ev[0]['facts']['day']}."
    assert writer.check(d, ev[0]["facts"], (five, ALL)) == []
    fd["lineups"] = [lineup_game("expected", five)]
    assert detect_live.lineup_alerts(games(), fd, ROSTERS, ctx(), config.DEFAULTS, NOW) == []
    fd["lineups"] = [lineup_game("confirmed", five[:4] + ["Not On Roster"])]
    assert detect_live.lineup_alerts(games(), fd, ROSTERS, ctx(), config.DEFAULTS, NOW)[0]["facts"]["verified"] is False


def test_tournament_updates():
    sf = [{"id": "c1", "scheduled_start": iso(NOW + timedelta(days=2)), "status_state": "pre", "visitor_abbreviation": "BOS",
           "home_abbreviation": "ATL", "special": {"kind": "nba_cup", "label": "NBA Cup · Semifinal"}},
          {"id": "c2", "scheduled_start": iso(NOW + timedelta(days=2)), "status_state": "pre", "visitor_abbreviation": "SAS",
           "home_abbreviation": "MEM", "special": {"kind": "nba_cup", "label": "NBA Cup · Semifinal"}}]
    qf = {"id": "q1", "scheduled_start": iso(NOW - timedelta(hours=3)), "status_state": "final", "visitor_abbreviation": "SAS",
          "home_abbreviation": "HOU", "special": {"kind": "nba_cup", "label": "NBA Cup · Quarterfinal"}}
    b = box(game_id="q1", home=("HOU", 104), away=("SAS", 112))
    ev = detect_live.tournament_events(sf + [qf], [b], ctx(), config.DEFAULTS, NOW)
    by = {e["facts"]["sub"]: e["facts"] for e in ev}
    year = by["cup_set"]["year"]
    assert writer.template_write(by["cup_result"], "k")["caption"] == f"The Spurs beat the Rockets 112-104 to advance to the {year} NBA Cup Semifinals."
    s = writer.template_write(by["cup_set"], "k")
    assert s["caption"] == f"The {year} NBA Cup Semifinals are set:\n\nCeltics @ Hawks\nSpurs @ Grizzlies"
    for f in by.values():
        assert writer.check(writer.template_write(f, "k"), f, ([], ALL)) == []
    po = {"id": "p1", "scheduled_start": iso(NOW), "status_state": "final", "visitor_abbreviation": "BOS", "home_abbreviation": "ATL",
          "special": {"kind": "playoffs", "label": "Playoffs - Round 2, Game 3"}}
    f = detect_live.tournament_events([po], [box(game_id="p1", home=("ATL", 99), away=("BOS", 120))], ctx(), config.DEFAULTS, NOW)[0]["facts"]
    assert writer.template_write(f, "k")["caption"] == "The Celtics beat the Hawks 120-99 in Game 3 of Round 2."


def test_new_top_seed_and_surprising_stretch():
    def st(rows):
        return [{"team": {"abbreviation": a}, "conference": "Western", "conference_rank": r, "wins": w, "losses": l} for a, r, w, l in rows]
    ev, snap = detect_live.standings_events(st([("PHX", 1, 18, 7), ("HOU", 2, 18, 7)]), {}, ctx(), config.DEFAULTS, NOW)
    assert ev == []
    ev, _ = detect_live.standings_events(st([("HOU", 1, 19, 7), ("PHX", 2, 18, 8)]), snap, ctx(), config.DEFAULTS, NOW)
    f = ev[0]["facts"]
    d = writer.template_write(f, "k")
    assert d["caption"] == "The Houston Rockets have moved to the top of the Western Conference as the No. 1 seed (19-7)."
    assert writer.check(d, f, ([], ALL)) == []
    results = ["W"] * 14 + ["L"] * 4 + ["W"] + ["L"] * 4                       # 15-4 start, then 1-8
    sched = [{"id": f"s{i}", "result": r} for i, r in enumerate(results[:-1])] + [{"id": "401", "result": results[-1]}]
    b = box(game_id="401", home=("BOS", 99), away=("ATL", 110))
    ev = detect_live.record_events([b], ctx(sched={"BOS": sched}), config.DEFAULTS)
    f = ev[0]["facts"]
    d = writer.template_write(f, "k")
    assert d["caption"].startswith(f"The Boston Celtics are {f['wins']}-{f['losses']} in their last {f['last_n']} games.")
    assert f["wins"] <= 2 and writer.check(d, f, ([], ALL)) == []


# ---------------------------------------------------------
# Auto-publishing
# ---------------------------------------------------------

class FakeX:
    def __init__(self, monkeypatch):
        self.posts = []
        monkeypatch.setattr(xclient, "mode", lambda db=None: "oauth2")
        monkeypatch.setenv("X_ACCOUNT_HANDLE", "bluffsportsapp")
        monkeypatch.setattr(xclient, "create_post", self.create)

    def create(self, db, text, reply_to=None, **extra):
        self.posts.append({"text": text, "reply_to": reply_to, "extra": extra})
        return str(9100 + len(self.posts))


def run_scan(db, rows, at, gs=None, ctx_=None):
    fd = feeds(rows)
    fd["injuries_at"] = at
    events = detect_live.scan(db, gs or games(), [], ctx_ or ctx(avg=AVG), config.load(db), rosters=ROSTERS, feeds=fd, standings=[], now=at)
    detect.record(db, events, config.load(db))
    db.commit()
    service.draft_pending(db)
    db.commit()


def test_reports_and_status_updates_publish_themselves_as_independent_posts(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    with db_module.SessionLocal() as db:
        run_scan(db, BASE, NOW)
        reports = db.scalars(select(Story).where(Story.kind == "matchup_injury_report").order_by(Story.id)).all()
        assert [r.status for r in reports] == ["published", "published"] and len(x.posts) == 2
        assert all(r.approved_by == "auto" for r in reports) and all(p["reply_to"] is None for p in x.posts)
        # A scan later the same feed again: no new posts. Then Wembanyama is downgraded.
        run_scan(db, BASE, NOW)
        assert len(x.posts) == 2
        run_scan(db, dict(BASE, SAS=[espn_row("41", "Victor Wembanyama", "Doubtful", "Calf")]), NOW + timedelta(minutes=10))
        upd = db.scalars(select(Story).where(Story.kind == "player_status")).one()
        assert upd.status == "published" and upd.follow_up_of is None and upd.x_post_id
        assert x.posts[-1] == {"text": upd.caption, "reply_to": None, "extra": {}}           # no reply, no quote, no thread
        assert upd.caption.startswith("Victor Wembanyama (calf) downgraded to doubtful") and "\n" not in upd.caption
        assert len(x.posts) == 3                                                # the full report wasn't posted again
        assert db.scalar(select(StoryPublish).where(StoryPublish.story_id == upd.id)).user_id == "auto"


def test_auto_publish_respects_settings_and_never_publishes_unverified_data(db_url, monkeypatch, client, outbox):  # noqa: F811
    x = FakeX(monkeypatch)
    boss = user(TestClient(client.app), outbox, "Admin")
    with db_module.SessionLocal() as db:
        run_scan(db, BASE, NOW, gs=[games()[0]])
        stale_at = NOW + timedelta(minutes=1)
    # Stale data: drafted, flagged, not posted.
    with db_module.SessionLocal() as db:
        fd = feeds(BASE, age_min=90)
        events = detect_live.matchup_reports([games()[1]], fd, ROSTERS, ctx(avg=AVG), config.load(db), stale_at)
        detect.record(db, events, config.load(db))
        db.commit()
        service.draft_pending(db)
        db.commit()
        stale = db.scalars(select(Story).where(Story.kind == "matchup_injury_report", Story.status == "draft")).one()
        assert any("Not published automatically" in f["text"] and "minutes old" in f["text"] for f in json.loads(stale.review_json))
    assert len(x.posts) == 1
    # Settings: categories listed with their mode; turning one off keeps new posts in the approval queue.
    ov = client.get("/api/studio/overview", headers=boss).json()
    cats = {c["key"]: c for c in ov["categories"]}
    assert cats["injury_reports"]["auto"] and cats["lineups"]["auto"] and cats["player_status"]["auto"] and cats["tournament"]["auto"]
    assert not cats["performances"]["auto"] and cats["news"]["locked"] and not cats["news"]["auto"]
    r = client.put("/api/studio/config", json={"auto_publish": {"player_status": False}}, headers=boss)
    assert r.status_code == 200 and r.json()["config"]["auto_publish"]["player_status"] is False and r.json()["config"]["auto_publish"]["lineups"] is True
    assert client.get("/api/studio/overview", headers=boss).json()["config"]["auto_publish"]["player_status"] is False   # persisted
    with db_module.SessionLocal() as db:
        run_scan(db, dict(BASE, HOU=[espn_row("16", "Steven Adams", "Doubtful", "Ankle")]), NOW + timedelta(minutes=10), gs=[games()[0]],
                 ctx_=ctx(avg=AVG))
        upd = db.scalars(select(Story).where(Story.kind == "player_status")).one()
        assert upd.status == "draft" and upd.approved_by is None and json.loads(upd.review_json) == []      # normal workflow
    assert len(x.posts) == 1
    # The manual path still works for it.
    assert client.post(f"/api/studio/stories/{upd.id}/decision", json={"action": "approve"}, headers=boss).status_code == 200
    assert client.post(f"/api/studio/stories/{upd.id}/publish", json={}, headers=boss).status_code == 200
    assert len(x.posts) == 2 and x.posts[-1]["reply_to"] is None             # its own post, even though the report is out


def test_game_stories_stay_manual_by_default(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    from tests.test_sportsroom import LUKA
    with db_module.SessionLocal() as db:
        detect.record(db, detect.detect([box(players={"LAL": [LUKA]})], ctx(), config.DEFAULTS, {}), config.DEFAULTS)
        db.commit()
        service.draft_pending(db)
        db.commit()
        s = db.scalars(select(Story)).one()
        assert s.status == "draft" and not x.posts and json.loads(s.review_json) == []


def test_status_update_is_standalone_when_the_report_never_went_out(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    with db_module.SessionLocal() as db:
        config.save(db, {"auto_publish": {"injury_reports": False}})
        db.commit()
        run_scan(db, BASE, NOW)
        assert {s.status for s in db.scalars(select(Story).where(Story.kind == "matchup_injury_report"))} == {"draft"}
        run_scan(db, dict(BASE, SAS=[espn_row("41", "Victor Wembanyama", "Out", "Calf")]), NOW + timedelta(minutes=10))
        upd = db.scalars(select(Story).where(Story.kind == "player_status")).one()
        assert upd.status == "published" and upd.follow_up_of is None
        assert x.posts == [{"text": upd.caption, "reply_to": None, "extra": {}}]   # one short standalone post, no report
        assert writer.x_length(upd.caption) <= writer.CAPTION_MAX


# ---------------------------------------------------------
# No stats threshold; no threads; no repeats
# ---------------------------------------------------------

DEEP = {"HOU": [("11", "Fred VanVleet"), ("17", "Two Way Guy")], "PHX": [("21", "Devin Booker"), ("23", "Rookie Nostats")]}
DEEP_ROSTERS = {a: {"players": [{"id": i, "name": n} for i, n in rows]} for a, rows in DEEP.items()}
DEEP_AVG = {"11": {"pts": 17.0, "gp": 20}, "17": {"pts": 0.0, "gp": 2}, "21": {"pts": 26.0, "gp": 20}}   # 23: no history at all


def test_players_with_low_zero_or_no_stats_are_in_reports_and_updates():
    c = ctx(avg=DEEP_AVG)
    rows = {"HOU": [espn_row("17", "Two Way Guy", "Out", "Hamstring")], "PHX": [espn_row("23", "Rookie Nostats", "Questionable", "Illness")]}
    rep = detect_live.matchup_reports([games()[0]], feeds(rows), DEEP_ROSTERS, c, config.DEFAULTS, NOW)
    assert len(rep) == 1 and rep[0]["facts"]["verified"] is True
    cap = writer.template_write(rep[0]["facts"], "k")["caption"]
    assert "Two Way Guy - Out" in cap and "Rookie Nostats - Questionable" in cap
    _, snap = detect_live.status_updates([games()[0]], feeds(rows), {}, DEEP_ROSTERS, c, config.DEFAULTS, NOW)
    later = NOW + timedelta(minutes=10)
    changed = {"HOU": [espn_row("17", "Two Way Guy", "Questionable", "Hamstring")],          # upgraded
               "PHX": [espn_row("23", "Rookie Nostats", "Out", "Illness"),                     # ruled out
                       espn_row("21", "Devin Booker", "Probable", "Ankle")]}                   # newly listed
    fd = feeds(changed)
    fd["injuries_at"] = later
    ev, snap = detect_live.status_updates([games()[0]], fd, snap, DEEP_ROSTERS, c, config.DEFAULTS, later)
    got = {e["facts"]["player"]["name"]: e["facts"]["change"] for e in ev}
    assert got == {"Two Way Guy": "upgraded", "Rookie Nostats": "downgraded", "Devin Booker": "listed"}
    assert all(e["facts"]["verified"] for e in ev)
    for e in ev:
        d = writer.template_write(e["facts"], "k")
        assert "\n" not in d["caption"] and writer.x_length(d["caption"]) <= writer.CAPTION_MAX
        assert writer.check(d, e["facts"], ([n for _, n in DEEP["HOU"] + DEEP["PHX"]], ALL)) == []
    # Becomes available: gone for two checks in a row -> one "off the report" update.
    for minutes, expect in ((20, []), (30, ["removed"])):
        fd2 = feeds({"HOU": changed["HOU"], "PHX": changed["PHX"][1:]})
        fd2["injuries_at"] = NOW + timedelta(minutes=minutes)
        ev, snap = detect_live.status_updates([games()[0]], fd2, snap, DEEP_ROSTERS, c, config.DEFAULTS, NOW + timedelta(minutes=minutes))
        assert [e["facts"]["change"] for e in ev] == expect
    # Still verified against the roster: a name that isn't on the team stays unverified (manual review).
    stray = {"HOU": [espn_row("88", "Not On Team", "Out")], "PHX": []}
    assert detect_live.matchup_reports([games()[0]], feeds(stray), DEEP_ROSTERS, c, config.DEFAULTS, NOW)[0]["facts"]["verified"] is False


def test_low_stat_updates_publish_once_across_repeated_refreshes(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    import tests.test_sportsroom_live as me
    monkeypatch.setattr(me, "ROSTERS", DEEP_ROSTERS)
    rows = {"HOU": [espn_row("17", "Two Way Guy", "Out", "Hamstring")], "PHX": [espn_row("23", "Rookie Nostats", "Questionable", "Illness")]}
    c = ctx(avg=DEEP_AVG)
    with db_module.SessionLocal() as db:
        run_scan(db, rows, NOW, gs=[games()[0]], ctx_=c)
        assert len(x.posts) == 1                                                # the HOU @ PHX report
        later = dict(rows, PHX=[espn_row("23", "Rookie Nostats", "Out", "Illness")])
        for minutes in (10, 10, 15, 20, 25):                                    # same change seen on many refreshes
            run_scan(db, later, NOW + timedelta(minutes=minutes), gs=[games()[0]], ctx_=c)
        ups = db.scalars(select(Story).where(Story.kind == "player_status")).all()
        assert len(ups) == 1 and ups[0].status == "published" and len(x.posts) == 2
        assert x.posts[-1]["reply_to"] is None and x.posts[-1]["text"].startswith("Rookie Nostats (illness) downgraded to out")


def test_reply_mechanic_is_gone(db_url, monkeypatch, client, outbox):  # noqa: F811
    """No reply setting; a status-update draft made before this change (still linked to a report) posts on its own,
    and can't be switched back to a reply. Other follow-ups (news) still thread as before."""
    x = FakeX(monkeypatch)
    boss = user(TestClient(client.app), outbox, "Admin")
    assert "reply_to_report" not in config.DEFAULTS["player_status"] and "min_ppg" not in config.DEFAULTS["player_status"]
    with db_module.SessionLocal() as db:
        config.save(db, {"auto_publish": {"player_status": False}, "player_status": {"reply_to_report": True, "min_ppg": 8}})
        db.commit()
        assert config.load(db)["player_status"] == {"enabled": True}            # old keys don't come back
        run_scan(db, BASE, NOW, gs=[games()[0]])
        report = db.scalars(select(Story).where(Story.kind == "matchup_injury_report")).one()
        run_scan(db, dict(BASE, HOU=[espn_row("16", "Steven Adams", "Doubtful", "Ankle")]), NOW + timedelta(minutes=10), gs=[games()[0]])
        upd = db.scalars(select(Story).where(Story.kind == "player_status")).one()
        upd.follow_up_of, upd.x_thread_mode = report.id, "reply"               # as an older draft would have been
        db.commit()
        uid = upd.id
    assert client.post(f"/api/studio/stories/{uid}/thread", json={"mode": "reply"}, headers=boss).status_code == 409
    assert client.post(f"/api/studio/stories/{uid}/decision", json={"action": "approve"}, headers=boss).status_code == 200
    assert client.post(f"/api/studio/stories/{uid}/publish", json={}, headers=boss).status_code == 200
    assert x.posts[-1]["reply_to"] is None and len(x.posts) == 2


def test_late_events_expire_instead_of_posting(db_url, monkeypatch):
    db_module.init_db(db_url)
    x = FakeX(monkeypatch)
    with db_module.SessionLocal() as db:
        past = NOW - timedelta(minutes=1)
        ev = detect_live.matchup_reports(games(NOW + timedelta(minutes=30)), feeds(BASE), ROSTERS, ctx(avg=AVG), config.DEFAULTS, NOW)
        for e in ev:
            e["facts"]["valid_until"] = past.isoformat() + "Z"                  # the game started before drafting
        detect.record(db, ev, config.load(db))
        db.commit()
        assert service.draft_pending(db) == 0
        db.commit()
        assert db.scalars(select(Story)).all() == [] and not x.posts
