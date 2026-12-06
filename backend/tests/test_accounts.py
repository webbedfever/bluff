import pytest
import threading
from datetime import timedelta

from sqlalchemy import select, text, update

import credits
import db as db_module
from account_jobs import run_account_maintenance
from models import AuthSession, CreditTransaction, EmailToken, Notification, User, utcnow
from rate_limit import limiter
from tests.conftest import auth, register, token_from_email, verify


def session():
    return db_module.SessionLocal()


def set_user(user_id, **values):
    with session() as s:
        s.execute(update(User).where(User.id == user_id).values(**values))
        s.commit()


# ---------- Sign-up ----------

def test_register_grants_exactly_300_and_records_it(client):
    token, user = register(client)
    assert user["balance"] == 300
    assert user["verified"] is False
    history = client.get("/api/credits/transactions", headers=auth(token)).json()
    assert [(t["kind"], t["amount"], t["balance_after"]) for t in history["transactions"]] == [("initial", 300, 300)]


def test_passwords_and_tokens_are_never_stored_in_plain_text(client, outbox):
    token, user = register(client, password="Hoops-2026!")
    verify_token = token_from_email(outbox[-1])
    with session() as s:
        stored = s.get(User, user["id"])
        assert stored.password_hash.startswith("$argon2")
        assert "Hoops-2026!" not in stored.password_hash
        assert s.scalar(select(AuthSession).where(AuthSession.token_hash == token)) is None
        assert s.scalar(select(EmailToken).where(EmailToken.token_hash == verify_token)) is None


def test_register_rejects_bad_input_and_duplicates(client):
    register(client)
    cases = [
        ({"email": "not-an-email", "username": "Ok_name", "password": "Longenough1!"}, 422),
        ({"email": "x@hoopsmail.com", "username": "no spaces!", "password": "Longenough1!"}, 422),
        ({"email": "x@hoopsmail.com", "username": "Ok_name", "password": "short"}, 422),
        ({"email": "CARLOS@hoopsmail.com", "username": "Other", "password": "Longenough1!"}, 409),
        ({"email": "x@hoopsmail.com", "username": "carlos", "password": "Longenough1!"}, 409),
        ({"email": "y@hoopsmail.com", "username": "Rich", "password": "Longenough1!", "balance": 999999}, 422),
    ]
    for body, status in cases:
        assert client.post("/api/auth/register", json=body).status_code == status, body


def test_user_ids_are_unique_and_permanent(client, outbox):
    token, user = register(client)
    _, other = register(client, email="b@hoopsmail.com", username="Bea")
    assert user["id"] != other["id"]
    client.patch("/api/auth/username", json={"username": "Carlos2"}, headers=auth(token))
    assert client.get("/api/auth/me", headers=auth(token)).json()["id"] == user["id"]


# ---------- Login ----------

def test_login_logout_and_session_revocation(client):
    register(client)
    assert client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "wrong-pass"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "nobody@hoopsmail.com", "password": "whatever1"}).status_code == 401
    response = client.post("/api/auth/login", json={"email": "Carlos@Hoopsmail.com", "password": "Hoops-2026!"})
    assert response.status_code == 200
    token = response.json()["token"]
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 200
    assert client.post("/api/auth/logout", headers=auth(token)).status_code == 204
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 401
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers=auth("made-up-token")).status_code == 401


def test_expired_session_is_rejected(client):
    token, user = register(client)
    with session() as s:
        s.execute(update(AuthSession).where(AuthSession.user_id == user["id"]).values(expires_at=utcnow() - timedelta(seconds=1)))
        s.commit()
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 401


def test_login_is_rate_limited(client):
    register(client)
    statuses = [
        client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "wrong-pass"}).status_code
        for _ in range(10)
    ]
    assert statuses[:8] == [401] * 8
    assert 429 in statuses[8:]


# ---------- Email verification ----------

