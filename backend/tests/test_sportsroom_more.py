"""New Sportsroom story types (text-only posts), the reference posting style, and news sources.

Scenarios: a milestone (triple-double with team-highs and a season count), a multi-game recap,
injury + stats, the daily injury report, a return, a trade, a meaningful Shams post, a promotional
Shams post (filtered), a duplicate post and a repeated event, and verified-only quotes.
"""

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
from models import NewsItem, NewsSource, Story, StoryEvent, utcnow
from sportsroom import config, detect, detect_more, news, service, writer
from tests.test_groups import user
from tests.test_sportsroom import TEAMS, app, box, client, ctx, line  # noqa: F401  (fixtures)

TEAMS.update({"POR": {"abbr": "POR", "name": "Portland Trail Blazers", "short": "Trail Blazers", "color": "e03a3e", "alt_color": "000000"},
              "MEM": {"abbr": "MEM", "name": "Memphis Grizzlies", "short": "Grizzlies", "color": "5d76a9", "alt_color": "12173f"},
              "SAS": {"abbr": "SAS", "name": "San Antonio Spurs", "short": "Spurs", "color": "c4ced4", "alt_color": "000000"}})

JA = {"id": "4279888", "name": "Ja Morant", "jersey": "8", "position": "G", "line": line(41, 6, 12, 1, 0, 15, 27)}


def draft_game(db, players, game=("POR", 128), opp=("LAL", 120), game_id="5001", c=None):
    b = box(game_id=game_id, home=game, away=opp, players={game[0]: players})
    events = detect.detect([b], c or ctx(), config.DEFAULTS, {})
    detect.record(db, events, config.DEFAULTS)
    db.commit()
    service.draft_pending(db)
    db.commit()
    return db.scalars(select(Story).order_by(Story.id.desc())).first()


# ---------------------------------------------------------
# Milestones: context only when the data backs it
# ---------------------------------------------------------

def tdlog(n_triples, tonight="5001", gp=20):
    """A season game log: tonight first, n_triples triple-doubles in all (tonight included)."""
    games = []
    for i in range(gp):
        td = i < n_triples
        games.append({"event_id": tonight if i == 0 else f"48{i:02d}", "date": f"2026-11-{28 - i % 27:02d}T01:00Z", "opponent": "LAL",
                      "at_vs": "vs", "result": "W", "stats": {"pts": 22, "reb": 11 if td else 5, "ast": 10 if td else 6, "fgm": 8, "fga": 17}})
    return games, gp


def test_milestone_post_states_team_highs_and_season_count_from_data(db_url):
    db_module.init_db(db_url)
    td = {"id": "4279888", "name": "Ja Morant", "jersey": "8", "position": "G", "line": line(31, 11, 12, 2, 0, 12, 22)}
    mate = {"id": "77", "name": "Bench Guy", "jersey": "5", "position": "F", "line": line(14, 11, 3, 0, 1, 6, 11)}
    c = ctx(avg={"4279888": {"pts": 24.1, "reb": 5, "ast": 8, "gp": 20}}, logs={"4279888": tdlog(3)})
    b = box(game_id="5001", home=("MEM", 102), away=("POR", 88), players={"MEM": [td, mate]})
    ev = next(e for e in detect.detect([b], c, config.DEFAULTS, {}) if e["kind"] == "triple_double")
    f = ev["facts"]
    assert f["team_highs"] == {"pts": "team-high", "reb": "T-team-high", "ast": "team-high", "stl": "team-high"}
    assert f["season_counts"] == {"triple_doubles": 3}
    draft = writer.template_write({**f, "date_label": "Dec 5"}, "k")
    lines = draft["caption"].split("\n")
    assert lines[0] in ("Ja Morant in Grizzlies 102-88 win vs. the Trail Blazers:", "Ja Morant vs. the Trail Blazers:")
    assert "31 PTS (team-high)" in lines and "12 AST (team-high)" in lines and "12-22 FG" in lines
    assert "3rd triple-double this season." in lines and draft["hashtags"] == []
    assert writer.check(draft, f, ([], list(TEAMS.values()))) == []
    # Log not up to date (tonight missing) -> no count is claimed, and a draft inventing one fails the check.
    stale = ctx(avg={"4279888": {"pts": 24.1, "gp": 20}}, logs={"4279888": tdlog(3, tonight="4999")})
    f2 = next(e for e in detect.detect([b], stale, config.DEFAULTS, {}) if e["kind"] == "triple_double")["facts"]
    assert f2["season_counts"] is None and "this season" not in writer.template_write(f2, "k")["caption"]
    bad = {**writer.template_write(f2, "k")}
    bad["caption"] += "\n\n4th triple-double this season."
    assert any("number 4" in p for p in writer.check(bad, f2, ([], [])))


