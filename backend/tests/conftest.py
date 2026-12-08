import os
import re
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

import db as db_module  # noqa: E402
import email_service  # noqa: E402
from accounts import router as accounts_router  # noqa: E402
from rate_limit import limiter  # noqa: E402


@pytest.fixture()
def db_url(tmp_path):
    """SQLite by default; set TEST_DATABASE_URL to run the same tests on Postgres."""
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        return f"sqlite:///{tmp_path / 'test.db'}"
    from sqlalchemy import create_engine
    import models  # noqa: F401
    engine = create_engine(url.replace("postgresql://", "postgresql+psycopg://", 1))
    db_module.Base.metadata.drop_all(engine)
    engine.dispose()
    return url


@pytest.fixture()
def outbox():
    provider = email_service.ConsoleEmailProvider()
    email_service.set_email_provider(provider)
    yield provider.sent
    email_service.set_email_provider(None)


@pytest.fixture()
def app(db_url, outbox, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@hoopsmail.com")
    monkeypatch.setenv("FRONTEND_URL", "https://bluff-e0dp.onrender.com")
    db_module.init_db(db_url)
    limiter.reset()
    test_app = FastAPI()
    test_app.include_router(accounts_router)
    yield test_app
    db_module.get_engine().dispose()


@pytest.fixture()
def client(app):
    return TestClient(app)


@pytest.fixture()
def new_client(app):
    """A separate browser session against the same server."""
    return lambda: TestClient(app)


def token_from_email(message):
    match = re.search(r"#verify:([A-Za-z0-9_\-]+)", message.text)
    assert match, message.text
    return match.group(1)


def register(client, email="carlos@hoopsmail.com", username="Carlos", password="Hoops-2026!"):
    response = client.post("/api/auth/register", json={"email": email, "username": username, "password": password})
    assert response.status_code == 201, response.text
    data = response.json()
    return data["token"], data["user"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def verify(client, outbox, email):
    message = [m for m in outbox if m.to == email and "Verify" in m.subject][-1]
    response = client.post("/api/auth/verify", json={"token": token_from_email(message)})
    assert response.status_code == 200, response.text

def without_closer(caption):
    """A post without the short reaction line Bluff's voice may add at the end (sportsroom/voice.py).
    Reactions never contain numbers, so a last paragraph with no digits is the reaction."""
    parts = str(caption).split("\n\n")
    if len(parts) > 1 and not re.search(r"\d", parts[-1]) and len(parts[-1]) <= 60:
        parts = parts[:-1]
    return "\n\n".join(parts)
