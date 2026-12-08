"""Sportsroom: detection, fact-checked writing (text-only posts), the Content Studio workflow,
X publishing (success, failure, unknown outcome, no duplicates) and the public Top Stories feed."""

from tests.conftest import without_closer
import json
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

import db as db_module
from accounts import router as accounts_router
from models import Story, StoryEvent, StoryPublish, utcnow
from rate_limit import limiter
from sportsroom import api, config, detect, service, writer, xclient
from tests.test_groups import user

TEAMS = {"LAL": {"abbr": "LAL", "name": "Los Angeles Lakers", "short": "Lakers", "color": "552583", "alt_color": "fdb927"},
         "NOP": {"abbr": "NOP", "name": "New Orleans Pelicans", "short": "Pelicans", "color": "0c2340", "alt_color": "85714d"},
         "TOR": {"abbr": "TOR", "name": "Toronto Raptors", "short": "Raptors", "color": "ce1141", "alt_color": "000000"},
         "ORL": {"abbr": "ORL", "name": "Orlando Magic", "short": "Magic", "color": "0077c0", "alt_color": "c4ced4"}}


def line(pts, reb=2, ast=2, stl=0, blk=0, fgm=None, fga=None):
    return {"pts": pts, "reb": reb, "ast": ast, "stl": stl, "blk": blk, "to": 1, "min": 34, "fgm": fgm, "fga": fga,
            "fg3m": None, "fg3a": None, "ftm": None, "fta": None}


def box(game_id="401", home=("LAL", 129), away=("NOP", 123), players=None, plays=None, final=True):
    return {"game_id": game_id, "date": (utcnow() - timedelta(hours=3)).isoformat() + "Z", "final": final, "postseason": False,
            "home": {"abbr": home[0], "name": TEAMS[home[0]]["name"], "score": home[1]},
            "away": {"abbr": away[0], "name": TEAMS[away[0]]["name"], "score": away[1]},
            "teams": players or {}, "plays": plays or []}


LUKA = {"id": "3945274", "name": "Luka Doncic", "jersey": "77", "position": "G", "line": line(45, 12, 11, 5, 1, 13, 25)}
ROLE = {"id": "999", "name": "Bench Guy", "jersey": "5", "position": "G", "line": line(31, 3, 2, 0, 0, 11, 18)}
QUIET = {"id": "998", "name": "Quiet Star", "jersey": "1", "position": "F", "line": line(26, 5, 4)}


def ctx(avg=None, logs=None, sched=None):
    avg = avg or {"3945274": {"pts": 36.3, "reb": 9.0, "ast": 8.8, "gp": 20}, "999": {"pts": 8.0, "reb": 2, "ast": 1, "gp": 18},
                  "998": {"pts": 27.5, "reb": 6, "ast": 4, "gp": 20}}
    return detect.Context(lambda a: dict(TEAMS.get(a, {"abbr": a, "name": a})), lambda p: avg.get(p),
                          lambda p: (logs or {}).get(p), lambda a: (sched or {}).get(a))


# ---------- Detection ----------

def test_detection_uses_context_and_never_doubles_up(db_url):
    db_module.init_db(db_url)
    cfg = config.DEFAULTS
    b = box(players={"LAL": [LUKA, QUIET], "NOP": [ROLE]})
    events = detect.detect([b], ctx(), cfg, {})
    kinds = {e["facts"]["player"]["name"]: e["kind"] for e in events if e["facts"].get("player")}
    assert kinds == {"Luka Doncic": "triple_double", "Bench Guy": "breakout"}          # 26 from a 27.5 scorer isn't news
    luka = next(e for e in events if e["kind"] == "triple_double")
    assert luka["facts"]["line"]["pts"] == 45 and luka["facts"]["result"] == "W" and luka["facts"]["season_high"] is None
    assert detect.detect([box(final=False, players={"LAL": [LUKA]})], ctx(), cfg, {}) == []   # live games aren't stories
    with db_module.SessionLocal() as db:
        first = detect.record(db, events, cfg)
        db.commit()
        again = detect.record(db, detect.detect([b], ctx(), cfg, {}), cfg)
        db.commit()
        assert len(first) == len(events) and again == []
        assert db.scalar(select(StoryEvent).where(StoryEvent.dedupe_key == f"perf:401:{LUKA['id']}")).status == "new"