def test_quotes_must_be_word_for_word_from_the_report():
    facts = {"kind": "news_other", "stage": None, "source": {"handle": "ShamsCharania", "reporter": "Shams Charania"},
             "credit_format": "Per @{handle}", "team": TEAMS["MEM"],
             "source_text": 'Grizzlies coach on the win: "The moment does not faze us." Memphis plays San Antonio on Tuesday.'}
    ok = {"headline": "Grizzlies coach on the moment", "description": "The Grizzlies coach spoke after the win.",
          "caption": 'Grizzlies coach on the win:\n\n"The moment does not faze us."\n\nPer @ShamsCharania', "hashtags": []}
    assert writer.check(ok, facts, ([], [TEAMS["MEM"]])) == []
    made_up = {**ok, "caption": 'Grizzlies coach on the win:\n\n"We fear nobody."\n\nPer @ShamsCharania'}
    assert any("quote" in p for p in writer.check(made_up, facts, ([], [TEAMS["MEM"]])))
    emoji = {**ok, "caption": ok["caption"].replace("win:", "win \U0001F525:")}
    assert any("emoji" in p for p in writer.check(emoji, facts, ([], [TEAMS["MEM"]])))


def test_daily_injury_report_lists_every_team_on_the_slate():
    c = ctx(avg={"1": {"pts": 22.0}, "2": {"pts": 4.0}, "3": {"pts": 15.5}})
    now = datetime(2026, 12, 6, 20, 30)                                       # 3:30 PM Eastern, 3.5 hours before tip
    games = [{"id": "g1", "scheduled_start": "2026-12-07T00:00:00Z", "visitor_abbreviation": "POR", "home_abbreviation": "MEM"},
             {"id": "g2", "scheduled_start": "2026-12-07T01:00:00Z", "visitor_abbreviation": "LAL", "home_abbreviation": "SAS"}]
    rosters = {"MEM": {"players": [rp(pid="1", name="Ja Morant", status="Out", detail="Knee"), rp(pid="2", name="Bench Guy", status="Questionable")]},
               "POR": {"players": [rp(pid="3", name="Deni Avdija", status="Questionable")]},
               "LAL": {"players": [rp(pid="9", name="Healthy Guy")]}, "SAS": {"players": []}}
    early = detect_more.injury_report_event(games, rosters, c, config.DEFAULTS, now=datetime(2026, 12, 6, 14, 0))
    assert early == []                                                         # too early: statuses still moving
    ev = detect_more.injury_report_event(games, rosters, c, config.DEFAULTS, now=now)
    assert len(ev) == 1 and ev[0]["dedupe_key"] == "injury_report:2026-12-06"
    f = ev[0]["facts"]
    draft = writer.template_write(f, "k")
    assert draft["caption"] == ("Injuries 12/6\n\nPOR:\nDeni Avdija - Questionable\n\nMEM:\nJa Morant - Out\nBench Guy - Questionable"
                                "\n\nLAL:\nNone\n\nSAS:\nNone")
    assert writer.check(draft, f, (["Ja Morant", "Bench Guy", "Deni Avdija", "Healthy Guy"], [])) == []
    # Too long for one post: the key players stay and the title says so.
    big = {**f, "teams": [{"abbr": t["abbr"], "players": t["players"] * 12} for t in f["teams"]], "listed": 36}
    short = writer.template_write(big, "k")
    assert short["caption"].startswith("Key injuries 12/6") and writer.x_length(short["caption"]) <= writer.CAPTION_MAX
    assert "Bench Guy" not in short["caption"]                                # 4 PPG: dropped first
    assert writer.x_length(writer.template_write(big, "k", limit=writer.LONG_POST_MAX)["caption"]) > writer.CAPTION_MAX   # X Premium
    # A team's roster missing: no report rather than an incomplete one.
    assert detect_more.injury_report_event(games, {k: v for k, v in rosters.items() if k != "SAS"}, c, config.DEFAULTS, now=now) == []


