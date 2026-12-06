"""Protections added after load testing."""
import asyncio
import threading
import time

import requests
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from concurrency import ConcurrencyLimit
from tests.conftest import auth, register


def test_requests_beyond_the_limit_wait_then_get_a_quick_503_with_cors():
    app = FastAPI()
    release = threading.Event()

    @app.get("/slow")
    def slow():
        release.wait(5)
        return {"ok": True}

    app.add_middleware(ConcurrencyLimit, limit=1, queue_seconds=0.3)
    app.add_middleware(CORSMiddleware, allow_origins=["https://bluff-e0dp.onrender.com"], allow_methods=["*"], allow_headers=["*"])
    client = TestClient(app)
    results = {}
    first = threading.Thread(target=lambda: results.setdefault("first", client.get("/slow")))
    first.start()
    time.sleep(0.2)
    started = time.time()
    busy = client.get("/slow", headers={"Origin": "https://bluff-e0dp.onrender.com"})
    assert busy.status_code == 503 and time.time() - started < 2
    assert busy.headers.get("access-control-allow-origin") == "https://bluff-e0dp.onrender.com"   # no "Failed to fetch"
    assert "busy" in busy.json()["detail"]
    release.set(); first.join()
    assert results["first"].status_code == 200
    assert client.get("/slow").status_code == 200          # free again


def test_games_list_is_built_once_and_answers_not_modified(monkeypatch):
    import main
    monkeypatch.setattr(main, "games_cache", [{"id": "1", "status_state": "in_progress", "home_abbreviation": "MEM"}])
    main._games_json["stale"] = True
    client = TestClient(main.app)
    first = client.get("/api/games")
    assert first.status_code == 200 and first.json()[0]["home_abbreviation"] == "MEM"
    etag = first.headers["etag"]
    again = client.get("/api/games", headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.content == b""
    main.games_cache[:] = [{"id": "2"}]
    main._games_json["stale"] = True                         # what fetch_games does after a refresh
    changed = client.get("/api/games", headers={"If-None-Match": etag})
    assert changed.status_code == 200 and changed.json() == [{"id": "2"}]


def test_debug_routes_that_call_paid_apis_are_admin_only(app, client, monkeypatch):
    import main
    calls = []
    monkeypatch.setattr(requests, "get", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(RuntimeError("blocked")))
    main_client = TestClient(main.app)
    token, _ = register(client)
    for path in ("/api/provider-status", "/api/games/test", "/api/standings/test", "/api/players/test", "/api/players/stats-test",
                 "/api/lineups/test", "/api/player-props/test", "/api/players/1/stats-test", "/api/players/1/stats"):
        assert main_client.get(path).status_code == 401, path
        assert main_client.get(path, headers=auth(token)).status_code == 403, path
    assert calls == []