def test_season_high_only_when_the_log_is_complete():
    log = [{"event_id": str(i), "stats": {"pts": 30 + i}} for i in range(19)]
    full = detect.detect([box(players={"LAL": [LUKA]})], ctx(logs={"3945274": (log, 20)}), config.DEFAULTS, {})
    assert full[0]["facts"]["season_high"] is None          # he's scored 48 this season, so 45 isn't a high
    short = detect.detect([box(players={"LAL": [LUKA]})], ctx(logs={"3945274": (log[:9], 20)}), config.DEFAULTS, {})
    assert short[0]["facts"]["season_high"] is None        # 9 of 20 games cached: no claim
    beat = [{"event_id": str(i), "stats": {"pts": 20 + i}} for i in range(19)]
    hi = detect.detect([box(players={"LAL": [LUKA]})], ctx(logs={"3945274": (beat, 20)}), config.DEFAULTS, {})
    assert hi[0]["facts"]["season_high"] == {"is_high": True, "previous_best": 38}


def test_team_stories_comeback_blowout_and_streak_marks():
    plays = [{"home_score": 10, "away_score": 31, "period": 2}, {"home_score": 129, "away_score": 123, "period": 4}]
    comeback = detect.team_events(box(plays=plays), ctx(), config.DEFAULTS)
    assert comeback[0]["kind"] == "comeback" and comeback[0]["facts"]["comeback"]["deficit"] == 21
    rout = detect.team_events(box("402", ("TOR", 139), ("ORL", 87)), ctx(), config.DEFAULTS)
    assert rout[0]["kind"] == "blowout" and rout[0]["facts"]["margin"] == 52
    sched = {"LAL": [{"id": str(i), "result": "W"} for i in range(4)] + [{"id": "401", "result": "W"}]}
    streak = detect.team_events(box(), ctx(sched=sched), config.DEFAULTS)
    assert [e["kind"] for e in streak] == ["streak"] and streak[0]["facts"]["streak"] == 5
    sched["LAL"].insert(0, {"id": "x", "result": "W"})                       # 6 straight isn't a mark
    assert detect.team_events(box(), ctx(sched=sched), config.DEFAULTS) == []


def test_nightly_leaders_wait_for_every_game():
    boxes = [box(str(i), players={"LAL": [dict(LUKA, id=f"p{i}", line=line(20 + i))]}) for i in range(3)]
    assert detect.night_event(boxes, False, ctx(), config.DEFAULTS) == []
    night = detect.night_event(boxes, True, ctx(), config.DEFAULTS)
    assert night[0]["facts"]["leaders"][0]["pts"] == 22


# ---------- Writing and checking ----------

FACTS = detect.detect([box(players={"LAL": [LUKA]})], ctx(), config.DEFAULTS, {})[0]["facts"]
KNOWN = (["Luka Doncic", "LeBron James", "Zion Williamson"], list(TEAMS.values()))


def test_template_drafts_pass_the_fact_check():
    for key in ("a", "b", "c"):
        d = writer.template_write(FACTS, key)
        assert writer.check(d, FACTS, KNOWN) == [], d


@pytest.mark.parametrize("bad,problem", [
    ("Luka Doncic scores 47 points", "number 47"),
    ("Luka Doncic and LeBron James combine for 45", "LeBron James"),
    ("Luka Doncic sets a career high with 45", "record or history"),
    ("Luka Doncic plays through an ankle sprain", "injury"),
    ("Luka Doncic drops 45. More at bluff.gg", "links"),
    ("Luka Doncic: \"I felt great\"", "quotes"),
    ("The Raptors watch Luka Doncic drop 45", "Raptors"),
])
def test_invented_claims_are_caught(bad, problem):
    d = {"headline": "Luka Doncic posts a triple-double", "description": "", "caption": bad, "hashtags": []}
    assert any(problem in p for p in writer.check(d, FACTS, KNOWN)), writer.check(d, FACTS, KNOWN)