# ---------------------------------------------------------
# Multi-game recap
# ---------------------------------------------------------

def gamelog(pts_list, tonight="5001"):
    games = []
    for i, pts in enumerate(pts_list):
        games.append({"event_id": tonight if i == 0 else f"49{i}", "date": f"2026-12-0{6 - i}T01:00Z", "opponent": "LAL" if i % 2 == 0 else "DEN",
                      "at_vs": "vs" if i % 2 == 0 else "@", "result": "W",
                      "stats": {"pts": pts, "reb": 4, "ast": 4, "fgm": 11, "fga": 19}})
    return games


def test_multi_game_recap_only_when_noteworthy_and_once_a_week(db_url):
    db_module.init_db(db_url)
    harper = {"id": "555", "name": "Dylan Harper", "jersey": "2", "position": "G", "line": line(31, 4, 4, 0, 0, 11, 19)}
    hot = ctx(avg={"555": {"pts": 17.0, "reb": 4, "ast": 4, "gp": 20}}, logs={"555": (gamelog([31, 31, 21, 14, 20, 31]), 20)})
    b = box(game_id="5001", home=("SAS", 120), away=("LAL", 110), players={"SAS": [harper]})
    events = detect_more.stretch_events([b], hot, config.DEFAULTS)
    assert len(events) == 1
    f = events[0]["facts"]
    assert f["n"] == 6 and f["averages"]["pts"] == 24.7 and f["thirty_run"] == 2 and len(f["games"]) == 6
    draft = writer.template_write(f, "k")
    assert writer.check(draft, f, ([], [])) == []
    assert draft["caption"].startswith("Dylan Harper over his last 6 games:")
    assert draft["caption"].split("\n")[2] == "31 PTS, 4 REB, 4 AST vs. LAL" and draft["hashtags"] == []
    # Not noteworthy: an ordinary run.
    calm = ctx(avg={"555": {"pts": 17.0, "reb": 4, "ast": 4, "gp": 20}}, logs={"555": (gamelog([21, 18, 15, 17, 16, 19]), 20)})
    b2 = box(game_id="5001", home=("SAS", 120), away=("LAL", 110), players={"SAS": [{**harper, "line": line(21)}]})
    assert detect_more.stretch_events([b2], calm, config.DEFAULTS) == []
    # Log not updated with tonight's game yet: no recap built on stale numbers.
    stale = ctx(avg={"555": {"pts": 17.0, "gp": 20}}, logs={"555": (gamelog([31, 31, 21, 14, 20, 31], tonight="4999"), 20)})
    assert detect_more.stretch_events([b], stale, config.DEFAULTS) == []
    # Cooldown: a recap for him this week blocks another.
    assert detect_more.stretch_events([b], hot, config.DEFAULTS, lambda pid: True) == []


# ---------------------------------------------------------
# Injury, return, roster move (from roster snapshots)
# ---------------------------------------------------------

def rosters(**teams):
    return {abbr: {"players": players} for abbr, players in teams.items()}


def rp(pid="4279888", name="Ja Morant", jersey="8", status=None, detail=None, date="2026-12-05"):
    return {"id": pid, "name": name, "jersey": jersey, "position": "G",
            "injury": {"status": status, "date": date, "detail": detail} if status else None}


AVG = {"4279888": {"pts": 24.1, "reb": 5, "ast": 8, "gp": 20}}


