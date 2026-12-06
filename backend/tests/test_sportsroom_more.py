"""New Sportsroom story types, licensed photos with team/jersey verification, and news sources.

Scenarios from the spec: a milestone with a photo, a multi-game recap, injury + stats, a return,
a trade, a meaningful Shams post, a promotional Shams post (filtered), a duplicate post and a
repeated event, and a player whose current team differs from an older photo.
All "photos" are synthetic stand-ins drawn here, not pictures of real people.
"""

import io
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import select

import db as db_module
from models import NewsItem, NewsSource, PlayerPhoto, Story, StoryEvent, utcnow
from sportsroom import config, detect, detect_more, news, photos, poster, service, writer
from tests.test_groups import user
from tests.test_sportsroom import TEAMS, app, box, client, ctx, line  # noqa: F401  (fixtures)

TEAMS.update({"POR": {"abbr": "POR", "name": "Portland Trail Blazers", "short": "Trail Blazers", "color": "e03a3e", "alt_color": "000000"},
              "MEM": {"abbr": "MEM", "name": "Memphis Grizzlies", "short": "Grizzlies", "color": "5d76a9", "alt_color": "12173f"},
              "SAS": {"abbr": "SAS", "name": "San Antonio Spurs", "short": "Spurs", "color": "c4ced4", "alt_color": "000000"}})

JA = {"id": "4279888", "name": "Ja Morant", "jersey": "8", "position": "G", "line": line(41, 6, 12, 1, 0, 15, 27)}


