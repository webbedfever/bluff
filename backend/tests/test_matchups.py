"""NBA 2K Matchups: the permanent unlock through the Promo code box, enforced on the server,
and invisible (404, like a URL that doesn't exist) to every account that hasn't unlocked it."""
import pathlib
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import db as db_module
import matchmaking
import matchups
import promos
from accounts import router as accounts_router
from models import UserEntitlement
from rate_limit import limiter
from tests.conftest import auth, token_from_email

CODE = "QXZT-4821"            # the tests' own code (the real one is never in the repo, only its hash)
HIDDEN = ["/api/matchups/teams", "/api/matchups/photos", "/api/features/2k_matchups/client.js",
          "/api/features/2k_matchups/client.css", "/api/matchups/photos/boston-celtics/jayson-tatum.webp"]


@pytest.fixture()
def client(db_url, outbox, monkeypatch):
    # Swap the stored hash for this test code's hash: the same check the real code goes through.
    monkeypatch.setattr(matchups, "UNLOCK_SALT", b"test-salt-123456")
    monkeypatch.setattr(matchups, "UNLOCK_HASH", matchups._hash(CODE))
    monkeypatch.delenv("MATCHUPS_UNLOCK_CODE", raising=False)
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    db_module.init_db(db_url)
    limiter.reset()
    app = FastAPI()
    for r in (accounts_router, promos.router, matchups.router):
        app.include_router(r)
    yield TestClient(app)
    db_module.get_engine().dispose()


def member(client, outbox, name, email=None):
    email = email or f"{name.lower()}@hoopsmail.com"
    r = client.post("/api/auth/register", json={"email": email, "username": name, "password": "Hoops-2026!"})
    assert r.status_code == 201, r.text
    msg = [m for m in outbox if m.to == email and "Verify" in m.subject][-1]
    assert client.post("/api/auth/verify", json={"token": token_from_email(msg)}).status_code == 200
    return auth(r.json()["token"])


def redeem(client, h, code):
    return client.post("/api/promos/redeem", json={"code": code}, headers=h)


def test_without_the_unlock_every_route_looks_like_it_doesnt_exist(client, outbox):
    h = member(client, outbox, "Carlos")
    nothing = client.get("/api/no-such-thing", headers=h)
    for path in HIDDEN:
        for headers in (h, {}, auth("not-a-session")):
            r = client.get(path, headers=headers)
            assert (r.status_code, r.json()) == (nothing.status_code, nothing.json()) == (404, {"detail": "Not Found"}), path
    assert client.post("/api/matchups/roll", json={}, headers=h).status_code == 404
    assert client.post("/api/matchups/roll", json={}).status_code == 404
    assert client.get("/api/auth/me", headers=h).json()["features"] == []
    schema = client.get("/openapi.json").text.lower()              # not listed in the API docs
    assert "matchup" not in schema and "2k" not in schema