def test_first_snapshot_never_floods_and_injury_with_game_line():
    c = ctx(avg=AVG)
    cfg = config.DEFAULTS
    events, snap = detect_more.roster_events(rosters(POR=[rp()]), {}, [], c, cfg)
    assert events == [] and snap["4279888"]["team"] == "POR"
    b = box(game_id="5002", home=("POR", 101), away=("LAL", 99), players={"POR": [{**JA, "line": line(24, 3, 6)}]})
    events, snap = detect_more.roster_events(rosters(POR=[rp(status="Out", detail="Knee")]), snap, [b], c, cfg)
    assert [e["kind"] for e in events] == ["injury"]
    f = events[0]["facts"]
    assert f["status"] == "Out" and f["detail"] == "Knee" and f["last_game"]["line"]["pts"] == 24
    draft = writer.template_write(f, "k")
    assert writer.check(draft, f, ([], [])) == []
    assert "knee" in draft["description"].lower() and "24 points" in draft["description"]
    # Nothing invented: a draft that adds a diagnosis or a timeline fails the check.
    bad = {**draft, "description": draft["description"] + " He has a torn ligament and will miss 6 weeks."}
    assert any("injury" in p or "number" in p for p in writer.check(bad, f, ([], [])))
    # Still out the next scan: no second story.
    again, snap = detect_more.roster_events(rosters(POR=[rp(status="Out", detail="Knee")]), snap, [], c, cfg)
    assert again == []


def test_return_is_confirmed_only_when_he_plays():
    c = ctx(avg=AVG)
    cfg = config.DEFAULTS
    snap = {"4279888": {"team": "POR", "jersey": "8", "status": "Out", "since": "2026-11-20", "detail": "Knee"}}
    counter = lambda abbr, since, game_id: 7   # noqa: E731
    # Off the report, hasn't played yet: an "expected" update, worded as only that.
    events, snap2 = detect_more.roster_events(rosters(POR=[rp()]), snap, [], c, cfg, missed_counter=counter)
    assert [(e["kind"], e["facts"]["stage"]) for e in events] == [("return", "expected")]
    d = writer.template_write(events[0]["facts"], "k")
    assert "no longer on the" in d["caption"] and "will play" not in d["caption"].lower()
    # He plays: confirmed return with the games he missed and his line.
    b = box(game_id="5003", home=("POR", 110), away=("LAL", 100), players={"POR": [{**JA, "line": line(22, 4, 7)}]})
    events, _ = detect_more.roster_events(rosters(POR=[rp()]), snap2, [b], c, cfg, missed_counter=counter)
    ret = [e for e in events if e["kind"] == "return"]
    assert len(ret) == 1 and ret[0]["facts"]["stage"] == "confirmed" and ret[0]["facts"]["missed_games"] == 7
    d = writer.template_write(ret[0]["facts"], "k")
    assert writer.check(d, ret[0]["facts"], ([], [])) == [] and "after missing 7 games" in d["description"]
    assert d["caption"].startswith("Ja Morant returned after missing 7 games in the Trail Blazers 110-100 win vs. the Lakers:")


def test_roster_move_needs_both_rosters_and_words_stay_modest():
    c = ctx(avg=AVG)
    cfg = config.DEFAULTS
    snap = {"4279888": {"team": "MEM", "jersey": "12", "status": None}}
    # On Portland's roster but Memphis's roster isn't refreshed: not confirmed yet.
    events, _ = detect_more.roster_events(rosters(POR=[rp()]), snap, [], c, cfg)
    assert events == []
    events, snap2 = detect_more.roster_events(rosters(POR=[rp()], MEM=[rp(pid="1", name="Someone Else")]), snap, [], c, cfg)
    move = [e for e in events if e["kind"] == "roster_move"][0]
    f = move["facts"]
    assert f["from_team"]["abbr"] == "MEM" and f["to_team"]["abbr"] == "POR" and f["jersey_changed"] is True
    d = writer.template_write(f, "k")
    assert writer.check(d, f, ([], [])) == []
    assert "traded" not in (d["headline"] + d["caption"]).lower()          # the rosters don't say how he moved
    assert d["caption"].startswith("Ja Morant is now on the Trail Blazers roster, moving from the Grizzlies.")