def test_a_bad_ai_draft_falls_back_to_the_template(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(writer, "TEMPLATE_ONLY", set())       # performances use the fixed format; test the AI path itself
    monkeypatch.setitem(writer.AI, "anthropic", lambda f, r, **kw: ({"headline": "Luka 50!", "description": "", "caption": "Luka scores 50", "hashtags": []}, "anthropic:x"))
    draft, label, notes = writer.write(FACTS, "auto", "k", known=KNOWN)
    assert label == "template" and len(notes) == 2 and "number 50" in notes[0]
    good = {"headline": "Luka Doncic posts 45-12-11", "description": "A triple-double in a 129-123 win.",
            "caption": "Luka Doncic: 45 points, 12 rebounds, 11 assists.", "hashtags": ["#NBA"]}
    monkeypatch.setitem(writer.AI, "anthropic", lambda f, r, **kw: (dict(good), "anthropic:x"))
    draft, label, notes = writer.write(FACTS, "auto", "k", known=KNOWN)
    assert label == "anthropic:x" and draft["headline"] == good["headline"] and draft["hashtags"] == []   # no forced hashtags


def test_posts_are_text_only_statlines_with_no_hashtags_and_at_most_one_emoji():
    for facts in (FACTS, detect.team_events(box("402", ("TOR", 139), ("ORL", 87)), ctx(), config.DEFAULTS)[0]["facts"]):
        draft = writer.template_write(facts, "k")
        assert draft["hashtags"] == [] and len(writer.EMOJI.findall(draft["caption"])) <= 1   # editorial posts: a reaction at most
        assert writer.check(draft, facts, KNOWN) == [] and writer.x_length(draft["caption"]) <= writer.CAPTION_MAX
    from sportsroom import performance
    td = {**FACTS, "highlights": performance.highlights(FACTS["line"])}
    luka = writer.template_write(td, "k")["caption"]
    assert without_closer(luka) == "Luka Doncic tonight vs. the Pelicans:\n\n45 PTS | 12 REB | 11 AST | 5 STL"
    assert luka != without_closer(luka)                       # a 45-point triple-double gets a reaction
    shooter = {**FACTS, "kind": "statline", "line": {"pts": 34, "reb": 3, "ast": 2, "stl": 0, "blk": 0, "fgm": 12, "fga": 19,
                                                     "fg3m": 7, "fg3a": 11, "ftm": 3, "fta": 3}}
    shooter["highlights"] = performance.highlights(shooter["line"])
    d = writer.template_write(shooter, "k")
    assert d["caption"].endswith("34 PTS | 12/19 FG | 7/11 3P") and writer.check(d, shooter, KNOWN) == []   # "3P" is a label


# ---------- The Content Studio over HTTP ----------

@pytest.fixture()
def app(db_url, outbox, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    for k in ("X_API_KEY", "X_CLIENT_ID", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    db_module.init_db(db_url)
    limiter.reset()
    a = FastAPI()
    a.include_router(accounts_router)
    a.include_router(api.router)
    yield a
    db_module.get_engine().dispose()


@pytest.fixture()
def client(app):
    return TestClient(app)


def drafted(n_players=(LUKA,), extra=None):
    with db_module.SessionLocal() as db:
        events = detect.detect([box(players={"LAL": list(n_players)}, **(extra or {}))], ctx(), config.DEFAULTS, {})
        detect.record(db, events, config.DEFAULTS)
        db.commit()
        made = service.draft_pending(db)
        return made


def test_only_admins_reach_the_studio_and_drafts_stay_private(client, outbox):
    boss = user(TestClient(client.app), outbox, "Admin")
    fan = user(TestClient(client.app), outbox, "Carlos")
    assert drafted((LUKA, ROLE)) == 1                         # two teammates who both qualify: one story
    assert client.get("/api/studio/stories", headers=fan).status_code == 403
    assert client.get("/api/studio/stories").status_code == 401
    drafts = client.get("/api/studio/stories?status=draft", headers=boss).json()["stories"]
    assert len(drafts) == 1 and all(not d["problems"] and not d.get("poster") for d in drafts)
    assert drafts[0]["kind"] == "duo" and "Luka Doncic and Bench Guy tonight against the Pelicans:" in drafts[0]["caption"]
    sid = drafts[0]["id"]
    assert client.get("/api/stories").json()["stories"] == []
    assert client.get(f"/api/stories/{sid}").status_code == 404
    assert client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=fan).status_code == 403


def test_no_daily_cap_and_idempotent_drafting(db_url, monkeypatch):
    """Every qualifying event is drafted, however many came before it today; drafting again makes nothing new."""
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        events = []
        for i in range(12):
            events += detect.detect([box(game_id=f"9{i:02d}", players={"LAL": [dict(LUKA, id=f"p{i}")]})], ctx(avg={}), config.DEFAULTS, {})
        detect.record(db, events, config.DEFAULTS)
        db.commit()
        assert service.draft_pending(db) == 12
        assert service.draft_pending(db) == 0
        assert db.scalar(select(StoryEvent).where(StoryEvent.status == "new")) is None


def test_edit_regenerate_and_approval_rules(client, outbox):
    boss = user(TestClient(client.app), outbox, "Admin")
    drafted()
    s = client.get("/api/studio/stories?status=draft", headers=boss).json()["stories"][0]
    sid = s["id"]
    r = client.patch(f"/api/studio/stories/{sid}", json={"caption": "Luka Doncic: 45 points, 12 rebounds, 11 assists. Lakers win 129-123."}, headers=boss)
    assert r.status_code == 200
    assert client.patch(f"/api/studio/stories/{sid}", json={"caption": "Read more at https://bluff.gg"}, headers=boss).status_code == 422
    assert client.patch(f"/api/studio/stories/{sid}", json={"caption": "Read more at bluff.gg"}, headers=boss).status_code == 422
    assert client.patch(f"/api/studio/stories/{sid}", json={"caption": "x" * 281}, headers=boss).status_code == 422
    assert client.post(f"/api/studio/stories/{sid}/regenerate", json={"what": "poster"}, headers=boss).status_code == 422   # no posters now
    assert client.patch(f"/api/studio/stories/{sid}", json={"poster_title": "Luka Magic"}, headers=boss).status_code == 422
    r = client.post(f"/api/studio/stories/{sid}/regenerate", json={"what": "text"}, headers=boss)
    assert r.status_code == 200 and r.json()["status"] == "draft"
    assert client.post(f"/api/studio/stories/{sid}/decision", json={"action": "approve"}, headers=boss).json()["status"] == "approved"
    r = client.patch(f"/api/studio/stories/{sid}", json={"headline": "Luka Doncic posts 45, 12 and 11"}, headers=boss).json()
    assert r["status"] == "draft"                                       # edits after approval need a fresh approval
    bad = client.patch(f"/api/studio/stories/{sid}", json={"headline": "Luka Doncic scores 50"}, headers=boss)
    assert client.post(f"/api/studio/stories/{sid}/decision", json={"action": "approve"}, headers=boss).status_code == 422
    history = client.get(f"/api/studio/stories/{sid}", headers=boss).json()["history"]
    assert {"edit", "regen_text", "approve"} <= {h["action"] for h in history}
    assert any(h["field"] == "headline" and h["after"] == "Luka Doncic scores 50" for h in history)


class FakeX:
    def __init__(self):
        self.posts, self.fail_next = [], None

    def install(self, monkeypatch):
        monkeypatch.setattr(xclient, "mode", lambda db=None: "oauth1")
        monkeypatch.setenv("X_ACCOUNT_HANDLE", "BluffSports")
        monkeypatch.setattr(xclient, "create_post", self.create)

    def create(self, db, text, reply_to=None):
        if self.fail_next:
            err, self.fail_next = self.fail_next, None
            raise err
        self.posts.append((text, reply_to))
        return str(1800000000000000000 + len(self.posts))


def approved_story(client, boss):
    drafted()
    sid = client.get("/api/studio/stories?status=draft", headers=boss).json()["stories"][0]["id"]
    assert client.post(f"/api/studio/stories/{sid}/decision", json={"action": "approve"}, headers=boss).status_code == 200
    return sid


def test_publishing_to_x_and_top_stories(client, outbox, monkeypatch):
    boss = user(TestClient(client.app), outbox, "Admin")
    sid = approved_story(client, boss)
    assert client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss).status_code == 503   # X not connected
    fake = FakeX()
    fake.install(monkeypatch)
    drafted((ROLE,), {"game_id": "777"})
    draft_id = next(s["id"] for s in client.get("/api/studio/stories?status=draft", headers=boss).json()["stories"])
    assert client.post(f"/api/studio/stories/{draft_id}/publish", json={}, headers=boss).status_code == 409  # not approved
    r = client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss)
    assert r.status_code == 200 and r.json()["status"] == "published" and r.json()["x_url"].startswith("https://x.com/BluffSports/status/")
    text, reply_to = fake.posts[0]
    assert reply_to is None and "http" not in text and "#" not in text and "45 PTS" in text      # text only, no hashtags
    assert not hasattr(xclient, "upload_image")                                                     # no media path left
    assert client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss).status_code == 409   # no second post
    assert len(fake.posts) == 1
    feed = client.get("/api/stories").json()["stories"]
    assert [s["id"] for s in feed] == [sid] and feed[0]["poster"] is None and feed[0]["x_url"]
    page = client.get(f"/api/stories/{feed[0]['slug']}").json()
    assert page["headline"] and any(row["label"] == "Points" and row["value"] == 45 for row in page["stats"])
    assert page["post_text"] == text                                         # the site shows the post itself
    with db_module.SessionLocal() as db:
        a = db.scalar(select(StoryPublish).where(StoryPublish.story_id == sid))
        assert a.status == "sent" and a.post_id and a.user_id
    # Archive hides it; unarchive brings it back; editing a published story is refused.
    client.post(f"/api/studio/stories/{sid}/decision", json={"action": "archive"}, headers=boss)
    assert client.get("/api/stories").json()["stories"] == []
    client.post(f"/api/studio/stories/{sid}/decision", json={"action": "unarchive"}, headers=boss)
    assert client.patch(f"/api/studio/stories/{sid}", json={"caption": "new"}, headers=boss).status_code == 409


