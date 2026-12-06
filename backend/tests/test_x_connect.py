"""Connecting Bluff's X account (OAuth 2.0 + PKCE) and publishing a story as a text-only post.

X itself is faked at the HTTP layer, so this exercises the real token exchange, refresh-token
rotation, and text-only posts (no media upload, no media.write scope).
"""

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import db as db_module
from sportsroom import config, xclient
from tests.test_groups import user
from tests.test_sportsroom import ROLE, app, approved_story, client, drafted  # noqa: F401  (fixtures)


def another_approved(client, boss, game_id):
    drafted((ROLE,), {"game_id": game_id})
    sid = client.get("/api/studio/stories?status=draft", headers=boss).json()["stories"][0]["id"]
    assert client.post(f"/api/studio/stories/{sid}/decision", json={"action": "approve"}, headers=boss).status_code == 200
    return sid


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeXHTTP:
    """Just enough of api.x.com to sign in, refresh and post. Any media upload is a test failure."""

    def __init__(self):
        self.verifier_ok = None
        self.issued = 0
        self.uploads, self.posts, self.token_calls, self.revoked = [], [], [], []
        self.valid_access, self.valid_refresh = set(), set()
        self.scope = xclient.SCOPES
        self.username = "bluffsportsapp"

    def _tokens(self):
        self.issued += 1
        a, r = f"access{self.issued}", f"refresh{self.issued}"
        self.valid_access.add(a)
        self.valid_refresh.add(r)
        return {"token_type": "bearer", "access_token": a, "refresh_token": r, "expires_in": 7200, "scope": self.scope}

    def post(self, url, data=None, json=None, files=None, headers=None, timeout=None, **kw):
        headers = headers or {}
        if url.endswith("/2/oauth2/token"):
            self.token_calls.append((data, headers))
            basic = base64.b64decode(headers["Authorization"].split()[1]).decode()
            assert basic == "cid:csecret"                       # confidential client: Basic auth
            if data["grant_type"] == "authorization_code":
                challenge = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).decode().rstrip("=")
                if data["code"] != "good-code" or challenge != self.expected_challenge:
                    return Resp(400, {"error": "invalid_request"})
                return Resp(200, self._tokens())
            if data["refresh_token"] not in self.valid_refresh:
                return Resp(400, {"error": "invalid_request"})
            self.valid_refresh.discard(data["refresh_token"])   # X rotates refresh tokens
            return Resp(200, self._tokens())
        if url.endswith("/2/oauth2/revoke"):
            self.revoked.append(data["token"])
            return Resp(200, {"revoked": True})
        token = headers.get("Authorization", "").removeprefix("Bearer ")
        if token not in self.valid_access:
            return Resp(401, {"title": "Unauthorized"})
        if url.endswith("/2/media/upload"):
            raise AssertionError("Bluff posts are text-only: nothing may be uploaded")
        if url.endswith("/2/tweets"):
            json = json or __import__("json").loads(data)
            self.posts.append(json)
            return Resp(201, {"data": {"id": str(1000 + len(self.posts)), "text": json["text"]}})
        raise AssertionError(url)

    def get(self, url, headers=None, params=None, timeout=None, **kw):
        if url.endswith("/2/users/me"):
            assert headers["Authorization"].removeprefix("Bearer ") in self.valid_access
            return Resp(200, {"data": {"id": "42", "username": self.username}})
        raise AssertionError(url)