# ---------------------------------------------------------
# News sources (Shams)
# ---------------------------------------------------------

DIRECTORY = news.Directory(
    players=[{"id": "4279888", "name": "Ja Morant", "team": "POR", "jersey": "8"},
             {"id": "3", "name": "Kyrie Irving", "team": "DAL", "jersey": "11"},
             {"id": "9", "name": "Bench Guy", "team": "SAS", "jersey": "40"}],
    teams=[dict(t) for t in TEAMS.values()] + [{"abbr": "DAL", "name": "Dallas Mavericks", "short": "Mavericks"}],
    ppg=lambda pid: {"4279888": 24.1, "3": 23.4, "9": 2.1}.get(pid))

TRADE = "Sources: The Memphis Grizzlies are trading Ja Morant to the Portland Trail Blazers for a package of players and picks."
PROMO = "Join me on @NBAonPrime tonight as we break down Ja Morant's first game with Portland. Tune in at 7:30 ET."
RUMOR = "Several teams are monitoring Ja Morant's availability and could look to engage Memphis before the deadline."
INJ = "Sources: Mavericks star Kyrie Irving has been diagnosed with a left knee sprain and will miss at least two weeks."
INJ2 = "Update: Kyrie Irving is now expected to return Friday vs. Portland, sources say."


def test_classifier_keeps_news_and_drops_promo_and_rumors():
    assert news.classify(TRADE)[:2] == ("transaction", "agreed")
    assert news.classify(PROMO)[0] == "promo"
    assert news.classify(RUMOR)[0] == "speculation"
    assert news.classify(INJ)[0] == "injury"
    assert news.classify(INJ2)[:2] == ("return", "expected")
    assert news.classify("Great win tonight.")[0] == "commentary"
    assert news.classify("The Spurs and Dylan Harper are finalizing a trade sending him to Utah.")[1] == "finalizing"
    assert news.classify("This is the giveaway post for the new season.", ["giveaway"])[0] == "promo"
    ents = news.extract(TRADE, DIRECTORY)
    assert ents["players"][0]["name"] == "Ja Morant" and ents["to_team"]["abbr"] == "POR"


def news_source(db, enabled=True):
    news.ensure_default_sources(db)
    s = db.scalar(select(NewsSource).where(NewsSource.handle == "ShamsCharania"))
    s.enabled, s.since_id = enabled, "100"
    db.commit()
    return s


def post(pid, text):
    return {"id": str(pid), "text": text, "created_at": "2026-12-05T20:00:00.000Z", "url": f"https://x.com/ShamsCharania/status/{pid}"}


def cfg_news():
    cfg = json.loads(json.dumps(config.DEFAULTS))
    cfg["news"]["enabled"] = True
    return cfg