def test_failed_and_unknown_publishes_never_show_or_double_post(client, outbox, monkeypatch):
    boss = user(TestClient(client.app), outbox, "Admin")
    fake = FakeX()
    fake.install(monkeypatch)
    sid = approved_story(client, boss)
    fake.fail_next = xclient.XError("X refused the post (403): duplicate content")
    r = client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss)
    assert r.status_code == 502 and "403" in r.json()["detail"]
    s = client.get(f"/api/studio/stories/{sid}", headers=boss).json()
    assert s["status"] == "failed" and s["caption"] and s["attempts"][0]["status"] == "failed" and not s["needs_check"]
    assert client.get("/api/stories").json()["stories"] == []
    # An unknown outcome (timeout after sending) blocks a blind retry.
    fake.fail_next = xclient.XError("X didn't answer in time.", definite=False)
    assert client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss).status_code == 502
    assert client.get(f"/api/studio/stories/{sid}", headers=boss).json()["needs_check"] is True
    blocked = client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss)
    assert blocked.status_code == 409 and "Check the Bluff account" in blocked.json()["detail"] and fake.posts == []
    # The admin found it on X: record it instead of posting again.
    bad = client.post(f"/api/studio/stories/{sid}/record-post", json={"url": "https://example.com/1"}, headers=boss)
    assert bad.status_code == 422
    done = client.post(f"/api/studio/stories/{sid}/record-post", json={"url": "https://x.com/BluffSports/status/1800000000000000099"}, headers=boss)
    assert done.json()["status"] == "published" and fake.posts == []
    assert [s["id"] for s in client.get("/api/stories").json()["stories"]] == [sid]