def test_verification_link_can_be_opened_again_safely(client, outbox):
    """Gmail's scanner opens links before or after the person: a repeat still says verified."""
    token, _ = register(client)
    raw = token_from_email(outbox[-1])
    first = client.post("/api/auth/verify", json={"token": raw})
    assert first.status_code == 200 and first.json()["already_verified"] is False
    assert client.get("/api/auth/me", headers=auth(token)).json()["verified"] is True
    again = client.post("/api/auth/verify", json={"token": raw})
    assert again.status_code == 200 and again.json()["already_verified"] is True
    notes = client.get("/api/notifications", headers=auth(token)).json()
    items = notes["notifications"] if isinstance(notes, dict) else notes
    assert sum(1 for n in items if n["kind"] == "verified") == 1


def test_older_links_still_work_after_a_resend(client, outbox):
    token, _ = register(client)
    first = token_from_email(outbox[-1])
    assert client.post("/api/auth/resend-verification", headers=auth(token)).status_code == 202
    second = token_from_email(outbox[-1])
    assert first != second
    # Clicking the OLDER email in the thread works.
    assert client.post("/api/auth/verify", json={"token": first}).status_code == 200
    assert client.get("/api/auth/me", headers=auth(token)).json()["verified"] is True
    assert client.post("/api/auth/verify", json={"token": second}).status_code == 200


def test_expired_or_fake_links_are_rejected(client, outbox):
    token, user = register(client)
    raw = token_from_email(outbox[-1])
    assert client.post("/api/auth/verify", json={"token": "x" * 43}).status_code == 400
    with session() as s:
        s.execute(update(EmailToken).where(EmailToken.user_id == user["id"]).values(expires_at=utcnow() - timedelta(seconds=1)))
        s.commit()
    assert client.post("/api/auth/verify", json={"token": raw}).status_code == 400
    assert client.get("/api/auth/me", headers=auth(token)).json()["verified"] is False


def test_messy_database_url_paste_is_cleaned(monkeypatch):
    import db as db_module
    for pasted in [
        "  postgresql://u:p@host.neon.tech/neondb?sslmode=require\n",
        "'postgresql://u:p@host.neon.tech/neondb?sslmode=require'",
        "psql 'postgresql://u:p@host.neon.tech/neondb?sslmode=require'",
        '"postgres://u:p@host.neon.tech/neondb?sslmode=require"',
    ]:
        monkeypatch.setenv("DATABASE_URL", pasted)
        assert db_module.database_url() == "postgresql+psycopg://u:p@host.neon.tech/neondb?sslmode=require"


def test_unverified_users_are_blocked_from_protected_features(client, outbox):
    token, _ = register(client)
    response = client.post("/api/credits/daily", headers=auth(token))
    assert response.status_code == 403
    verify(client, outbox, "carlos@hoopsmail.com")
    assert client.post("/api/credits/daily", headers=auth(token)).status_code == 200


# ---------- 72-hour clean-up ----------

def test_unverified_reminders_then_deletion_at_72_hours(client, outbox):
    token, user = register(client)
    created = utcnow()
    set_user(user["id"], created_at=created)

    assert run_account_maintenance(now=created + timedelta(hours=23))["reminders"] == 0
    first = run_account_maintenance(now=created + timedelta(hours=24, minutes=5))
    assert first["reminders"] == 1
    assert run_account_maintenance(now=created + timedelta(hours=30))["reminders"] == 0  # once only
    assert run_account_maintenance(now=created + timedelta(hours=48, minutes=5))["reminders"] == 1

    titles = [n["title"] for n in client.get("/api/notifications", headers=auth(token)).json()]
    assert "Account deletion in 48 hours" in titles and "Account deletion in 24 hours" in titles

    assert run_account_maintenance(now=created + timedelta(hours=71, minutes=59))["deleted"] == 0
    result = run_account_maintenance(now=created + timedelta(hours=72, minutes=1))
    assert result["deleted"] == 1
    assert any("was deleted" in m.subject for m in outbox)
    with session() as s:
        assert s.get(User, user["id"]) is None
        assert s.scalar(select(CreditTransaction).where(CreditTransaction.user_id == user["id"])) is None
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 401