def test_shams_pipeline_filters_drafts_credits_and_dedupes(db_url, monkeypatch):
    db_module.init_db(db_url)
    monkeypatch.setattr(writer, "_known_names", lambda: ([p["name"] for p in DIRECTORY.players], list(TEAMS.values())))
    cfg = cfg_news()
    with db_module.SessionLocal() as db:
        config.save(db, {"news": {"enabled": True}})
        source = news_source(db)
        feed = [post(101, PROMO), post(102, RUMOR), post(103, TRADE)]
        r = news.poll(db, cfg, fetch=lambda db, h, since, n: [p for p in feed if int(p["id"]) > int(since or 0)], directory=DIRECTORY)
        db.commit()
        assert r == {"read": 3, "queued": 1, "filtered": 2, "errors": []}
        items = {i.external_id: i for i in db.scalars(select(NewsItem)).all()}
        assert items["101"].status == "filtered" and "romotion" in items["101"].reason
        assert items["102"].status == "filtered" and items["102"].category == "speculation"
        assert items["103"].status == "queued" and items["103"].relevance >= 60 and source.since_id == "103"
        assert service.draft_pending(db, cfg) == 1
        db.commit()
        story = db.scalars(select(Story).where(Story.kind == "news_transaction")).one()
        assert story.status == "draft"                                             # never published automatically
        assert story.caption.rstrip().endswith("Per @ShamsCharania")
        assert news.copied_phrase(story.caption + " " + story.description, TRADE) is None
        assert "traded" not in story.caption.lower()                                # "are trading" isn't done yet
        src = json.loads(story.sources_json)[0]
        assert src["url"].endswith("/103") and src["handle"] == "ShamsCharania" and src["published_at"]
        assert db.get(NewsItem, items["103"].id).story_id == story.id
        facts = json.loads(story.facts_json)
        assert facts["to_team"]["abbr"] == "POR" and facts["player"]["name"] == "Ja Morant"
        assert story.poster is None                                                # text only
        payload = service.public_payload(story, full=True)
        assert payload["sources"][0]["url"].endswith("/103") and TRADE not in json.dumps(payload)   # credit + link, not his words
        assert service.quality_problems(story, db) == []

        # The exact same post again: ignored. A second post about the same trade: merged, not a new draft.
        feed.append(post(104, "Sources: Memphis is trading Ja Morant to Portland, with the deal now agreed upon."))
        source.last_polled_at = None
        news.poll(db, cfg, fetch=lambda db, h, since, n: [post(103, TRADE)] + [p for p in feed if int(p["id"]) > int(since or 0)], directory=DIRECTORY)
        db.commit()
        assert db.scalar(select(NewsItem).where(NewsItem.external_id == "104")).status == "merged"
        assert db.scalars(select(Story).where(Story.kind == "news_transaction")).all() == [story]
        assert len(json.loads(story.sources_json)) == 2


def test_a_conflicting_update_blocks_approval_until_reviewed(db_url, monkeypatch, client, outbox):  # noqa: F811
    monkeypatch.setattr(writer, "_known_names", lambda: ([p["name"] for p in DIRECTORY.players], list(TEAMS.values())))
    boss = user(TestClient(client.app), outbox, "Admin")
    cfg = cfg_news()
    with db_module.SessionLocal() as db:
        source = news_source(db)
        news.process(db, source, post(201, INJ), DIRECTORY, cfg)
        service.draft_pending(db, cfg)
        db.commit()
        story = db.scalars(select(Story).where(Story.kind == "news_injury")).one()
        assert "Per @ShamsCharania" in story.caption and "Injury" in story.headline
        news.process(db, source, post(202, INJ2), DIRECTORY, cfg)      # a return, different event key
        db.commit()
        # Same event, changed status: two injury reports where the second changes the status.
        news.process(db, source, post(203, "Sources: Kyrie Irving is now listed as day-to-day with the knee sprain."), DIRECTORY, cfg)
        db.commit()
        sid = story.id
    r = client.get(f"/api/studio/stories/{sid}", headers=boss).json()
    assert any(f["blocking"] for f in r["review"]) and r["source_items"]
    assert client.post(f"/api/studio/stories/{sid}/decision", json={"action": "approve"}, headers=boss).status_code == 422
    idx = next(i for i, f in enumerate(r["review"]) if f["blocking"])
    client.post(f"/api/studio/stories/{sid}/review/{idx}/resolve", headers=boss)
    assert client.post(f"/api/studio/stories/{sid}/decision", json={"action": "approve"}, headers=boss).status_code == 200


def test_ai_news_drafts_that_copy_or_overstate_are_rejected(monkeypatch):
    facts = {"kind": "news_transaction", "stage": "finalizing", "source": {"handle": "ShamsCharania", "reporter": "Shams Charania"},
             "source_text": "The Spurs and Utah are finalizing a trade sending Bench Guy to the Jazz, sources said.",
             "credit_format": "Per @{handle}", "player": {"id": "9", "name": "Bench Guy"}}
    copy = {"headline": "Bench Guy trade", "description": "x", "caption": "The Spurs and Utah are finalizing a trade sending Bench Guy. Per @ShamsCharania",
            "hashtags": []}
    assert any("copies" in p for p in writer.check(copy, facts, ([], [])))
    sure = {"headline": "Bench Guy traded to Utah", "description": "Done deal.", "caption": "Bench Guy has been traded to Utah. Per @ShamsCharania",
            "hashtags": []}
    assert any("traded" in p for p in writer.check(sure, facts, ([], [])))
    nocredit = {"headline": "Bench Guy trade in the works", "description": "Utah is close to landing him.", "caption": "Utah is close to landing Bench Guy.",
                "hashtags": []}
    assert any("credit" in p for p in writer.check(nocredit, facts, ([], [])))
    ok = {"headline": "Bench Guy trade in the works", "description": "Utah is close to landing him from San Antonio.",
          "caption": "Bench Guy is on his way to Utah once the trade is finished.\n\nPer @ShamsCharania", "hashtags": []}
    assert writer.check(ok, facts, ([], [])) == []