def test_confirmed_retry_after_unknown(client, outbox, monkeypatch):
    boss = user(TestClient(client.app), outbox, "Admin")
    fake = FakeX()
    fake.install(monkeypatch)
    sid = approved_story(client, boss)
    fake.fail_next = xclient.XError("connection dropped", definite=False)
    client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss)
    r = client.post(f"/api/studio/stories/{sid}/publish", json={"confirm_retry": True}, headers=boss)
    assert r.status_code == 200 and r.json()["status"] == "published" and len(fake.posts) == 1


def test_manual_story_feature_and_reject(client, outbox, monkeypatch):
    boss = user(TestClient(client.app), outbox, "Admin")
    fake = FakeX()
    fake.install(monkeypatch)
    m = client.post("/api/studio/stories", json={"headline": "Bluff Sportsroom is live", "caption": "Stories and stats from Bluff.",
                                                 "hashtags": "NBA"}, headers=boss)
    assert m.status_code == 201 and m.json()["hashtags"] == "#NBA"
    mid = m.json()["id"]
    sid = approved_story(client, boss)
    client.post(f"/api/studio/stories/{mid}/decision", json={"action": "approve"}, headers=boss)
    for x in (sid, mid):
        assert client.post(f"/api/studio/stories/{x}/publish", json={}, headers=boss).status_code == 200
    assert [s["id"] for s in client.get("/api/stories").json()["stories"]] == [mid, sid]       # newest first
    client.post(f"/api/studio/stories/{sid}/decision", json={"action": "feature"}, headers=boss)
    assert [s["id"] for s in client.get("/api/stories").json()["stories"]] == [sid, mid]       # featured pinned on top
    drafted((ROLE,), {"game_id": "888"})
    rid = client.get("/api/studio/stories?status=draft", headers=boss).json()["stories"][0]["id"]
    assert client.post(f"/api/studio/stories/{rid}/decision", json={"action": "reject", "reason": "Not interesting"}, headers=boss).json()["status"] == "rejected"
    assert client.post(f"/api/studio/stories/{rid}/publish", json={}, headers=boss).status_code == 409
    assert client.delete(f"/api/studio/stories/{rid}", headers=boss).status_code == 204
    assert client.delete(f"/api/studio/stories/{sid}", headers=boss).status_code == 409        # published: archive instead


