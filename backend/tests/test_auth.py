import pytest
from fastapi.testclient import TestClient

from backend import app as api
from engine.shared import auth, config

pytestmark = pytest.mark.real_auth
CSRF = {"X-Requested-With": "affluense"}
PASSWORD = "correct-horse-1"


def _client():
    return TestClient(api.app, base_url="https://testserver")         # the session cookie is Secure


def _login(client, email, password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password}, headers=CSRF)


@pytest.fixture
def users():
    return {role: auth.create_user(f"{role}@bank.test", PASSWORD, role) for role in auth.ROLES}


def test_passwords_are_salted_scrypt_hashes():
    stored = auth.hash_password(PASSWORD)

    assert stored.startswith("scrypt$") and PASSWORD not in stored
    assert stored != auth.hash_password(PASSWORD)
    assert auth.verify_password(PASSWORD, stored) and not auth.verify_password("wrong-password", stored)


def test_everything_needs_sign_in_except_health():
    client = _client()

    assert client.get("/api/health").status_code == 200
    for path in ("/api/runs", "/api/leads", "/api/watch", "/api/auth/me", "/api/person?name=Asha"):
        assert client.get(path).status_code == 401, path
    assert client.post("/api/chat", json={"question": "hi there"}, headers=CSRF).status_code == 401


def test_login_sets_a_secure_http_only_cookie_and_logout_ends_the_session(users):
    client = _client()

    signed_in = _login(client, "RM@bank.test")                         # email is case-insensitive
    cookie = signed_in.headers["set-cookie"].lower()

    assert signed_in.status_code == 200 and signed_in.json()["user"]["role"] == "rm"
    assert "password" not in str(signed_in.json())
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert client.get("/api/auth/me").json()["user"]["email"] == "rm@bank.test"
    assert client.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_wrong_passwords_lock_the_account_and_unknown_emails_look_the_same(users):
    client = _client()

    for _ in range(auth.MAX_FAILURES):
        assert _login(client, "rm@bank.test", "wrong-password").status_code == 401
    locked = _login(client, "rm@bank.test")

    assert locked.status_code == 401 and "Too many failed sign-ins" in locked.json()["detail"]
    assert _login(client, "nobody@bank.test").json()["detail"] == "Incorrect email or password."


def test_state_changes_need_the_csrf_header(users):
    client = _client()
    _login(client, "admin@bank.test")

    assert client.post("/api/auth/logout").status_code == 403
    assert client.post("/api/auth/login", json={"email": "admin@bank.test", "password": PASSWORD}).status_code == 403
    assert client.get("/api/auth/me").status_code == 200                # still signed in


def test_roles_gate_logs_audit_users_and_feed_polling(users):
    rm = _client()
    _login(rm, "rm@bank.test")
    manager = _client()
    _login(manager, "manager@bank.test")

    for path in ("/api/logs/runs", "/api/reviews", "/api/audit", "/api/users"):
        assert rm.get(path).status_code == 403, path
    assert rm.post("/api/watch/poll", headers=CSRF).status_code == 403
    assert rm.get("/api/leads").status_code == 200
    assert manager.get("/api/logs/runs").status_code == 200
    assert manager.get("/api/audit").status_code == 200
    assert manager.get("/api/users").status_code == 403


def test_admin_manages_users_and_disabling_signs_them_out(users):
    admin = _client()
    _login(admin, "admin@bank.test")

    created = admin.post("/api/users", json={"email": "new@bank.test", "password": "long-enough-pw"}, headers=CSRF)
    too_short = admin.post("/api/users", json={"email": "x@bank.test", "password": "short"}, headers=CSRF)
    newbie = _client()
    assert created.status_code == 200 and created.json()["role"] == "rm"
    assert too_short.status_code == 422
    assert _login(newbie, "new@bank.test", "long-enough-pw").status_code == 200

    assert admin.post(f"/api/users/{created.json()['id']}", json={"active": False}, headers=CSRF).status_code == 200
    assert newbie.get("/api/auth/me").status_code == 401
    assert admin.post(f"/api/users/{users['admin']['id']}", json={"role": "rm"}, headers=CSRF).status_code == 422
    actions = {row["action"] for row in admin.get("/api/audit").json()["rows"]}
    assert {"login", "user_create", "user_update"} <= actions


def test_daily_chat_limit_per_user(users, monkeypatch):
    monkeypatch.setattr(config, "LIMIT_CHATS_PER_DAY", 1)
    monkeypatch.setattr(api.chat, "answer", lambda *a, **k: {"answer": "ok"})
    client = _client()
    _login(client, "rm@bank.test")

    first = client.post("/api/chat", json={"question": "hello there"}, headers=CSRF)
    second = client.post("/api/chat", json={"question": "hello again"}, headers=CSRF)

    assert first.status_code == 200
    assert second.status_code == 429 and "Daily limit" in second.json()["detail"]
    assert client.get("/api/auth/me").json()["usage"]["chat"] == {"used": 1, "limit": 1}


def test_first_admin_is_created_only_when_there_are_no_users():
    assert auth.ensure_admin("boss@bank.test", "long-enough-pw") is True
    assert auth.ensure_admin("other@bank.test", "long-enough-pw") is False
    assert [(u["email"], u["role"]) for u in auth.list_users()] == [("boss@bank.test", "admin")]