def test_polling_respects_the_first_read_and_the_monthly_cap(db_url):
    db_module.init_db(db_url)
    cfg = cfg_news()
    with db_module.SessionLocal() as db:
        source = news_source(db)
        source.since_id = None
        db.commit()
        calls = []

        def fetch(db, handle, since, n):
            calls.append((handle, since, n))
            return [post(300, TRADE)]
        r = news.poll(db, cfg, fetch=fetch, directory=DIRECTORY)
        assert calls == [("ShamsCharania", None, 5)] and r["queued"] == 0             # old posts: recorded, never drafted
        assert db.scalar(select(NewsItem)).status == "skipped" and source.since_id == "300"
        assert news.poll(db, cfg, fetch=fetch, directory=DIRECTORY)["read"] == 0      # not due yet
        source.last_polled_at = utcnow() - timedelta(hours=1)
        source.reads_this_month = cfg["news"]["monthly_read_cap"]
        news.poll(db, cfg, fetch=fetch, directory=DIRECTORY)
        assert len(calls) == 1 and "Paused" in source.last_error
        cfg["news"]["enabled"] = False
        assert news.poll(db, cfg, fetch=fetch)["read"] == 0


def test_news_endpoints_are_admin_only(client, outbox):  # noqa: F811
    boss = user(TestClient(client.app), outbox, "Admin")
    fan = user(TestClient(client.app), outbox, "Fan")
    assert client.get("/api/studio/news", headers=fan).status_code == 403
    r = client.get("/api/studio/news", headers=boss).json()
    assert r["sources"][0]["handle"] == "ShamsCharania" and r["sources"][0]["enabled"] is False and r["reader"] is False
    sid = r["sources"][0]["id"]
    assert client.patch(f"/api/studio/news/sources/{sid}", json={"enabled": True, "poll_minutes": 15}, headers=boss).json()["enabled"]
    assert client.post("/api/studio/news/poll", headers=boss).status_code == 409        # news switched off in settings
    assert client.post("/api/studio/news/sources", json={"handle": "@wojespn", "name": "Adrian Wojnarowski"}, headers=boss).status_code == 201


# Posts written in the style of real reports (Bluff's own wording, not copies).
CURRY = "Sources: Warriors guard Stephen Curry should be back Monday against the Pelicans; he is expected to return after nearly a month out with an abdominal tear."
FIRED = "BREAKING: The Kings have fired head coach Doug Christie after a 2-19 start, sources tell ESPN. Assistant Mike Woodson takes over as interim head coach."
SEARCH = "The Kings plan a broad search for a permanent coach after the season, sources added; Tom Thibodeau is expected to be a strong candidate."
SHOW = "Details for NBA Today on the Kings coaching change and the search that comes next: https://t.co/abc"