def test_photo_and_poster_routes_are_gone(client, outbox):
    boss = user(TestClient(client.app), outbox, "Admin")
    drafted()
    sid = client.get("/api/studio/stories?status=draft", headers=boss).json()["stories"][0]["id"]
    assert client.put(f"/api/studio/stories/{sid}/photo", content=b"x", headers=boss).status_code in (404, 405)
    assert client.get("/api/studio/photos", headers=boss).status_code in (404, 405)
    assert client.get(f"/api/studio/stories/{sid}/poster/abc.jpg", headers=boss).status_code == 404


def test_oauth1_signature_matches_xs_documented_example(monkeypatch):
    for k, v in {"X_API_KEY": "xvz1evFS4wEEPTGEFPHBog", "X_API_SECRET": "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
                 "X_ACCESS_TOKEN": "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb",
                 "X_ACCESS_TOKEN_SECRET": "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE"}.items():
        monkeypatch.setenv(k, v)
    h = xclient.oauth1_header("POST", "https://api.twitter.com/1.1/statuses/update.json", {"include_entities": "true"},
                              {"status": "Hello Ladies + Gentlemen, a signed OAuth request!"},
                              "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", 1318622958)
    assert 'oauth_signature="hCtSmYh%2BiHYCEqBWrE7C7hYmtUk%3D"' in h