@pytest.fixture()
def fakex(monkeypatch):
    fake = FakeXHTTP()
    monkeypatch.setattr(xclient.requests, "post", fake.post)
    monkeypatch.setattr(xclient.requests, "get", fake.get)
    monkeypatch.setenv("X_CLIENT_ID", "cid")
    monkeypatch.setenv("X_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("X_ACCOUNT_HANDLE", "bluffsportsapp")
    monkeypatch.setenv("FRONTEND_URL", "https://bluffsports.app")
    for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET", "X_OAUTH2_REFRESH_TOKEN", "X_REDIRECT_URI"):
        monkeypatch.delenv(k, raising=False)
    return fake


def connect(client, boss, fake, code="good-code"):
    r = client.post("/api/studio/x/connect", headers=boss)
    assert r.status_code == 200
    q = parse_qs(urlparse(r.json()["url"]).query)
    assert r.json()["url"].startswith("https://x.com/i/oauth2/authorize?")
    assert q["scope"] == [xclient.SCOPES] and q["code_challenge_method"] == ["S256"] and q["client_id"] == ["cid"]
    assert q["redirect_uri"] == [r.json()["callback_url"]]
    fake.expected_challenge = q["code_challenge"][0]
    return client.get("/api/studio/x/callback", params={"code": code, "state": q["state"][0]}, follow_redirects=False), q["state"][0]


def test_connect_then_publish_a_text_only_post(client, outbox, fakex):  # noqa: F811
    boss = user(TestClient(client.app), outbox, "Admin")
    plain = user(TestClient(client.app), outbox, "Fan")
    assert client.post("/api/studio/x/connect", headers=plain).status_code == 403          # admins only
    status = client.get("/api/studio/x", headers=boss).json()
    assert status["connected"] is False and status["can_connect"] is True

    r, state = connect(client, boss, fakex)
    assert r.status_code == 303 and r.headers["location"] == "https://bluffsports.app/#studio?x=connected&account=bluffsportsapp"
    status = client.get("/api/studio/x", headers=boss).json()
    assert status["connected"] and status["auth"] == "oauth2" and status["account"] == "bluffsportsapp"
    assert "media.write" not in xclient.SCOPES and status["handle_mismatch"] is False
    assert "access" not in json.dumps(status) and "refresh" not in json.dumps(status)     # tokens never leave the server
    # The state is single use.
    again = client.get("/api/studio/x/callback", params={"code": "good-code", "state": state}, follow_redirects=False)
    assert "x=error" in again.headers["location"]

    sid = approved_story(client, boss)
    r = client.post(f"/api/studio/stories/{sid}/publish", json={}, headers=boss)
    assert r.status_code == 200 and r.json()["status"] == "published"
    assert r.json()["x_url"] == "https://x.com/bluffsportsapp/status/1001"
    assert fakex.uploads == [] and "media" not in fakex.posts[0] and fakex.posts[0]["text"]
    assert "http" not in fakex.posts[0]["text"]

    # Two hours later the access token has expired: Bluff refreshes, saves the rotated token, and posts again.
    with db_module.SessionLocal() as db:
        saved = config.get_setting(db, "x_oauth2")
        saved["expires_at"] = time.time() - 5
        config.put_setting(db, "x_oauth2", saved)
        db.commit()
        old_refresh = saved["refresh_token"]
    sid2 = another_approved(client, boss, "778")
    assert client.post(f"/api/studio/stories/{sid2}/publish", json={}, headers=boss).status_code == 200
    with db_module.SessionLocal() as db:
        saved = config.get_setting(db, "x_oauth2")
        assert saved["refresh_token"] != old_refresh and saved["username"] == "bluffsportsapp"
    assert len(fakex.posts) == 2 and "media" not in fakex.posts[1]

    # Disconnect revokes and forgets; publishing then needs a new connection.
    assert client.post("/api/studio/x/disconnect", headers=boss).json()["connected"] is False
    assert fakex.revoked


def test_bad_state_cancel_and_wrong_account(client, outbox, fakex):  # noqa: F811
    boss = user(TestClient(client.app), outbox, "Admin")
    forged = client.get("/api/studio/x/callback", params={"code": "good-code", "state": "made-up"}, follow_redirects=False)
    assert "x=error" in forged.headers["location"] and not fakex.token_calls        # never exchanged
    r = client.get("/api/studio/x/callback", params={"error": "access_denied"}, follow_redirects=False)
    assert "x=error" in r.headers["location"]
    r, _ = connect(client, boss, fakex, code="wrong-code")
    assert "x=error" in r.headers["location"]
    assert client.get("/api/studio/x", headers=boss).json()["connected"] is False
    fakex.username = "carlos_personal"
    r, _ = connect(client, boss, fakex)
    status = client.get("/api/studio/x", headers=boss).json()
    assert status["connected"] and status["handle_mismatch"] is True                  # flagged in the Studio