def test_coaching_changes_and_returns_are_news_and_tv_spots_are_not(db_url, monkeypatch):
    db_module.init_db(db_url)
    kings = {"abbr": "SAC", "name": "Sacramento Kings", "short": "Kings", "color": "5a2d81", "alt_color": "63727a"}
    gsw = {"abbr": "GSW", "name": "Golden State Warriors", "short": "Warriors", "color": "1d428a", "alt_color": "ffc72c"}
    d = news.Directory(players=DIRECTORY.players + [{"id": "77", "name": "Stephen Curry", "team": "GSW", "jersey": "30"}],
                       teams=DIRECTORY.teams + [kings, gsw], ppg=lambda pid: {"77": 26.0}.get(pid))
    assert news.classify(CURRY)[:2] == ("return", "expected")
    assert news.classify(FIRED)[0] == "coaching" and news.classify(SEARCH)[0] == "coaching"
    assert news.classify(SHOW)[0] == "promo"
    monkeypatch.setattr(writer, "_known_names", lambda: ([p["name"] for p in d.players], [kings, gsw]))
    cfg = cfg_news()
    with db_module.SessionLocal() as db:
        source = news_source(db)
        results = [news.process(db, source, post(400 + i, text), d, cfg) for i, text in enumerate([CURRY, FIRED, SHOW, SEARCH])]
        assert [r.status for r in results] == ["queued", "queued", "filtered", "merged"]
        service.draft_pending(db, cfg)
        db.commit()
        coach = db.scalars(select(Story).where(Story.kind == "news_coaching")).one()
        assert "fired" in coach.caption.lower() and coach.caption.rstrip().endswith("Per @ShamsCharania")
        # The follow-up (candidate report) joined the same story for the admin, without blocking it.
        assert len(json.loads(coach.sources_json)) == 2
        assert "Thibodeau" in json.loads(coach.facts_json)["source_text"]
        assert not any(f["blocking"] for f in json.loads(coach.review_json))
        curry = db.scalars(select(Story).where(Story.kind == "news_return")).one()
        assert "Stephen Curry" in curry.headline and "will return" not in curry.caption.lower()


REPOST = "Sources: Kings fire head coach Doug Christie after the 2-19 start - via @ESPN App https://t.co/xyz"


def test_follow_up_to_a_published_story_threads_under_it(db_url, monkeypatch):
    db_module.init_db(db_url)
    kings = {"abbr": "SAC", "name": "Sacramento Kings", "short": "Kings", "color": "5a2d81", "alt_color": "63727a"}
    d = news.Directory(players=DIRECTORY.players, teams=DIRECTORY.teams + [kings], ppg=lambda pid: None)
    monkeypatch.setattr(writer, "_known_names", lambda: ([p["name"] for p in d.players], [kings]))
    from sportsroom import xclient
    sent = []
    monkeypatch.setattr(xclient, "mode", lambda db=None: "oauth2")
    monkeypatch.setattr(xclient, "create_post", lambda db, text, reply_to=None: sent.append((text, reply_to)) or str(9000 + len(sent)))
    admin = type("U", (), {"id": "admin"})()
    cfg = cfg_news()
    with db_module.SessionLocal() as db:
        source = news_source(db)
        news.process(db, source, post(500, FIRED), d, cfg)
        service.draft_pending(db, cfg)
        first = db.scalars(select(Story).where(Story.kind == "news_coaching")).one()
        first.status = "approved"
        db.commit()
        service.publish(db, first.id, admin)
        assert first.status == "published" and sent[-1][1] is None and first.x_post_id == "9001"
        # A repost of the same news adds nothing: no new draft.
        assert news.process(db, source, post(501, REPOST), d, cfg).status == "merged"
        # New reporting on the same event (the coaching search) becomes a follow-up draft.
        item = news.process(db, source, post(502, SEARCH), d, cfg)
        assert item.status == "queued"
        service.draft_pending(db, cfg)
        db.commit()
        follow = db.scalars(select(Story).where(Story.follow_up_of == first.id)).one()
        assert follow.headline.startswith("Update:") and follow.caption.rstrip().endswith("Per @ShamsCharania")
        assert follow.status == "draft" and follow.x_thread_mode == "reply"
        info = service.admin_payload(db, follow)["follow_up"]
        assert info["id"] == first.id and info["x_post_id"] == "9001"
        follow.status = "approved"
        db.commit()
        service.publish(db, follow.id, admin)
        assert sent[-1][1] == "9001"                                         # posted as a reply under the first post
        # Standalone is a choice, made before publishing.
        with pytest.raises(service.StudioError):
            service.set_thread_mode(db, follow, admin, "standalone")