def test_unlock_code_unlocks_for_good_on_every_session(client, outbox):
    h = member(client, outbox, "Carlos")
    r = redeem(client, h, CODE.lower())                                   # any case, like promo codes
    assert r.status_code == 200 and "unlocked" in r.json()["message"] and r.json()["feature"] == "2k_matchups"
    assert client.get("/api/auth/me", headers=h).json()["features"] == ["2k_matchups"]
    # Log out, log back in (a new session, another device): still unlocked, no code needed.
    client.post("/api/auth/logout", headers=h)
    assert client.get("/api/matchups/teams", headers=h).status_code == 404          # the old session is gone
    h2 = auth(client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"}).json()["token"])
    h3 = auth(client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"}).json()["token"])
    for hx in (h2, h3):
        assert client.get("/api/auth/me", headers=hx).json()["features"] == ["2k_matchups"]
        assert client.get("/api/matchups/teams", headers=hx).status_code == 200
    again = redeem(client, h2, CODE)
    assert again.status_code == 200 and "already unlocked" in again.json()["message"]
    with db_module.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(UserEntitlement)) == 1


def test_the_unlock_is_per_account(client, outbox):
    a, b = member(client, outbox, "Carlos"), member(client, outbox, "Caleb")
    redeem(client, a, CODE)
    assert client.get("/api/matchups/teams", headers=a).status_code == 200
    assert client.get("/api/matchups/teams", headers=b).status_code == 404


def test_unverified_accounts_cant_unlock_or_use_it(client, outbox):
    r = client.post("/api/auth/register", json={"email": "new@hoopsmail.com", "username": "Newbie", "password": "Hoops-2026!"})
    h = auth(r.json()["token"])
    assert redeem(client, h, CODE).status_code == 403                    # "verify your email" like every promo code
    assert client.get("/api/matchups/teams", headers=h).status_code == 404


def test_unlocked_account_gets_the_page_script_styles_and_photos(client, outbox):
    h = member(client, outbox, "Carlos")
    redeem(client, h, CODE)
    js = client.get("/api/features/2k_matchups/client.js", headers=h)
    assert js.status_code == 200 and "javascript" in js.headers["content-type"] and "private" in js.headers["cache-control"]
    assert client.get("/api/features/2k_matchups/client.css", headers=h).headers["content-type"].startswith("text/css")
    teams = client.get("/api/matchups/photos", headers=h).json()["teams"]
    slug, first = next((t, lst[0]) for t, lst in teams.items() if lst)
    pic = client.get(f"/api/matchups/photos/{slug}/{first['file']}", headers=h)
    assert pic.status_code == 200 and pic.headers["content-type"] == "image/webp" and len(pic.content) > 1000
    for bad in ("..%2Fmanifest.json", "..%2F..%2F..%2Fmatchups.py", "x.py", "manifest.json"):
        assert client.get(f"/api/matchups/photos/{slug}/{bad}", headers=h).status_code == 404


def test_normal_promo_codes_still_work_and_wrong_codes_unlock_nothing(client, outbox):
    boss = member(client, outbox, "Admin", "admin@hoopsmail.com")
    h = member(client, outbox, "Carlos")
    r = client.post("/api/admin/promos", json={"code": "XMAS-2026", "reward_kind": "credits", "reward_value": 250}, headers=boss)
    assert r.status_code == 201
    before = client.get("/api/auth/me", headers=h).json()["balance"]
    ok = redeem(client, h, "XMAS-2026")
    assert ok.json()["balance"] == before + 250 and "Promo code redeemed" in ok.json()["message"]
    bad = redeem(client, h, "QXZT-4822")                                  # one digit off: just an invalid code
    assert bad.status_code == 400 and "matchup" not in bad.text.lower() and "2k" not in bad.text.lower()
    assert redeem(client, h, "not a code").status_code == 400
    assert client.get("/api/auth/me", headers=h).json()["features"] == []
    # Admins can't make a promo code that collides with the unlock code.
    assert client.post("/api/admin/promos", json={"code": CODE, "reward_kind": "credits", "reward_value": 5}, headers=boss).status_code == 409


def test_works_with_no_server_setting_and_the_setting_is_only_an_extra(client, outbox, monkeypatch):
    h = member(client, outbox, "Carlos")
    assert redeem(client, h, CODE).status_code == 200                       # nothing in the environment
    monkeypatch.setenv("MATCHUPS_UNLOCK_CODE", "ABCD-1234")
    h2 = member(client, outbox, "Caleb")
    assert redeem(client, h2, "abcd-1234").status_code == 200


def test_the_real_code_is_not_written_anywhere_in_the_code():
    root = pathlib.Path(__file__).resolve().parents[2]
    shaped = re.compile(rb"\b[A-Z]{4}-[0-9]{4}\b")
    files = [p for p in root.rglob("*") if p.is_file() and p.suffix in {".py", ".js", ".css", ".html", ".json", ".md", ".cjs"}
             and "venv" not in p.parts and "node_modules" not in p.parts]
    found = {m.decode() for p in files for m in shaped.findall(p.read_bytes())}
    assert found and not [c for c in found if matchups.compare_real(c)]


def test_the_code_is_not_in_any_response(client, outbox):
    h = member(client, outbox, "Carlos")
    redeem(client, h, CODE)
    for path in ("/api/auth/me", "/api/matchups/teams", "/api/promos/mine"):
        assert CODE not in client.get(path, headers=h).text


def test_teams_keep_their_ids_and_tiers(client, outbox):
    h = member(client, outbox, "Carlos")
    redeem(client, h, CODE)
    teams = client.get("/api/matchups/teams", headers=h).json()["teams"]
    assert len(teams) == 30 and sorted(t["id"] for t in teams) == list(range(1, 31))
    by_id = {t["id"]: t for t in teams}
    for name, data in matchmaking.teams.items():
        assert by_id[data["id"]]["tier"] == data["tier"]
    assert by_id[6]["name"] == "Portland Trail Blazers" and by_id[6]["slug"] == "portland-trail-blazers"
    assert all(t["color"].startswith("#") for t in teams)


def test_roll_follows_the_tier_rule(client, outbox):
    h = member(client, outbox, "Carlos")
    redeem(client, h, CODE)
    for _ in range(40):
        a, b = client.post("/api/matchups/roll", json={"balanced": True}, headers=h).json()["teams"]
        assert a["id"] != b["id"] and a["tier"] == b["tier"]
    seen_mixed = False
    for _ in range(60):
        a, b = client.post("/api/matchups/roll", json={"balanced": False}, headers=h).json()["teams"]
        assert a["id"] != b["id"]
        seen_mixed |= a["tier"] != b["tier"]
    assert seen_mixed


def test_photo_list_matches_the_folders():
    """Every listed photo exists, every photo is listed once, folders are real team slugs, names are tidy."""
    import json
    photos = matchups.PHOTOS
    teams = json.loads((photos / "manifest.json").read_text())["teams"]
    slugs = {m[1] for m in matchups.META.values()}
    assert len(slugs) == 30
    folders = {p.name for p in photos.iterdir() if p.is_dir()}
    assert folders <= slugs and set(teams) <= slugs
    listed = set()
    for team, items in teams.items():
        for p in items:
            assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*\.(webp|png)", p["file"]), p["file"]
            assert (photos / team / p["file"]).is_file(), f"{team}/{p['file']} missing"
            assert p["faces"] in ("left", "right", "front") and p["player"].strip()
            assert (team, p["file"]) not in listed
            listed.add((team, p["file"]))
    on_disk = {(f.parent.name, f.name) for f in photos.glob("*/*") if f.suffix in (".webp", ".png", ".jpg")}
    assert on_disk == listed