def standin(color=(224, 58, 62), number="8", size=(1400, 1800)):
    """An abstract figure in a colored jersey with a number: a test stand-in, not a real person."""
    img = Image.new("RGB", size, (30, 32, 40))
    d = ImageDraw.Draw(img)
    w, h = size
    d.ellipse((w // 2 - 140, 220, w // 2 + 140, 540), fill=(120, 92, 74))
    d.polygon([(w // 2 - 360, 620), (w // 2 + 360, 620), (w // 2 + 300, h), (w // 2 - 300, h)], fill=color)
    d.text((w // 2, 1200), number, fill=(255, 255, 255))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def add_photo(db, team, jersey, player_id=JA["id"], season="2026-27", color=(224, 58, 62)):
    p = photos.add(db, None, standin(color, jersey), subject="player", team_abbr=team, jersey=jersey, credit="Stand-in / Test Agency",
                   player_id=player_id, season=season, known_teams=set(TEAMS))
    db.commit()
    return p


@pytest.fixture(autouse=True)
def roster(monkeypatch):
    """Bluff's current roster says: Ja Morant is on Portland, #8."""
    current = {JA["id"]: {"team": "POR", "jersey": "8", "name": "Ja Morant"}}
    monkeypatch.setattr(photos, "roster_identity", lambda pid: current.get(str(pid)))
    return current


def draft_game(db, players, game=("POR", 128), opp=("LAL", 120), game_id="5001", c=None):
    b = box(game_id=game_id, home=game, away=opp, players={game[0]: players})
    events = detect.detect([b], c or ctx(), config.DEFAULTS, {})
    detect.record(db, events, config.DEFAULTS)
    db.commit()
    service.draft_pending(db)
    db.commit()
    return db.scalars(select(Story).order_by(Story.id.desc())).first()


# ---------------------------------------------------------
# Photos: identity checks
# ---------------------------------------------------------

def test_milestone_uses_a_licensed_photo_in_the_right_uniform(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        old = add_photo(db, "MEM", "12", season="2025-26", color=(93, 118, 169))     # older photo: Memphis #12
        story = draft_game(db, [JA])
        assert json.loads(story.facts_json)["player"]["name"] == "Ja Morant" and story.photo is None and story.photo_id is None
        assert "MEM" in story.photo_note and "POR" in story.photo_note                  # says why the old photo wasn't used
        assert story.poster_template == "portrait-player"
        img = Image.open(io.BytesIO(story.poster))
        assert img.size == (1080, 1350)
        new = add_photo(db, "POR", "8")
        service.regenerate_poster(db, story, type("U", (), {"id": "admin"})())
        db.commit()
        assert story.photo_id == new.id and story.photo_credit == "Stand-in / Test Agency"
        assert story.poster_template == "portrait-player" and story.photo_id != old.id
        # The photo library knows the old photo is outdated.
        assert "POR" in photos.payload(old)["note"]


def test_photo_rules_jersey_change_and_recheck_before_approval(db_url, roster):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        add_photo(db, "POR", "8")
        story = draft_game(db, [JA])
        assert story.photo_id is not None
        assert service.quality_problems(story, db) == []
        # The photo is switched off before approval: approval is blocked until the poster is re-rendered.
        db.get(PlayerPhoto, story.photo_id).active = False
        db.commit()
        problems = service.quality_problems(story, db)
        assert any("photo" in p for p in problems)
        service.regenerate_poster(db, story, type("U", (), {"id": "admin"})())
        assert story.photo_id is None and service.quality_problems(story, db) == []
    # A number change: a #8 photo can't be used when the story's box score has him in #0.
    ident = {"subject": "player", "player_id": JA["id"], "team": "POR", "jersey": "0"}
    photo = PlayerPhoto(subject="player", player_id=JA["id"], team_abbr="POR", jersey="8", credit="x", active=True,
                        rights_confirmed_at=utcnow(), check_status="unchecked", data=b"")
    ok, why = photos.eligible(photo, ident)
    assert not ok and "#8" in why
    photo.check_status = "mismatch"
    assert not photos.eligible(photo, {**ident, "jersey": "8"})[0]


def test_photo_uploads_need_rights_credit_identity_and_resolution(client, outbox):  # noqa: F811
    boss = user(TestClient(client.app), outbox, "Admin")
    fan = user(TestClient(client.app), outbox, "Fan")
    import nba_data
    nba_data.teams = lambda: list(TEAMS.values())
    body = standin()
    q = f"/api/studio/photos?subject=player&team=POR&player_id={JA['id']}&jersey=8&season=2026-27"
    assert client.post(q, content=body, headers={**fan, "X-Rights-Confirmed": "yes", "X-Photo-Credit": "A"}).status_code == 403
    assert client.post(q, content=body, headers={**boss, "X-Photo-Credit": "Agency"}).status_code == 422          # no rights confirmation
    assert client.post(q, content=body, headers={**boss, "X-Rights-Confirmed": "yes"}).status_code == 422          # no credit
    r = client.post(q.replace("&jersey=8", ""), content=body, headers={**boss, "X-Rights-Confirmed": "yes", "X-Photo-Credit": "Agency"})
    assert r.status_code == 422 and "jersey" in r.json()["detail"]
    small = io.BytesIO()
    Image.new("RGB", (500, 600), "red").save(small, "JPEG")
    r = client.post(q, content=small.getvalue(), headers={**boss, "X-Rights-Confirmed": "yes", "X-Photo-Credit": "Agency"})
    assert r.status_code == 422 and "sharp" in r.json()["detail"]
    r = client.post(q, content=body, headers={**boss, "X-Rights-Confirmed": "yes", "X-Photo-Credit": "Agency"})
    assert r.status_code == 201 and r.json()["team"] == "POR" and r.json()["jersey"] == "8" and r.json()["note"] is None
    pid = r.json()["id"]
    assert client.get(f"/api/studio/photos/{pid}.jpg", headers=boss).headers["content-type"] == "image/jpeg"
    assert client.get(f"/api/studio/photos/{pid}.jpg").status_code == 401
    assert client.patch(f"/api/studio/photos/{pid}", json={"active": False}, headers=boss).json()["active"] is False
    assert client.delete(f"/api/studio/photos/{pid}", headers=boss).status_code == 200


def test_uniform_check_compares_only_what_is_printed():
    assert photos.compare_uniform({"number": "8", "lettering": "BLAZERS", "readable": True}, "POR", "8")[0] in ("match", "mismatch")
    status, note = photos.compare_uniform({"number": "12", "lettering": None, "readable": True}, "POR", "8")
    assert status == "mismatch" and "#12" in note
    assert photos.compare_uniform({"readable": False}, "POR", "8")[0] == "unchecked"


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
    assert draft["caption"].startswith("Dylan Harper over the last 6 games:") and "31 PTS - 4 REB - 4 AST" in draft["caption"]
    data, template, _ = poster.render({**f, "date_label": "Dec 5"}, None, "a", "portrait")
    assert template == "portrait-stretch"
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
    assert "no longer appears on the" in d["caption"] and "will play" not in d["caption"].lower()
    # He plays: confirmed return with the games he missed and his line.
    b = box(game_id="5003", home=("POR", 110), away=("LAL", 100), players={"POR": [{**JA, "line": line(22, 4, 7)}]})
    events, _ = detect_more.roster_events(rosters(POR=[rp()]), snap2, [b], c, cfg, missed_counter=counter)
    ret = [e for e in events if e["kind"] == "return"]
    assert len(ret) == 1 and ret[0]["facts"]["stage"] == "confirmed" and ret[0]["facts"]["missed_games"] == 7
    d = writer.template_write(ret[0]["facts"], "k")
    assert writer.check(d, ret[0]["facts"], ([], [])) == [] and "after missing 7 games" in d["description"]
    data, template, _ = poster.render({**ret[0]["facts"], "date_label": "Dec 5"}, None, "a", "portrait")
    assert template == "portrait-status"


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
    data, template, _ = poster.render({**f, "date_label": "Dec 5"}, None, "a", "portrait")
    assert template == "portrait-move"
    assert photos.story_identity(f)["team"] == "POR"                         # only a Portland photo may be used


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
        assert story.poster_template == "portrait-move"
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