def test_server_asleep_past_48_hours_sends_one_reminder(client, outbox):
    _, user = register(client)
    created = utcnow()
    set_user(user["id"], created_at=created)
    before = len(outbox)
    result = run_account_maintenance(now=created + timedelta(hours=50))
    assert result["reminders"] == 1 and len(outbox) == before + 1
    assert run_account_maintenance(now=created + timedelta(hours=51))["reminders"] == 0


def test_verified_accounts_are_never_deleted(client, outbox):
    _, user = register(client)
    verify(client, outbox, "carlos@hoopsmail.com")
    set_user(user["id"], created_at=utcnow() - timedelta(days=10))
    assert run_account_maintenance()["deleted"] == 0
    with session() as s:
        assert s.get(User, user["id"]) is not None


# ---------- Daily reward ----------

def test_daily_reward_once_per_20_hours(client, outbox):
    token, user = register(client)
    verify(client, outbox, "carlos@hoopsmail.com")
    assert client.post("/api/credits/daily", headers=auth(token)).json()["user"]["balance"] == 350

    again = client.post("/api/credits/daily", headers=auth(token))
    assert again.status_code == 409 and again.json()["detail"]["available_at"]

    # Logging out and back in does not reset the cooldown.
    client.post("/api/auth/logout", headers=auth(token))
    token = client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"}).json()["token"]
    assert client.post("/api/credits/daily", headers=auth(token)).status_code == 409

    set_user(user["id"], last_daily_reward_at=utcnow() - timedelta(hours=19, minutes=59))
    assert client.post("/api/credits/daily", headers=auth(token)).status_code == 409
    set_user(user["id"], last_daily_reward_at=utcnow() - timedelta(hours=20, minutes=1))
    assert client.post("/api/credits/daily", headers=auth(token)).json()["user"]["balance"] == 400


