"""Promo codes, profiles, friends, group invitations, the Inbox, notification settings and follow alerts."""

import io
import threading
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, update

import db as db_module
import headshots
import promos
from accounts import router as accounts_router
from groups import router as groups_router
from models import CreditTransaction, GroupInvite, PromoCode, PromoRedemption, User, utcnow
from rate_limit import limiter
from social import router as social_router
from tests.test_groups import user


@pytest.fixture()
def app(db_url, outbox, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    db_module.init_db(db_url)
    limiter.reset()
    test_app = FastAPI()
    for router in (accounts_router, groups_router, social_router, promos.router):
        test_app.include_router(router)
    yield test_app
    db_module.get_engine().dispose()


@pytest.fixture()
def client(app):
    return TestClient(app)


def person(client, outbox, name, email=None):
    return user(TestClient(client.app), outbox, name) if email is None else user(TestClient(client.app), outbox, name)


def me(client, headers):
    return client.get("/api/auth/me", headers=headers).json()


def admin(client, outbox):
    return user(TestClient(client.app), outbox, "Admin")   # admin@hoopsmail.com is in ADMIN_EMAILS


# ---------- Promo codes ----------

def test_promo_codes_exact_once_per_account_and_through_the_ledger(client, outbox):
    boss = admin(client, outbox)
    carlos = person(client, outbox, "Carlos")
    made = client.post("/api/admin/promos", json={"code": "xmas-2026", "reward_kind": "credits", "reward_value": 1000}, headers=boss)
    assert made.status_code == 201 and made.json()["code"] == "XMAS-2026"
    assert client.post("/api/admin/promos", json={"code": "XMAS-2026", "reward_kind": "credits", "reward_value": 5}, headers=boss).status_code == 409
    assert client.post("/api/admin/promos", json={"code": "XMAS2026", "reward_kind": "credits", "reward_value": 5}, headers=boss).status_code == 422
    assert client.post("/api/admin/promos", json={"reward_kind": "credits", "reward_value": 5}, headers=carlos).status_code == 403

    before = me(client, carlos)["balance"]
    for wrong in ("SMAS-2027", "XMAS-2027", "XMAS-202", "XMAS 2026", "XMAS-2026X", "", "ＸＭＡＳ-２０２６"):
        r = client.post("/api/promos/redeem", json={"code": wrong or "x"}, headers=carlos)
        assert r.status_code == 400 and r.json()["detail"] == "Invalid promo code.", wrong
    limiter.reset()
    ok = client.post("/api/promos/redeem", json={"code": " xmas-2026 "}, headers=carlos)
    assert ok.status_code == 200 and ok.json()["message"] == "Promo code redeemed! +1,000 Credits"
    assert ok.json()["balance"] == before + 1000
    again = client.post("/api/promos/redeem", json={"code": "XMAS-2026"}, headers=carlos)
    assert again.status_code == 400 and again.json()["detail"] == "This code has already been redeemed."
    with db_module.SessionLocal() as s:
        tx = s.scalars(select(CreditTransaction).where(CreditTransaction.kind == "promo")).all()
        assert [t.amount for t in tx] == [1000] and tx[0].description == "Promo code XMAS-2026"


def test_promo_expiry_deactivation_removal_limits_and_premium(client, outbox):
    boss = admin(client, outbox)
    a, b = person(client, outbox, "Carlos"), person(client, outbox, "Caleb")
    limited = client.post("/api/admin/promos", json={"reward_kind": "credits", "reward_value": 50, "max_redemptions": 1}, headers=boss).json()
    assert promos.CODE_RE.match(limited["code"])                                   # generated: XXXX-0000
    assert client.post("/api/promos/redeem", json={"code": limited["code"]}, headers=a).status_code == 200
    assert client.post("/api/promos/redeem", json={"code": limited["code"]}, headers=b).json()["detail"] == "This promo code is no longer available."

    old = client.post("/api/admin/promos", json={"code": "OLDY-0001", "reward_kind": "credits", "reward_value": 50,
                                                 "expires_at": (utcnow() + timedelta(days=1)).isoformat()}, headers=boss).json()
    with db_module.SessionLocal() as s:
        s.execute(update(PromoCode).where(PromoCode.id == old["id"]).values(expires_at=utcnow() - timedelta(minutes=1)))
        s.commit()
    assert client.post("/api/promos/redeem", json={"code": "OLDY-0001"}, headers=a).json()["detail"] == "This promo code has expired."

    off = client.post("/api/admin/promos", json={"code": "OFFF-0002", "reward_kind": "credits", "reward_value": 50}, headers=boss).json()
    client.patch(f"/api/admin/promos/{off['id']}", json={"active": False}, headers=boss)
    assert client.post("/api/promos/redeem", json={"code": "OFFF-0002"}, headers=a).json()["detail"] == "This promo code is no longer available."
    client.delete(f"/api/admin/promos/{off['id']}", headers=boss)
    assert client.post("/api/promos/redeem", json={"code": "OFFF-0002"}, headers=a).json()["detail"] == "Invalid promo code."

    prem = client.post("/api/admin/promos", json={"code": "PREM-0030", "reward_kind": "premium_days", "reward_value": 30}, headers=boss)
    r = client.post("/api/promos/redeem", json={"code": "PREM-0030"}, headers=b)
    assert r.json()["message"] == "Promo code redeemed! 1 month of Bluff Premium" and prem.status_code == 201
    assert client.get("/api/promos/mine", headers=b).json()["premium_until"]


def test_concurrent_redemptions_only_count_once(client, outbox):
    boss = admin(client, outbox)
    carlos = person(client, outbox, "Carlos")
    client.post("/api/admin/promos", json={"code": "RACE-0001", "reward_kind": "credits", "reward_value": 500}, headers=boss)
    start = me(client, carlos)["balance"]
    results = []

    def go():
        results.append(TestClient(client.app).post("/api/promos/redeem", json={"code": "RACE-0001"}, headers=carlos).status_code)

    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(200) == 1 and me(client, carlos)["balance"] == start + 500


def test_developer_testing_code_rotates_and_is_repeatable(client, outbox):
    boss = admin(client, outbox)
    a, b = person(client, outbox, "Carlos"), person(client, outbox, "Caleb")
    assert client.get("/api/admin/promos/dev-code", headers=a).status_code == 403    # only developers can see it
    dev = client.get("/api/admin/promos/dev-code", headers=boss).json()
    assert promos.CODE_RE.match(dev["code"]) and dev["reward_value"] == 1000 and dev["rotating"]
    for h in (a, b, a):
        assert client.post("/api/promos/redeem", json={"code": dev["code"].lower()}, headers=h).status_code == 200
    with db_module.SessionLocal() as s:
        s.execute(update(PromoCode).where(PromoCode.id == dev["id"]).values(expires_at=utcnow() - timedelta(seconds=1)))
        s.commit()
    assert client.post("/api/promos/redeem", json={"code": dev["code"]}, headers=a).json()["detail"] in (
        "This promo code has expired.", "This promo code is no longer available.")
    new = client.get("/api/admin/promos/dev-code", headers=boss).json()
    assert new["code"] != dev["code"] and new["active"]
    with db_module.SessionLocal() as s:
        assert s.scalar(select(PromoRedemption.n).where(PromoRedemption.code_id == dev["id"]).order_by(PromoRedemption.n.desc()).limit(1)) == 2


# ---------- Profiles ----------

def _png():
    out = io.BytesIO()
    Image.new("RGB", (300, 300), (20, 120, 200)).save(out, format="PNG")
    return out.getvalue()


def test_profile_picture_and_display_name(client, outbox, monkeypatch):
    carlos = person(client, outbox, "Carlos")
    monkeypatch.delenv("IMAGE_MODERATION", raising=False)
    assert client.put("/api/profile/avatar", content=_png(), headers=carlos).status_code == 503
    monkeypatch.setenv("IMAGE_MODERATION", "off")
    assert client.put("/api/profile/avatar", content=b"GIF89a" + b"\0" * 20, headers=carlos).status_code == 400
    monkeypatch.setattr(headshots, "flagged", lambda _img: True)
    assert client.put("/api/profile/avatar", content=_png(), headers=carlos).status_code == 400
    monkeypatch.setattr(headshots, "flagged", lambda _img: False)
    prof = client.put("/api/profile/avatar", content=_png(), headers=carlos).json()
    pic = client.get(prof["avatar"])
    assert pic.status_code == 200 and pic.headers["content-type"] == "image/webp"
    assert client.get(prof["avatar"][:-3] + "abc").status_code == 404                 # old/unknown version: nothing
    assert client.delete("/api/profile/avatar", headers=carlos).json()["avatar"] is None
    assert client.get(prof["avatar"]).status_code == 404

    assert client.put("/api/profile/display-name", json={"display_name": "Sh!t Talker"}, headers=carlos).status_code == 422
    named = client.put("/api/profile/display-name", json={"display_name": "Los 🏀"}, headers=carlos).json()
    assert named["display_name"] == "Los 🏀" and named["username"] == "Carlos"         # the username never changes
    assert me(client, carlos)["username"] == "Carlos"


# ---------- Friends ----------

def test_friend_request_lifecycle_and_inbox_sync(client, outbox):
    a, b, c = person(client, outbox, "Carlos"), person(client, outbox, "Caleb"), person(client, outbox, "Cyrus")
    b_id = me(client, b)["id"]
    found = client.get("/api/users/search?q=cal", headers=a).json()["users"]
    assert [u["username"] for u in found] == ["Caleb"] and "email" not in found[0]
    assert client.get(f"/api/users/search?q={b_id}", headers=a).json()["users"][0]["id"] == b_id

    sent = client.post("/api/friends/requests", json={"username": "caleb"}, headers=a)
    assert sent.status_code == 201 and sent.json()["status"] == "sent"
    assert client.post("/api/friends/requests", json={"user_id": b_id}, headers=a).json()["detail"] == "Your friend request is already pending."
    assert client.post("/api/friends/requests", json={"user_id": me(client, a)["id"]}, headers=a).status_code == 400
    # Caleb sees it in both the Inbox and the Friends tab: the same request.
    inbox = client.get("/api/inbox", headers=b).json()
    note = inbox["items"][0]
    assert note["action"]["kind"] == "friend_request" and note["action"]["status"] == "pending" and inbox["unread"] >= 1
    friends_tab = client.get("/api/friends", headers=b).json()
    assert friends_tab["incoming"][0]["id"] == note["action"]["id"]
    # Accepting from the Friends tab updates the Inbox; answering again fails.
    assert client.post(f"/api/friends/requests/{note['action']['id']}/accept", headers=b).status_code == 200
    assert client.get("/api/inbox", headers=b).json()["items"][0]["action"]["status"] == "accepted"
    assert client.post(f"/api/friends/requests/{note['action']['id']}/accept", headers=b).status_code == 409
    assert client.post(f"/api/friends/requests/{note['action']['id']}/decline", headers=b).status_code == 409
    assert [f["username"] for f in client.get("/api/friends", headers=a).json()["friends"]] == ["Caleb"]
    assert client.post("/api/friends/requests", json={"user_id": b_id}, headers=a).json()["detail"] == "You're already friends."
    accepted = [n for n in client.get("/api/inbox", headers=a).json()["items"] if n["kind"] == "friend_accepted"]
    assert len(accepted) == 1

    # Mutual requests: asking back is a yes.
    client.post("/api/friends/requests", json={"username": "Cyrus"}, headers=a)
    back = client.post("/api/friends/requests", json={"username": "Carlos"}, headers=c)
    assert back.json()["status"] == "friends"
    assert client.get("/api/inbox", headers=c).json()["items"][0]["action"]["status"] == "accepted"

    # Decline and remove.
    d = person(client, outbox, "Dario")
    rid = client.post("/api/friends/requests", json={"username": "Dario"}, headers=a).json()["outgoing"][0]["id"]
    client.post(f"/api/friends/requests/{rid}/decline", headers=d)
    assert client.post("/api/friends/requests", json={"username": "Dario"}, headers=a).status_code == 201   # can ask again later
    client.delete(f"/api/friends/{b_id}", headers=a)
    assert "Caleb" not in [f["username"] for f in client.get("/api/friends", headers=a).json()["friends"]]


def test_online_status_and_sorting(client, outbox):
    a, b, c, d = (person(client, outbox, n) for n in ("Carlos", "Zed", "Bob", "Alf"))
    for other, name in ((b, "Zed"), (c, "Bob"), (d, "Alf")):
        rid = client.post("/api/friends/requests", json={"username": name}, headers=a).json()["outgoing"][0]["id"]
        client.post(f"/api/friends/requests/{rid}/accept", headers=other)
    client.post("/api/presence", headers=b)
    client.post("/api/presence", headers=d)
    order = [(f["username"], f["online"]) for f in client.get("/api/friends", headers=a).json()["friends"]]
    assert order == [("Alf", True), ("Zed", True), ("Bob", False)]
    from models import UserProfile
    with db_module.SessionLocal() as s:
        s.execute(update(UserProfile).values(last_seen_at=utcnow() - timedelta(minutes=5)))
        s.commit()
    assert not any(f["online"] for f in client.get("/api/friends", headers=a).json()["friends"])
    # Strangers don't see someone's online status.
    e = person(client, outbox, "Eve")
    assert client.get(f"/api/users/{me(client, b)['id']}", headers=e).json()["online"] is None


def test_block_all_requests(client, outbox):
    a, b = person(client, outbox, "Carlos"), person(client, outbox, "Caleb")
    c = person(client, outbox, "Cyrus")
    client.post("/api/friends/requests", json={"username": "Caleb"}, headers=c)      # already waiting
    r = client.put("/api/settings/notifications", json={"block_requests": True}, headers=b).json()
    assert r["block_requests"] is True and r["pending_requests"] == 1
    blocked = client.post("/api/friends/requests", json={"username": "Caleb"}, headers=a)
    assert blocked.status_code == 403 and "isn't accepting" in blocked.json()["detail"]
    # The request that was already waiting stays, and can still be answered.
    rid = client.get("/api/friends", headers=b).json()["incoming"][0]["id"]
    assert client.post(f"/api/friends/requests/{rid}/accept", headers=b).status_code == 200


# ---------- Group invitations ----------

def test_group_invitations(client, outbox):
    a, b, c = person(client, outbox, "Carlos"), person(client, outbox, "Caleb"), person(client, outbox, "Cyrus")
    rid = client.post("/api/friends/requests", json={"username": "Caleb"}, headers=a).json()["outgoing"][0]["id"]
    client.post(f"/api/friends/requests/{rid}/accept", headers=b)
    group = client.post("/api/groups", json={"name": "Hoopers"}, headers=a).json()
    gid = group["id"]
    b_id, c_id = me(client, b)["id"], me(client, c)["id"]
    listing = client.get(f"/api/groups/{gid}/invitable", headers=a).json()
    assert [(f["username"], f["invite"]) for f in listing["friends"]] == [("Caleb", "available")]
    assert client.post(f"/api/groups/{gid}/invites", json={"user_id": c_id}, headers=a).status_code == 403    # not a friend
    assert client.post(f"/api/groups/{gid}/invites", json={"user_id": b_id}, headers=c).status_code == 404    # not a member
    sent = client.post(f"/api/groups/{gid}/invites", json={"user_id": b_id}, headers=a)
    assert sent.status_code == 201 and sent.json()["friends"][0]["invite"] == "invited"
    assert client.post(f"/api/groups/{gid}/invites", json={"user_id": b_id}, headers=a).json()["detail"] == "An invitation is already pending for them."
    # Inviting doesn't add them.
    assert client.get(f"/api/groups/{gid}", headers=b).status_code == 404
    note = client.get("/api/inbox", headers=b).json()["items"][0]
    assert note["action"]["kind"] == "group_invite" and "Hoopers" in note["title"]
    joined = client.post(f"/api/invites/{note['action']['id']}/accept", headers=b)
    assert joined.status_code == 200 and joined.json()["already_member"] is False
    assert client.get(f"/api/groups/{gid}", headers=b).status_code == 200
    assert client.post(f"/api/invites/{note['action']['id']}/accept", headers=b).status_code == 409
    assert client.get("/api/inbox", headers=b).json()["items"][0]["action"]["status"] == "accepted"
    assert client.get(f"/api/groups/{gid}/invitable", headers=a).json()["friends"][0]["invite"] == "member"


def test_invites_expire_and_can_be_declined(client, outbox):
    a, b = person(client, outbox, "Carlos"), person(client, outbox, "Caleb")
    rid = client.post("/api/friends/requests", json={"username": "Caleb"}, headers=a).json()["outgoing"][0]["id"]
    client.post(f"/api/friends/requests/{rid}/accept", headers=b)
    gid = client.post("/api/groups", json={"name": "Hoopers"}, headers=a).json()["id"]
    b_id = me(client, b)["id"]
    client.post(f"/api/groups/{gid}/invites", json={"user_id": b_id}, headers=a)
    with db_module.SessionLocal() as s:
        s.execute(update(GroupInvite).values(expires_at=utcnow() - timedelta(minutes=1)))
        s.commit()
    note = client.get("/api/inbox", headers=b).json()["items"][0]
    assert note["action"]["status"] == "expired"
    assert client.post(f"/api/invites/{note['action']['id']}/accept", headers=b).status_code == 409
    again = client.post(f"/api/groups/{gid}/invites", json={"user_id": b_id}, headers=a)     # a fresh invitation is fine
    assert again.status_code == 201
    new = client.get("/api/inbox", headers=b).json()["items"][0]
    assert client.post(f"/api/invites/{new['action']['id']}/decline", headers=b).status_code == 200
    assert client.get(f"/api/groups/{gid}", headers=b).status_code == 404


# ---------- Private nicknames ----------

def test_private_nicknames_for_friends_and_group_members(client, outbox):
    a, b, c = person(client, outbox, "Carlos"), person(client, outbox, "Caleb"), person(client, outbox, "Cyrus")
    b_id = me(client, b)["id"]
    assert client.put(f"/api/users/{b_id}/nickname", json={"nickname": "Cal"}, headers=a).status_code == 403   # strangers: no
    rid = client.post("/api/friends/requests", json={"username": "Caleb"}, headers=a).json()["outgoing"][0]["id"]
    client.post(f"/api/friends/requests/{rid}/accept", headers=b)
    assert client.put(f"/api/users/{b_id}/nickname", json={"nickname": "fuckface"}, headers=a).status_code == 422
    named = client.put(f"/api/users/{b_id}/nickname", json={"nickname": "Big Cal 🔥"}, headers=a).json()
    assert named["name"] == "Big Cal 🔥" and named["username"] == "Caleb"
    gid = client.post("/api/groups", json={"name": "Hoopers"}, headers=a).json()
    code = gid["code"]
    client.post("/api/groups/join", json={"code": code}, headers=b)
    client.post("/api/groups/join", json={"code": code}, headers=c)
    mine = {m["handle"]: m["username"] for m in client.get(f"/api/groups/{gid['id']}", headers=a).json()["members"]}
    theirs = {m["handle"]: m["username"] for m in client.get(f"/api/groups/{gid['id']}", headers=c).json()["members"]}
    assert mine["Caleb"] == "Big Cal 🔥" and theirs["Caleb"] == "Caleb"          # only the person who wrote it sees it
    assert not [n for n in client.get("/api/inbox", headers=b).json()["items"] if "nickname" in n["title"].lower()]
    client.delete(f"/api/users/{b_id}/nickname", headers=a)
    assert {m["handle"]: m["username"] for m in client.get(f"/api/groups/{gid['id']}", headers=a).json()["members"]}["Caleb"] == "Caleb"


# ---------- Inbox and settings ----------

def test_inbox_read_dismiss_and_settings(client, outbox):
    a, b = person(client, outbox, "Carlos"), person(client, outbox, "Caleb")
    client.post("/api/friends/requests", json={"username": "Caleb"}, headers=a)
    item = client.get("/api/inbox", headers=b).json()["items"][0]
    assert client.post(f"/api/inbox/{item['id']}/dismiss", headers=b).status_code == 409    # answer it first
    client.post(f"/api/friends/requests/{item['action']['id']}/decline", headers=b)
    assert client.post(f"/api/inbox/{item['id']}/dismiss", headers=b).status_code == 200
    assert item["id"] not in [n["id"] for n in client.get("/api/inbox", headers=b).json()["items"]]
    settings = client.get("/api/settings/notifications", headers=b).json()
    cats = {c["key"]: c for c in settings["categories"]}
    assert cats["friend_requests"]["inbox_locked"] and not cats["player_news"]["inbox_locked"]
    assert {c["key"]: c["available"] for c in settings["channels"]} == {"inbox": True, "email": True, "push": True, "sms": True}
    # Push is a channel for every category (it only reaches devices where push was turned on); texts are announcements only.
    per = {c["key"]: c["channels"] for c in settings["categories"]}
    assert per["announcements"] == ["inbox", "email", "push", "sms"] and per["friend_requests"] == ["inbox", "email", "push"]
    assert all(not v["sms"] for v in settings["prefs"].values())                           # texts off until turned on
    assert not settings["prefs"]["newsletters"]["push"] and not settings["prefs"]["announcements"]["push"]   # opt-in
    assert all(v["push"] == v["inbox"] for k, v in settings["prefs"].items() if k not in ("newsletters", "announcements"))
    saved = client.put("/api/settings/notifications", json={"prefs": {"friend_requests": {"inbox": False, "email": True},
                                                                     "player_news": {"inbox": False}}}, headers=b).json()
    assert saved["prefs"]["friend_requests"] == {"inbox": True, "email": True, "push": True, "sms": False}   # requests always reach the Inbox
    assert saved["prefs"]["player_news"]["inbox"] is False and saved["prefs"]["player_news"]["push"] is True   # separate switches
    # Someone who turned a category's Inbox off before push existed for it starts with push off for it too.
    import json as _json
    import db as _db
    from models import UserSetting as _US
    with _db.SessionLocal() as s2:
        me = client.get("/api/auth/me", headers=b).json()
        uid = (me.get("user") or me)["id"]
        row = s2.get(_US, uid)
        raw = _json.loads(row.notify_prefs)
        raw["team_news"] = {"inbox": False, "email": False}                    # saved by the old version: no "push" key
        row.notify_prefs = _json.dumps(raw)
        s2.commit()
    assert client.get("/api/settings/notifications", headers=b).json()["prefs"]["team_news"]["push"] is False
    sent_before = len(outbox)
    client.post("/api/friends/requests", json={"username": "Caleb"}, headers=a)
    import time
    for _ in range(20):
        if len(outbox) > sent_before:
            break
        time.sleep(0.05)
    assert any("wants to be your friend" in m.subject for m in outbox[sent_before:])                     # email turned on
    client.post("/api/inbox/read", json={"all": True}, headers=b)
    assert client.get("/api/inbox", headers=b).json()["unread"] == 0


# ---------- Following: alerts are opt-in per team/player ----------

def nba_ready(client, monkeypatch):
    import nba_data
    from tests import nba_fixtures as fx
    from tests.test_nba_data import warm
    nba_data.reset()
    monkeypatch.setattr(nba_data, "_get", lambda url, params=None: fx.respond(url, params))
    depth = {fx.NORMAL.get(t[1], t[1]): fx.depth_chart(t[0]) for t in fx.TEAMS}
    nba_data.configure(games=lambda: [], standings=fx.standings, depth_charts=lambda: depth, session_factory=db_module.SessionLocal)
    warm()
    client.app.include_router(nba_data.router)

def test_follow_alerts_are_opt_in_and_respect_settings(client, outbox, monkeypatch):
    import follow_alerts
    nba_ready(client, monkeypatch)
    a = person(client, outbox, "Carlos")
    client.put("/api/follows", json={"kind": "team", "target_id": "LAL", "on": True}, headers=a)
    now = utcnow()
    game = {"id": "401", "status_state": "in_progress", "period": 1, "time": "11:20", "scheduled_start": (now - timedelta(minutes=5)).isoformat() + "Z",
            "home_abbreviation": "LAL", "visitor_abbreviation": "PHX", "home_team": "Los Angeles Lakers", "visitor_team": "Phoenix Suns",
            "home_team_score": 4, "visitor_team_score": 2, "home_linescores": [4], "visitor_linescores": [2]}
    assert follow_alerts.run(db_module.SessionLocal, [game]) == 0                                    # following alone: nothing
    r = client.put("/api/follows/team/LAL/alerts", json={"alerts": ["game_start", "final_scores", "bogus"]}, headers=a).json()
    assert next(f for f in r["follows"] if f["id"] == "LAL")["alerts"] == ["game_start", "final_scores"]
    assert follow_alerts.run(db_module.SessionLocal, [game]) == 1
    assert follow_alerts.run(db_module.SessionLocal, [game]) == 0                                    # once
    titles = [n["title"] for n in client.get("/api/inbox", headers=a).json()["items"]]
    assert "PHX @ LAL has tipped off" in titles
    # Quarter scores weren't chosen: none sent. Final scores were, but the category is off in Settings.
    client.put("/api/settings/notifications", json={"prefs": {"final_scores": {"inbox": False}}}, headers=a)
    final = {**game, "status_state": "final", "period": 4, "time": "0.0", "home_team_score": 110, "visitor_team_score": 101}
    follow_alerts.run(db_module.SessionLocal, [final])
    assert not [n for n in client.get("/api/inbox", headers=a).json()["items"] if n["title"].startswith("Final")]
    assert client.put("/api/follows/team/BOS/alerts", json={"alerts": ["game_start"]}, headers=a).status_code == 409   # follow first


def test_top_teams_by_visits(client, outbox, monkeypatch):
    import nba_data
    nba_ready(client, monkeypatch)
    a = person(client, outbox, "Carlos")
    for abbr in ("LAL", "BOS", "MEM", "NYK"):
        client.put("/api/follows", json={"kind": "team", "target_id": abbr, "on": True}, headers=a)
    for abbr, n in (("NYK", 3), ("BOS", 1), ("MEM", 2)):
        for _ in range(n):
            client.post("/api/follows/visit", json={"kind": "team", "target_id": abbr}, headers=a)
    top = client.get("/api/follows/top-teams", headers=a).json()
    assert [t["abbr"] for t in top["teams"]] == ["NYK", "MEM", "BOS"] and top["total"] == 4
    # Each card carries the team's record, conference, and its last and next game from the cached schedule.
    nyk = top["teams"][0]
    assert nyk["record"] and nyk["conference"] in ("Eastern", "Western") and "last_game" in nyk and "next_game" in nyk
    assert any(t["last_game"] and t["last_game"]["result"] in ("W", "L") for t in top["teams"])
    assert any(t["next_game"] and t["next_game"]["opponent"] for t in top["teams"])


def test_quarter_and_final_score_emails_go_once_and_respect_settings(client, outbox, monkeypatch):
    """Followed-team score alerts: email only to people who turned email on, exactly once per moment,
    even with the Inbox copy off (the dedupe key is still remembered) and across repeated passes."""
    import time
    import follow_alerts
    import notify as notify_module
    nba_ready(client, monkeypatch)
    # Send the email inline so the test can count it.
    monkeypatch.setattr(notify_module.threading, "Thread",
                        lambda target, args=(), daemon=None: type("T", (), {"start": lambda self: target(*args)})())
    a = person(client, outbox, "Carlos")
    b = person(client, outbox, "Duffy")
    for h in (a, b):
        client.put("/api/follows", json={"kind": "team", "target_id": "LAL", "on": True}, headers=h)
        client.put("/api/follows/team/LAL/alerts", json={"alerts": ["quarter_scores", "final_scores"]}, headers=h)
    # Carlos: email on, Inbox copy off. Duffy: emails left off (the default).
    client.put("/api/settings/notifications", json={"prefs": {"quarter_scores": {"email": True, "inbox": False},
                                                               "final_scores": {"email": True}}}, headers=a)
    start = (utcnow() - timedelta(minutes=40)).isoformat() + "Z"
    base = {"id": "777", "scheduled_start": start, "home_abbreviation": "LAL", "visitor_abbreviation": "PHX",
            "home_team": "Los Angeles Lakers", "visitor_team": "Phoenix Suns"}
    q1_over = {**base, "status_state": "in_progress", "period": 2, "time": "11:40",
               "home_team_score": 30, "visitor_team_score": 26, "home_linescores": [28, 2], "visitor_linescores": [26, 0]}
    before = len(outbox)
    for _ in range(3):
        follow_alerts.run(db_module.SessionLocal, [q1_over])
    quarter = [m for m in outbox[before:] if "1st" in m.subject or "quarter" in m.subject.lower()]
    assert len(outbox[before:]) == 1 and quarter, [m.subject for m in outbox[before:]]
    assert outbox[-1].to == "carlos@hoopsmail.com"
    # Inbox copy off for Carlos: nothing shows there; Duffy (Inbox on, email off) sees it and got no email.
    assert not [n for n in client.get("/api/inbox", headers=a).json()["items"] if n["category"] == "quarter_scores"]
    duffy = [n for n in client.get("/api/inbox", headers=b).json()["items"] if n["category"] == "quarter_scores"]
    assert len(duffy) == 1 and duffy[0]["image"] == "team:LAL" and duffy[0]["link"] == "#scores/777"

    final = {**base, "status_state": "final", "period": 4, "time": "0.0", "home_team_score": 112, "visitor_team_score": 104,
             "home_linescores": [28, 30, 25, 29], "visitor_linescores": [26, 24, 30, 24]}
    mark = len(outbox)
    for _ in range(3):
        follow_alerts.run(db_module.SessionLocal, [final])
    finals = outbox[mark:]
    assert [m.to for m in finals if "final" in m.subject.lower()] == ["carlos@hoopsmail.com"], [m.subject for m in finals]
    # Turning email off stops it for the next game.
    client.put("/api/settings/notifications", json={"prefs": {"final_scores": {"email": False}}}, headers=a)
    mark = len(outbox)
    follow_alerts.run(db_module.SessionLocal, [{**final, "id": "778"}])
    assert not [m for m in outbox[mark:] if "final" in m.subject.lower()]


def test_inbox_peek_is_cheap_and_tracks_new_notifications(client, outbox):
    import notify as notify_module
    a = person(client, outbox, "Carlos")
    first = client.get("/api/inbox/peek", headers=a).json()
    uid = me(client, a)["id"]
    with db_module.SessionLocal() as db:
        notify_module.notify(db, uid, "slip_outcomes", "Your slip #9 won", link="#predictions", image="player:3112335")
        db.commit()
    after = client.get("/api/inbox/peek", headers=a).json()
    assert after["latest_id"] > first["latest_id"] and after["unread"] == first["unread"] + 1
    item = client.get("/api/inbox", headers=a).json()["items"][0]
    assert item["image"] == "player:3112335" and item["title"] == "Your slip #9 won"
    assert client.get("/api/inbox/peek").status_code == 401