def test_simultaneous_reward_claims_pay_once(client, outbox):
    token, user = register(client)
    verify(client, outbox, "carlos@hoopsmail.com")
    results = []

    def claim():
        with session() as s:
            u = s.get(User, user["id"])
            try:
                credits.claim_daily_reward(s, u)
                results.append("ok")
            except credits.RewardNotReady:
                results.append("cooldown")
            except Exception as error:  # SQLite may refuse the second writer outright
                results.append(type(error).__name__)

    threads = [threading.Thread(target=claim) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count("ok") == 1, results
    assert client.get("/api/auth/me", headers=auth(token)).json()["balance"] == 350


# ---------- Credits can't be changed by users ----------

def test_users_cannot_change_their_own_credits(client, outbox):
    token, user = register(client)
    verify(client, outbox, "carlos@hoopsmail.com")
    attempts = [
        client.post("/api/admin/users/" + user["id"] + "/credits", json={"amount": 5000}, headers=auth(token)),
        client.get("/api/admin/users/" + user["id"], headers=auth(token)),
        client.patch("/api/auth/username", json={"username": "Carlos", "balance": 9999}, headers=auth(token)),
        client.post("/api/credits/daily", json={"amount": 5000}, headers=auth(token)),
        client.post("/api/admin/users/" + user["id"] + "/credits", json={"amount": 5000}),
    ]
    assert [r.status_code for r in attempts[:2]] == [403, 403]
    assert attempts[2].status_code == 422
    assert attempts[4].status_code == 401
    balance = client.get("/api/auth/me", headers=auth(token)).json()["balance"]
    assert balance == 350  # 300 + the one legitimate daily reward


def test_balance_cannot_go_negative(client):
    _, user = register(client)
    with session() as s:
        try:
            credits.apply_credit(s, user["id"], -301, "wager", "test", "neg-test")
            assert False, "should have raised"
        except credits.InsufficientCredits:
            s.rollback()
    with session() as s:
        # The database itself refuses a negative balance too.
        try:
            s.execute(text("UPDATE users SET balance = -1 WHERE id = :id"), {"id": user["id"]})
            s.commit()
            assert False, "constraint missing"
        except Exception:
            s.rollback()


def test_same_transaction_key_applies_once(client):
    _, user = register(client)
    with session() as s:
        credits.apply_credit(s, user["id"], 100, "winnings", "test", "settle:bet-1")
        s.commit()
    with session() as s:
        try:
            credits.apply_credit(s, user["id"], 100, "winnings", "test", "settle:bet-1")
            assert False
        except credits.DuplicateTransaction:
            s.rollback()
    with session() as s:
        assert s.get(User, user["id"]).balance == 400


# ---------- Admin ----------

def test_admin_can_look_up_grant_and_deduct(client, outbox):
    admin_token, _ = register(client, email="admin@hoopsmail.com", username="Admin")
    verify(client, outbox, "admin@hoopsmail.com")
    user_token, user = register(client, email="p@hoopsmail.com", username="Player")

    looked_up = client.get(f"/api/admin/users/{user['id']}", headers=auth(admin_token)).json()
    assert looked_up["balance"] == 300 and looked_up["username"] == "Player"

    granted = client.post(f"/api/admin/users/{user['id']}/credits", json={"amount": 700, "reason": "testing"}, headers=auth(admin_token))
    assert granted.json()["balance"] == 1000
    deducted = client.post(f"/api/admin/users/{user['id']}/credits", json={"amount": -200}, headers=auth(admin_token))
    assert deducted.json()["balance"] == 800
    too_much = client.post(f"/api/admin/users/{user['id']}/credits", json={"amount": -5000}, headers=auth(admin_token))
    assert too_much.status_code == 400

    kinds = [t["kind"] for t in client.get("/api/credits/transactions", headers=auth(user_token)).json()["transactions"]]
    assert kinds == ["admin_adjustment", "admin_adjustment", "initial"]
    assert client.get("/api/admin/users/nope", headers=auth(admin_token)).status_code == 404


def test_unverified_admin_email_gets_no_admin_access(client):
    token, user = register(client, email="admin@hoopsmail.com", username="Admin")
    assert client.get(f"/api/admin/users/{user['id']}", headers=auth(token)).status_code == 403


# ---------- Usernames ----------

def test_three_username_changes_then_locked(client):
    token, user = register(client)
    register(client, email="b@hoopsmail.com", username="Taken")
    assert client.get("/api/auth/me", headers=auth(token)).json()["username_changes_left"] == 3

    assert client.patch("/api/auth/username", json={"username": "taken"}, headers=auth(token)).status_code == 409
    for i, name in enumerate(["First", "Second", "Third"]):
        response = client.patch("/api/auth/username", json={"username": name}, headers=auth(token))
        assert response.status_code == 200
        assert response.json()["username_changes_left"] == 2 - i
    assert client.patch("/api/auth/username", json={"username": "Fourth"}, headers=auth(token)).status_code == 403
    assert client.get("/api/auth/me", headers=auth(token)).json()["username"] == "Third"

    # The old name is free again for someone else.
    register(client, email="c@hoopsmail.com", username="Carlos")


# ---------- Notifications ----------

def test_notifications_are_private_and_can_be_marked_read(client, outbox):
    a_token, _ = register(client)
    b_token, _ = register(client, email="b@hoopsmail.com", username="Bea")
    a_notes = client.get("/api/notifications", headers=auth(a_token)).json()
    assert a_notes and all("carlos@hoopsmail.com" in n["body"] for n in a_notes if n["kind"] == "verify_pending")
    b_ids = [n["id"] for n in client.get("/api/notifications", headers=auth(b_token)).json()]
    assert not set(b_ids) & {n["id"] for n in a_notes}

    client.post("/api/notifications/read", json={}, headers=auth(a_token))
    assert client.get("/api/auth/me", headers=auth(a_token)).json()["unread_notifications"] == 0
    assert client.get("/api/auth/me", headers=auth(b_token)).json()["unread_notifications"] == 1


# ---------- Persistence across restarts ----------

def test_accounts_survive_a_server_restart(client, outbox, db_url):
    token, user = register(client)
    verify(client, outbox, "carlos@hoopsmail.com")
    client.post("/api/credits/daily", headers=auth(token))

    db_module.get_engine().dispose()
    db_module.init_db(db_url)  # simulates a restart: new engine, same database
    limiter.reset()

    response = client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"})
    me = response.json()["user"]
    assert me["id"] == user["id"] and me["balance"] == 350 and me["verified"] is True
    assert me["daily_reward"]["available"] is False
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 200  # old session still valid


def test_two_browser_sessions_are_independent(new_client, outbox):
    phone, laptop = new_client(), new_client()
    register(phone)
    token_phone = phone.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"}).json()["token"]
    token_laptop = laptop.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"}).json()["token"]
    phone.post("/api/auth/logout", headers=auth(token_phone))
    assert phone.get("/api/auth/me", headers=auth(token_phone)).status_code == 401
    assert laptop.get("/api/auth/me", headers=auth(token_laptop)).status_code == 200


def test_main_app_mounts_account_routes():
    import main
    paths = set(main.app.openapi()["paths"])
    assert {"/api/auth/register", "/api/auth/login", "/api/credits/daily", "/api/admin/users/{user_id}/credits", "/api/health"} <= paths

def test_verification_link_opens_the_page_you_signed_up_on(client, outbox):
    response = client.post("/api/auth/register", json={
        "email": "local@hoopsmail.com", "username": "LocalDev", "password": "Hoops-2026!",
        "app_url": "http://127.0.0.1:5500/frontend/",
    })
    assert response.status_code == 201
    assert "http://127.0.0.1:5500/frontend/#verify:" in outbox[-1].text

    client.post("/api/auth/register", json={
        "email": "page@hoopsmail.com", "username": "PageDev", "password": "Hoops-2026!",
        "app_url": "http://localhost:5501/frontend/index.html",
    })
    assert "http://localhost:5501/frontend/index.html#verify:" in outbox[-1].text

    # Untrusted sites are ignored: the link uses FRONTEND_URL instead.
    client.post("/api/auth/register", json={
        "email": "evil@hoopsmail.com", "username": "Sneaky", "password": "Hoops-2026!",
        "app_url": "https://evil.example.com/",
    })
    assert "https://bluff-e0dp.onrender.com/#verify:" in outbox[-1].text
    assert "evil.example.com" not in outbox[-1].text

    token = response.json()["token"]
    resent = client.post("/api/auth/resend-verification", json={"app_url": "http://127.0.0.1:5500/frontend/"},
                         headers={"Authorization": f"Bearer {token}"})
    assert resent.status_code == 202
    assert "http://127.0.0.1:5500/frontend/#verify:" in outbox[-1].text


# ---------- Next phase: login identifier and username messages ----------

def test_login_accepts_email_or_username(client):
    register(client, password="Hoops-2026!")
    by_email = client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"})
    by_name = client.post("/api/auth/login", json={"email": "CARLOS", "password": "Hoops-2026!"})
    by_name_spaces = client.post("/api/auth/login", json={"email": "  carlos  ", "password": "Hoops-2026!"})
    assert by_email.status_code == by_name.status_code == by_name_spaces.status_code == 200
    assert by_email.json()["user"]["id"] == by_name.json()["user"]["id"]
    wrong = client.post("/api/auth/login", json={"email": "carlos", "password": "nope-nope"})
    assert wrong.status_code == 401
    unknown = client.post("/api/auth/login", json={"email": "ghost_user", "password": "Hoops-2026!"})
    assert unknown.status_code == 401 and unknown.json()["detail"] == wrong.json()["detail"]
    bad_email = client.post("/api/auth/login", json={"email": "@@@", "password": "Hoops-2026!"})
    assert bad_email.status_code == 401


def test_username_errors_say_exactly_what_is_wrong(client):
    def detail(name):
        r = client.post("/api/auth/register", json={"email": "z@hoopsmail.com", "username": name, "password": "Longenough1!"})
        assert r.status_code == 422, name
        return r.json()["detail"]

    assert detail("Big Carlos").startswith("Spaces aren't allowed") and "Big_Carlos" in detail("Big Carlos")
    assert detail("ab") == "Usernames need at least 3 characters."
    assert "at most 20" in detail("a" * 25)
    assert "Remove: ! @" in detail("hey!@you")
    token, _ = register(client)
    r = client.patch("/api/auth/username", json={"username": "new name"}, headers=auth(token))
    assert r.status_code == 422 and r.json()["detail"].startswith("Spaces aren't allowed")


def test_daily_reward_is_never_claimed_by_login_or_profile(client, outbox):
    token, _ = register(client)
    verify(client, outbox, "carlos@hoopsmail.com")
    client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"})
    me = client.get("/api/auth/me", headers=auth(token)).json()
    assert me["daily_reward"]["available"] is True and me["daily_reward"]["last_claimed_at"] is None
    first = client.post("/api/credits/daily", headers=auth(token))
    assert first.status_code == 200
    second = client.post("/api/credits/daily", headers=auth(token))
    assert second.status_code == 409
    me = client.get("/api/auth/me", headers=auth(token)).json()
    assert me["daily_reward"]["available"] is False
    assert me["daily_reward"]["available_at"] and me["daily_reward"]["last_claimed_at"]


# ---------- password rules ----------

@pytest.mark.parametrize("password, missing", [
    ("short1!A", []),
    ("alllowercase1!", ["upper"]),
    ("ALLUPPERCASE1!", ["lower"]),
    ("NoNumbers!!", ["number"]),
    ("NoSymbols123", ["symbol"]),
    ("Ab1!", ["length"]),
    ("abcdefgh", ["upper", "number", "symbol"]),
])
def test_sign_up_enforces_password_rules(client, password, missing):
    response = client.post("/api/auth/register", json={"email": "rules@hoopsmail.com", "username": "Rules", "password": password})
    if not missing:
        assert response.status_code == 201, response.text
        return
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "weak_password" and detail["missing"] == missing
    assert detail["message"].startswith("Your password needs ")


def test_old_weak_password_still_logs_in(client):
    """Accounts made before the rules keep working; only new passwords are checked."""
    from security import hash_password
    from models import User
    register(client)
    with db_module.SessionLocal() as db:
        user = db.query(User).filter_by(email="carlos@hoopsmail.com").one()
        user.password_hash = hash_password("oldweakpass")
        db.commit()
    assert client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "oldweakpass"}).status_code == 200


def test_change_password(client, new_client):
    token, _ = register(client)
    other = new_client().post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"}).json()["token"]
    url = "/api/auth/password"
    wrong = client.post(url, json={"current_password": "nope", "new_password": "Better-pass9"}, headers=auth(token))
    assert wrong.status_code == 403 and wrong.json()["detail"]["code"] == "wrong_password"
    weak = client.post(url, json={"current_password": "Hoops-2026!", "new_password": "weakpass"}, headers=auth(token))
    assert weak.status_code == 422 and weak.json()["detail"]["missing"] == ["upper", "number", "symbol"]
    same = client.post(url, json={"current_password": "Hoops-2026!", "new_password": "Hoops-2026!"}, headers=auth(token))
    assert same.status_code == 422
    assert client.post(url, json={"current_password": "Hoops-2026!", "new_password": "Better-pass9"}, headers=auth(token)).status_code == 200
    # This browser stays signed in; the other one is signed out.
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 200
    assert client.get("/api/auth/me", headers=auth(other)).status_code == 401
    assert client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Hoops-2026!"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "carlos@hoopsmail.com", "password": "Better-pass9"}).status_code == 200
    assert client.post(url, json={"current_password": "x", "new_password": "Better-pass9"}).status_code == 401
