"""Admin GUI authentication / authorization (src.gui_auth + the auth routes)."""

import asyncio
import base64
import dataclasses
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import itsdangerous
import pytest
from authlib.integrations.base_client.errors import MismatchingStateError, OAuthError
from fastapi.testclient import TestClient
from gui_testlib import (
    BEARER,
    SAME,
    TOKEN,
    FakeProvider,
    logged_in,
    make_app,
    oauth_app,
    oauth_login,
    settings,
)
from starlette.datastructures import Headers

from src import db, gui, gui_auth
from src.gui_auth import AuthSettings, OAuthSettings

ADMIN_GET = "/api/watches"


def queued_scans() -> int:
    return db.count_scans(status="queued")


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value", [None, "", "   ", "dev-secret-change-me"])
def test_unusable_secret_key_becomes_random_per_process(value):
    env = {} if value is None else {"SECRET_KEY": value}
    first = AuthSettings.from_env(env)
    second = AuthSettings.from_env(env)
    assert first.secret_key_ephemeral is True
    assert first.secret_key != second.secret_key
    assert len(first.secret_key) >= 32
    assert any("SECRET_KEY" in warning for warning in first.warnings)


def test_short_secret_key_is_used_with_a_warning():
    loaded = AuthSettings.from_env({"SECRET_KEY": "short-key"})
    assert loaded.secret_key == "short-key"
    assert loaded.secret_key_ephemeral is False
    assert any("shorter than 32" in warning for warning in loaded.warnings)
    strong = AuthSettings.from_env({"SECRET_KEY": "x" * 40})
    assert strong.warnings == ()


def test_settings_parsing():
    loaded = AuthSettings.from_env(
        {
            "SECRET_KEY": "x" * 40,
            "ADMIN_TOKEN": " short ",
            "OAUTH_ADMIN_GROUPS": "Admins, ops ,,",
            "SESSION_COOKIE_SECURE": "true",
            "SESSION_MAX_AGE_SECONDS": "99999999",
            "GUI_TRUSTED_ORIGINS": "https://Admin.Example.com:443, nonsense",
        }
    )
    assert loaded.admin_token == "short"
    assert loaded.admin_groups == frozenset({"admins", "ops"})
    assert loaded.cookie_secure is True
    assert loaded.session_max_age == gui_auth.MAX_SESSION_MAX_AGE
    assert loaded.trusted_origins == frozenset({"https://admin.example.com"})
    text = " ".join(loaded.warnings)
    assert "ADMIN_TOKEN is shorter" in text
    assert "SESSION_MAX_AGE_SECONDS" in text
    assert "nonsense" in text
    defaults = AuthSettings.from_env(
        {"SECRET_KEY": "x" * 40, "SESSION_COOKIE_SECURE": "maybe"}
    )
    assert defaults.cookie_secure is False
    assert defaults.session_max_age == gui_auth.DEFAULT_SESSION_MAX_AGE
    assert defaults.admin_token is None
    assert any("not a boolean" in w for w in defaults.warnings)


def test_partial_oauth_configuration_is_disabled_with_a_warning():
    loaded = AuthSettings.from_env({"SECRET_KEY": "x" * 40, "OAUTH_CLIENT_ID": "id"})
    assert loaded.oauth is None
    assert any("OAuth is disabled" in w for w in loaded.warnings)


def test_oauth_settings_are_passed_to_authlib():
    env = {
        "SECRET_KEY": "x" * 40,
        "OAUTH_CLIENT_ID": "cid",
        "OAUTH_CLIENT_SECRET": "csecret",
        "OAUTH_AUTHORIZE_URL": "https://idp.example.com/authorize",
        "OAUTH_TOKEN_URL": "https://idp.example.com/token",
        "OAUTH_USERINFO_URL": "https://idp.example.com/userinfo",
        "OAUTH_JWKS_URI": "https://idp.example.com/jwks",
        "OAUTH_ISSUER": "https://idp.example.com",
        "OAUTH_REDIRECT_URI": "https://gui.example.com/auth",
        "OAUTH_TIMEOUT_SECONDS": "7",
        "OAUTH_SCOPE": "openid email",
    }
    loaded = AuthSettings.from_env(env)
    assert loaded.oauth.redirect_uri == "https://gui.example.com/auth"
    assert loaded.oauth.timeout == 7.0
    assert loaded.oauth.scope == "openid email"
    # the redirect URI's origin is trusted for CSRF checks
    assert "https://gui.example.com" in loaded.trusted_origins
    client = gui_auth.get_oauth_client(gui_auth.build_oauth_registry(loaded))
    assert client is not None
    assert client.server_metadata["jwks_uri"] == "https://idp.example.com/jwks"
    assert client.server_metadata["userinfo_endpoint"] == (
        "https://idp.example.com/userinfo"
    )
    assert client.server_metadata["issuer"] == "https://idp.example.com"
    assert client.client_kwargs["timeout"] == 7.0
    assert client.client_kwargs["code_challenge_method"] == "S256"
    assert not any("ID tokens" in w for w in loaded.warnings)


def test_openid_scope_without_jwks_or_discovery_warns():
    env = {
        "SECRET_KEY": "x" * 40,
        "OAUTH_CLIENT_ID": "cid",
        "OAUTH_CLIENT_SECRET": "csecret",
        "OAUTH_AUTHORIZE_URL": "https://idp.example.com/authorize",
        "OAUTH_TOKEN_URL": "https://idp.example.com/token",
        "OAUTH_REDIRECT_URI": "not a url",
    }
    loaded = AuthSettings.from_env(env)
    assert loaded.oauth is not None
    assert loaded.oauth.redirect_uri is None
    text = " ".join(loaded.warnings)
    assert "ID tokens" in text
    assert "OAUTH_REDIRECT_URI" in text


OAUTH_ENV = {
    "SECRET_KEY": "x" * 40,
    "OAUTH_CLIENT_ID": "cid",
    "OAUTH_CLIENT_SECRET": "csecret",
    "OAUTH_SERVER_METADATA_URL": "https://idp.example.com/.well-known/openid",
}


def test_oauth_without_a_redirect_uri_warns_about_proxies():
    loaded = AuthSettings.from_env(OAUTH_ENV)
    assert loaded.oauth is not None and loaded.oauth.redirect_uri is None
    assert gui_auth.OAUTH_REDIRECT_WARNING in loaded.warnings
    configured = AuthSettings.from_env(
        {**OAUTH_ENV, "OAUTH_REDIRECT_URI": "https://admin.example.com/auth"}
    )
    assert configured.warnings == ()
    ignored = AuthSettings.from_env({**OAUTH_ENV, "OAUTH_REDIRECT_URI": "/auth"})
    assert gui_auth.OAUTH_REDIRECT_WARNING in ignored.warnings


def test_the_gui_warnings_reach_the_system_page():
    loaded = AuthSettings.from_env({**OAUTH_ENV, "ADMIN_TOKEN": TOKEN})
    app = make_app(loaded, oauth_registry=SimpleNamespace())
    system = TestClient(app).get("/api/system", headers=BEARER).json()
    assert gui_auth.OAUTH_REDIRECT_WARNING in system["config_warnings"]


@pytest.mark.parametrize(
    ("value", "max_age", "expected", "warning"),
    [
        (None, None, 7200.0, None),
        ("0", None, 0.0, None),
        ("600", None, 600.0, None),
        ("3600.7", None, 3600.0, None),
        ("60", None, 300.0, "outside 300..43200"),
        ("-5", None, 300.0, "outside 300..43200"),
        ("999999", None, 43200.0, "outside 300..43200"),
        ("7200", "3600", 3600.0, "outside 300..3600"),
        (None, "1800", 1800.0, None),
        ("soon", None, 7200.0, "is not a number"),
        ("inf", None, 7200.0, "is not a number"),
        ("nan", None, 7200.0, "is not a number"),
    ],
)
def test_session_idle_timeout_setting(value, max_age, expected, warning):
    env = {"SECRET_KEY": "x" * 40}
    if value is not None:
        env["SESSION_IDLE_TIMEOUT_SECONDS"] = value
    if max_age is not None:
        env["SESSION_MAX_AGE_SECONDS"] = max_age
    loaded = AuthSettings.from_env(env)
    assert loaded.session_idle_timeout == expected
    idle = [w for w in loaded.warnings if "SESSION_IDLE_TIMEOUT_SECONDS" in w]
    if warning is None:
        assert idle == []
    else:
        (text,) = idle
        assert warning in text


# ---------------------------------------------------------------------------
# Cookies cannot be forged into admin
# ---------------------------------------------------------------------------
def _signed_cookie(key, payload):
    data = base64.b64encode(json.dumps(payload).encode())
    return itsdangerous.TimestampSigner(key).sign(data).decode()


def test_cookie_forged_with_the_old_public_default_key_is_rejected():
    app = make_app(AuthSettings.from_env({"ADMIN_TOKEN": TOKEN}))
    client = TestClient(app)
    forged = _signed_cookie("dev-secret-change-me", {"is_admin": True})
    client.cookies.set(gui_auth.SESSION_COOKIE_NAME, forged)
    assert client.get(ADMIN_GET).status_code == 401
    assert client.get("/api/me").json()["is_admin"] is False
    assert client.post("/api/scans", json={}, headers=SAME).status_code == 401
    assert queued_scans() == 0


def test_authorization_is_never_read_from_the_cookie():
    # Even with the real key, a cookie that just *claims* a session is anonymous.
    client = TestClient(make_app())
    payload = {"v": gui_auth.SESSION_VERSION, "sid": "made-up", "is_admin": True}
    client.cookies.set(gui_auth.SESSION_COOKIE_NAME, _signed_cookie("k" * 40, payload))
    me = client.get("/api/me")
    assert me.json()["is_admin"] is False
    # the stale session is dropped from the cookie
    assert gui_auth.SESSION_COOKIE_NAME + "=null" in me.headers["set-cookie"]
    assert client.get(ADMIN_GET).status_code == 401


# ---------------------------------------------------------------------------
# Bearer token
# ---------------------------------------------------------------------------
def test_bearer_token_matrix():
    client = TestClient(make_app())
    assert client.get(ADMIN_GET).status_code == 401
    assert client.get(ADMIN_GET).headers["www-authenticate"] == "Bearer"
    assert client.get(ADMIN_GET, headers=BEARER).status_code == 200
    assert client.get("/api/me", headers=BEARER).json()["auth"] == "bearer"
    wrong = client.get(ADMIN_GET, headers={"Authorization": "Bearer nope"})
    assert wrong.status_code == 401
    assert wrong.json() == {"detail": "Token non valido"}
    empty = client.get(ADMIN_GET, headers={"Authorization": "Bearer "})
    assert empty.status_code == 401
    # a wrong bearer token never falls back to a valid session cookie
    client.post("/login", json={"token": TOKEN}, headers=SAME)
    assert client.get(ADMIN_GET).status_code == 200
    mixed = client.get(ADMIN_GET, headers={"Authorization": "Bearer nope"})
    assert mixed.status_code == 401


def test_query_string_token_is_not_accepted():
    client = TestClient(make_app())
    assert client.get(f"{ADMIN_GET}?token={TOKEN}").status_code == 401


def test_other_authorization_schemes_are_ignored():
    client = TestClient(make_app())
    basic = {"Authorization": "Basic dXNlcjpwYXNz"}
    assert client.get(ADMIN_GET, headers=basic).status_code == 401
    client.post("/login", json={"token": TOKEN}, headers=SAME)
    assert client.get(ADMIN_GET, headers=basic).status_code == 200


def test_bearer_header_is_ignored_when_token_auth_is_disabled():
    provider = FakeProvider(
        {"sub": "u", "email": "a@example.com", "email_verified": True}
    )
    db.add_user(email="a@example.com", role="admin")
    client, _ = oauth_login(oauth_app(provider, admin_token=None))
    assert client.get(ADMIN_GET, headers=BEARER).status_code == 200


def test_failed_token_attempts_are_throttled():
    app = make_app()
    app.state.gui.limiter = gui_auth.FailureLimiter(max_failures=3, window_seconds=60)
    client = TestClient(app)
    for _ in range(3):
        bad = client.post("/login", json={"token": "bad"}, headers=SAME)
        assert bad.status_code == 401
    blocked = client.post("/login", json={"token": "bad"}, headers=SAME)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
    assert "riprova tra" in blocked.json()["detail"]
    wrong_bearer = client.get(ADMIN_GET, headers={"Authorization": "Bearer x"})
    assert wrong_bearer.status_code == 429
    # A long ADMIN_TOKEN cannot be guessed: its owner is never locked out
    assert client.get(ADMIN_GET, headers=BEARER).status_code == 200
    assert client.post("/login", json={"token": TOKEN}, headers=SAME).status_code == 200


def test_a_short_token_stays_throttled_before_it_is_compared():
    short = "short-token"
    app = make_app(settings(admin_token=short))
    app.state.gui.limiter = gui_auth.FailureLimiter(max_failures=3, window_seconds=60)
    client = TestClient(app)
    for _ in range(3):
        client.post("/login", json={"token": "bad"}, headers=SAME)
    assert client.post("/login", json={"token": short}, headers=SAME).status_code == 429
    app.state.gui.limiter.reset("testclient")
    assert client.post("/login", json={"token": short}, headers=SAME).status_code == 200


def test_failure_limiter_window_and_shared_budget(caplog):
    now = [1000.0]
    limiter = gui_auth.FailureLimiter(
        max_failures=2, window_seconds=10, max_keys=2, clock=lambda: now[0]
    )
    limiter.record_failure("a")
    assert limiter.retry_after("a") is None
    limiter.record_failure("a")
    assert limiter.retry_after("a") == pytest.approx(10)
    now[0] += 10.5
    assert limiter.retry_after("a") is None
    for key in ("b", "c", "d"):
        limiter.record_failure(key)
    assert len(limiter._failures) == 2  # bounded memory
    shared = gui_auth.FailureLimiter(
        max_failures=3, max_total_failures=5, window_seconds=60, clock=lambda: now[0]
    )
    for number in range(5):
        shared.record_failure(f"198.51.100.{number}")
    assert "token logins are paused" in caplog.text
    assert shared.retry_after("198.51.100.99") is not None


def test_rotating_spoofed_forwarded_addresses_are_throttled():
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    app = make_app()
    app.state.gui.limiter = gui_auth.FailureLimiter(
        max_failures=3, max_total_failures=6, window_seconds=60
    )
    client = TestClient(ProxyHeadersMiddleware(app, trusted_hosts="*"))

    def spoofed(number):
        return {**SAME, "X-Forwarded-For": f"198.51.100.{number}, 203.0.113.7"}

    codes = [
        client.post("/login", json={"token": "wrong"}, headers=spoofed(n)).status_code
        for n in range(10)
    ]
    assert codes == [401] * 6 + [429] * 4
    right = client.post("/login", json={"token": TOKEN}, headers=spoofed(51))
    assert right.status_code == 200


# ---------------------------------------------------------------------------
# Token sessions
# ---------------------------------------------------------------------------
def test_token_login_json_session_and_logout():
    client = TestClient(make_app())
    response = client.post("/login", json={"token": TOKEN}, headers=SAME)
    assert response.status_code == 200
    assert response.json()["me"]["is_admin"] is True
    session = response.json()["me"]["session"]
    assert session["idle_timeout_seconds"] == gui_auth.DEFAULT_SESSION_IDLE_TIMEOUT
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("iks_session=")
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert f"max-age={gui_auth.DEFAULT_SESSION_MAX_AGE}" in cookie
    assert "secure" not in cookie
    me = client.get("/api/me").json()
    assert me["authenticated"] is True and me["auth"] == "token"
    assert me["user"] == {"name": "Amministratore (token)"}
    assert isinstance(me["session_id"], int)
    assert client.get(ADMIN_GET).status_code == 200
    logout = client.post("/logout", headers=SAME, follow_redirects=False)
    assert logout.status_code == 303
    assert logout.headers["location"] == "./"
    assert client.get("/api/me").json()["authenticated"] is False
    assert client.get(ADMIN_GET).status_code == 401


def test_login_and_logout_are_in_the_activity_log():
    client = logged_in()
    client.post("/logout", headers=SAME)
    types = [e["type"] for e in db.list_events_after(0)]
    assert types == ["gui_login", "gui_logout"]
    (logout,) = [e for e in db.list_events_after(0) if e["type"] == "gui_logout"]
    assert logout["payload"]["actor"] == "gui:token"


def test_logout_ends_the_session_even_for_a_copied_cookie():
    app = make_app()
    client = logged_in(app)
    stolen = client.cookies.get(gui_auth.SESSION_COOKIE_NAME)
    copy = TestClient(app)
    copy.cookies.set(gui_auth.SESSION_COOKIE_NAME, stolen)
    assert copy.get(ADMIN_GET).status_code == 200
    client.post("/logout", headers=SAME, follow_redirects=False)
    assert copy.get(ADMIN_GET).status_code == 401


def test_the_cookie_holds_only_a_random_session_id():
    client = logged_in()
    cookie = client.cookies.get(gui_auth.SESSION_COOKIE_NAME)
    payload = itsdangerous.TimestampSigner("k" * 40).unsign(cookie)
    data = json.loads(base64.b64decode(payload))
    assert set(data) == {"v", "sid"} and data["v"] == gui_auth.SESSION_VERSION
    assert len(data["sid"]) >= 40
    with db.connect() as conn:  # only the hash of the id is stored
        hashes = [r[0] for r in conn.execute("SELECT token_hash FROM gui_sessions")]
    assert hashes == [gui_auth.session_hash(data["sid"])]


def test_expired_server_side_session_is_anonymous():
    client = logged_in(make_app(settings(session_max_age=600)))
    with db.write() as conn:
        conn.execute(
            "UPDATE gui_sessions SET expires_at = ?", (db.iso_from_ts(time.time() - 1),)
        )
    assert client.get("/api/me").json()["authenticated"] is False


def test_idle_session_is_revoked():
    client = logged_in(make_app(settings(session_idle_timeout=600.0)))
    long_ago = db.iso_from_ts(time.time() - 700)
    with db.write() as conn:
        conn.execute("UPDATE gui_sessions SET last_seen_at = ?", (long_ago,))
    assert client.get(ADMIN_GET).status_code == 401
    (row,) = db.list_gui_sessions(active_only=False)
    assert row["revoked_by"] == gui_auth.IDLE_ACTOR


def test_background_requests_are_not_activity():
    client = logged_in()
    long_ago = db.iso_from_ts(time.time() - 300)
    with db.write() as conn:
        conn.execute("UPDATE gui_sessions SET last_seen_at = ?", (long_ago,))
    background = {gui_auth.BACKGROUND_HEADER: "1"}
    assert background == {"X-IKS-Background": "1"}
    assert client.get(ADMIN_GET, headers=background).status_code == 200
    (row,) = db.list_gui_sessions()
    assert row["last_seen_at"] == long_ago
    assert client.get(ADMIN_GET).status_code == 200
    (row,) = db.list_gui_sessions()
    assert row["last_seen_at"] != long_ago


def test_logout_json_and_get_not_allowed():
    client = logged_in()
    assert client.get("/logout").status_code == 405
    response = client.post("/logout", json={}, headers=SAME)
    assert response.json() == {"ok": True}
    assert client.get("/api/me").json()["is_admin"] is False


def test_token_login_form_flow():
    client = TestClient(make_app())
    page = client.get("/login")
    assert page.status_code == 200
    assert 'name="token"' in page.text
    assert "IKEA Scraper" in page.text
    wrong = client.post("/login", data={"token": "nope"}, headers=SAME)
    assert wrong.status_code == 401
    assert "Token non valido" in wrong.text
    assert "text/html" in wrong.headers["content-type"]
    ok = client.post(
        "/login", data={"token": TOKEN}, headers=SAME, follow_redirects=False
    )
    assert ok.status_code == 303
    assert client.get("/api/me").json()["is_admin"] is True


def test_wrong_or_missing_token_login_is_401_json():
    client = TestClient(make_app())
    for body in ({"token": "wrong"}, {}, {"token": 123}):
        response = client.post("/login", json=body, headers=SAME)
        assert response.status_code == 401
        assert response.json() == {"detail": "Token non valido"}
    json_headers = {**SAME, "Content-Type": "application/json"}
    for raw in (b'{"token": "\\ud800x"}', b"{not json"):
        response = client.post("/login", content=raw, headers=json_headers)
        assert response.status_code == 401
    huge = client.post(
        "/login",
        content=b"token=" + b"a" * 10000,
        headers={**SAME, "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert huge.status_code == 413


def test_token_login_unavailable_without_admin_token():
    client = TestClient(oauth_app(FakeProvider({"sub": "x"}), admin_token=None))
    response = client.post("/login", json={"token": TOKEN}, headers=SAME)
    assert response.status_code == 400
    assert client.get("/config").json() == {
        "oauth_configured": True,
        "admin_token_set": False,
    }


def test_rotating_the_admin_token_invalidates_token_sessions():
    first = "first-token-0123456789"
    client = logged_in_with(first)
    cookie = client.cookies.get(gui_auth.SESSION_COOKIE_NAME)
    same = TestClient(make_app(settings(admin_token=first)))
    same.cookies.set(gui_auth.SESSION_COOKIE_NAME, cookie)
    assert same.get("/api/me").json()["is_admin"] is True
    rotated = TestClient(make_app(settings(admin_token="second-token-012345678")))
    rotated.cookies.set(gui_auth.SESSION_COOKIE_NAME, cookie)
    assert rotated.get("/api/me").json()["is_admin"] is False


def logged_in_with(token):
    client = TestClient(make_app(settings(admin_token=token)))
    assert client.post("/login", json={"token": token}, headers=SAME).status_code == 200
    return client


def test_secure_cookie_flag_is_configurable():
    secure = TestClient(make_app(settings(cookie_secure=True)))
    response = secure.post("/login", json={"token": TOKEN}, headers=SAME)
    assert "; secure" in response.headers["set-cookie"].lower()
    plain = TestClient(make_app(settings(cookie_secure=False)))
    response = plain.post("/login", json={"token": TOKEN}, headers=SAME)
    assert "secure" not in response.headers["set-cookie"].lower()


def test_secure_cookie_auto_follows_the_request_scheme():
    app = make_app(settings(cookie_secure=None))
    over_http = TestClient(app).post("/login", json={"token": TOKEN}, headers=SAME)
    assert "secure" not in over_http.headers["set-cookie"].lower()
    https = TestClient(app, base_url="https://testserver")
    secure = https.post(
        "/login", json={"token": TOKEN}, headers={"Origin": "https://testserver"}
    )
    assert secure.status_code == 200
    assert "; secure" in secure.headers["set-cookie"].lower()


def test_secure_cookie_over_plain_http_is_reported(caplog):
    lan = TestClient(make_app(settings(cookie_secure=True)), base_url="http://gui.lan")
    response = lan.post(
        "/login", json={"token": TOKEN}, headers={"Origin": "http://gui.lan"}
    )
    assert response.status_code == 200
    assert "plain HTTP" in caplog.text


def test_token_comparison_does_not_depend_on_the_length():
    assert gui_auth.tokens_match("same-token", "same-token")
    assert not gui_auth.tokens_match("short", "a-much-longer-expected-token")
    assert not gui_auth.tokens_match("", "x")


def test_session_activity_is_written_at_most_once_a_minute():
    config = settings()
    session: dict = {}
    session_id = gui_auth.start_token_session(session, config)
    record = dict(db.get_gui_session(gui_auth.session_hash(session["sid"])))
    touched = []

    def principal_with(last_seen):
        record["last_seen_at"] = last_seen
        return gui_auth.session_principal(
            session,
            config,
            oauth_enabled=False,
            lookup_session=lambda _hash: record,
            touch_session=touched.append,
        )

    assert principal_with(db.now_iso()).session_id == session_id
    assert touched == []
    principal_with(db.iso_from_ts(time.time() - 120))
    assert touched == [session_id]


def test_old_cookie_formats_are_anonymous():
    config = settings()
    for bad in (
        {"v": 1, "auth": "token", "fp": "x", "iat": int(time.time())},
        {"v": 2, "sid": "not-a-session"},
        {"v": 2},
    ):
        assert gui_auth.session_principal(bad, config, oauth_enabled=False) == (
            gui_auth.ANONYMOUS
        )


# ---------------------------------------------------------------------------
# CSRF / Origin checks
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "https://evil.example.com"},
        {"Origin": "null"},
        {"Origin": "http://testserver.evil.com"},
        {"Origin": "http://testserver", "Sec-Fetch-Site": "cross-site"},
        {"Referer": "https://evil.example.com/page"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
def test_cookie_authenticated_unsafe_requests_must_be_same_origin(headers):
    client = logged_in()
    response = client.post("/api/scans", json={}, headers=headers)
    assert response.status_code == 403
    assert "CSRF" in response.json()["detail"]
    assert queued_scans() == 0
    settings_change = client.put(
        "/api/settings", json={"send_photos": False}, headers=headers
    )
    assert settings_change.status_code == 403
    assert db.get_settings()["send_photos"] is True
    assert client.delete("/api/watches/1", headers=headers).status_code == 403
    assert client.post("/logout", headers=headers).status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        SAME,
        {"Origin": "http://testserver:80"},
        {"Referer": "http://testserver/#/scans"},
        {"Sec-Fetch-Site": "same-origin"},
        {"Origin": "https://gui.example.com", "X-Forwarded-Host": "gui.example.com"},
    ],
)
def test_same_origin_unsafe_requests_are_allowed(headers):
    client = logged_in()
    assert client.post("/api/scans", json={}, headers=headers).status_code == 202
    assert queued_scans() == 1


def test_trusted_origin_is_allowed():
    app = make_app(settings(trusted_origins=frozenset({"https://gui.example.com"})))
    client = logged_in(app)
    headers = {"Origin": "https://gui.example.com"}
    assert client.post("/api/scans", json={}, headers=headers).status_code == 202


def test_bearer_requests_are_exempt_from_csrf():
    client = TestClient(make_app())
    headers = {**BEARER, "Origin": "https://evil.example.com"}
    assert client.post("/api/scans", json={}, headers=headers).status_code == 202


def test_json_endpoints_refuse_text_plain_bodies():
    client = logged_in()
    response = client.post(
        "/api/recipients",
        content=json.dumps({"chat_id": "123"}),
        headers={**SAME, "Content-Type": "text/plain"},
    )
    assert response.status_code == 422
    assert db.list_recipients() == []


def test_origin_allowed_unit():
    config = settings()

    def allowed(**headers):
        return gui_auth.origin_allowed(Headers(headers), config)

    assert allowed(host="gui.example.com", origin="https://gui.example.com")
    assert allowed(host="gui.example.com:8443", origin="https://gui.example.com:8443")
    assert allowed(host="gui.example.com:443", origin="https://gui.example.com")
    assert not allowed(host="gui.example.com", origin="https://gui.example.com:8443")
    assert not allowed(host="gui.example.com", origin="https://other.example.com")
    assert not allowed(host="gui.example.com")
    assert not allowed(host="gui.example.com", origin="javascript:alert(1)")


# ---------------------------------------------------------------------------
# OAuth / OIDC
# ---------------------------------------------------------------------------
def test_oauth_redirect_uses_the_configured_redirect_uri():
    provider = FakeProvider({"sub": "u"})
    oauth = OAuthSettings(
        client_id="c", client_secret="s", redirect_uri="https://gui.example.com/auth"
    )
    response = TestClient(oauth_app(provider, oauth=oauth)).get(
        "/login", follow_redirects=False
    )
    assert response.status_code == 302
    assert provider.redirect_uri == "https://gui.example.com/auth"


def test_oauth_redirect_uri_honours_proxy_headers():
    provider = FakeProvider({"sub": "u"})
    client = TestClient(oauth_app(provider))
    headers = {
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "gui.example.com",
        "X-Forwarded-Prefix": "/admin/",
    }
    client.get("/login", headers=headers, follow_redirects=False)
    assert provider.redirect_uri == "https://gui.example.com/admin/auth"
    client.get(
        "/login",
        headers={"X-Forwarded-Proto": "gopher", "X-Forwarded-Host": "bad host/x"},
        follow_redirects=False,
    )
    assert provider.redirect_uri == "http://testserver/auth"


def test_oauth_login_replaces_the_previous_identity():
    provider = FakeProvider({"sub": "m1", "email": "mallory@example.com"})
    app = oauth_app(provider)
    client = logged_in(app)
    assert client.get("/api/me").json()["is_admin"] is True
    client, response = oauth_login(app, client)
    assert response.status_code == 302
    me = client.get("/api/me").json()
    assert me["auth"] == "oauth"
    assert me["user"]["email"] == "mallory@example.com"
    assert me["is_admin"] is False
    assert client.get(ADMIN_GET).status_code == 403
    assert client.get(ADMIN_GET).json()["detail"] == (
        "Privilegi di amministratore richiesti"
    )


def test_oauth_group_mapping():
    provider = FakeProvider(
        {"sub": "g", "email": "g@example.com", "memberOf": "staff, Admins"}
    )
    client, _ = oauth_login(oauth_app(provider, admin_groups=frozenset({"admins"})))
    me = client.get("/api/me").json()
    assert me["is_admin"] is True
    assert me["user"]["groups"] == ["Admins"]
    assert client.get(ADMIN_GET).status_code == 200
    other = oauth_app(
        FakeProvider({"sub": "h", "groups": ["staff"]}),
        admin_groups=frozenset({"admins"}),
    )
    other_client, _ = oauth_login(other)
    assert other_client.get(ADMIN_GET).status_code == 403


def test_oauth_db_role_mapping_is_rechecked_on_every_request():
    provider = FakeProvider(
        {"sub": "a", "email": "Carol@Example.com", "email_verified": True}
    )
    client, _ = oauth_login(oauth_app(provider))
    assert client.get(ADMIN_GET).status_code == 403
    uid = db.add_user(email="carol@example.com", role="admin")
    assert client.get(ADMIN_GET).status_code == 200
    assert client.get("/api/me").json()["role"] == "admin"
    db.set_user_role(uid, "user")
    assert client.get(ADMIN_GET).status_code == 403
    db.delete_user(uid)
    assert client.get(ADMIN_GET).status_code == 403


@pytest.mark.parametrize("assume", [False, True])
@pytest.mark.parametrize(
    "claim", [{"email_verified": False}, {"email_verified": "false"}, {"verified": 0}]
)
def test_unverified_email_never_maps_to_a_db_role(claim, assume):
    db.add_user(email="root@example.com", role="admin")
    claims = {"sub": "evil", "email": "root@example.com", **claim}
    client, _ = oauth_login(
        oauth_app(FakeProvider(claims), assume_email_verified=assume)
    )
    assert client.get(ADMIN_GET).status_code == 403


@pytest.mark.parametrize(
    "claim", [{"email_verified": True}, {"email_verified": "true"}, {"verified": True}]
)
def test_verified_email_maps_to_a_db_role(claim):
    db.add_user(email="root@example.com", role="admin")
    claims = {"sub": "ok", "email": "root@example.com", **claim}
    client, _ = oauth_login(oauth_app(FakeProvider(claims)))
    assert client.get(ADMIN_GET).status_code == 200


def test_email_without_a_verification_claim_needs_the_opt_in(caplog):
    db.add_user(email="boss@example.com", role="admin")
    claims = {"id": 1, "email": "boss@example.com"}
    client, _ = oauth_login(oauth_app(FakeProvider(claims), admin_token=None))
    me = client.get("/api/me").json()
    assert me["authenticated"] is True and me["is_admin"] is False
    assert "OAUTH_ASSUME_EMAIL_VERIFIED" in caplog.text
    client, _ = oauth_login(oauth_app(FakeProvider(claims), assume_email_verified=True))
    assert client.get("/api/me").json()["role"] == "admin"


def test_username_or_subject_never_maps_to_a_db_role():
    db.add_user(email="root@example.com", role="admin")
    for claims in (
        {"sub": "evil", "preferred_username": "root@example.com"},
        {"sub": "root@example.com"},
    ):
        client, _ = oauth_login(oauth_app(FakeProvider(claims)))
        assert client.get("/api/me").json()["authenticated"] is True
        assert client.get(ADMIN_GET).status_code == 403


def test_userinfo_completes_the_id_token_claims():
    provider = FakeProvider(
        {"sub": "s1"},
        userinfo={"sub": "s1", "email": "u@example.com", "name": "Utente"},
    )
    oauth = OAuthSettings(
        client_id="c", client_secret="s", userinfo_url="https://idp.example.com/ui"
    )
    client, response = oauth_login(oauth_app(provider, oauth=oauth))
    assert response.status_code == 302
    assert provider.userinfo_calls == 1
    me = client.get("/api/me").json()
    assert me["user"]["email"] == "u@example.com"
    assert me["user"]["name"] == "Utente"


def test_userinfo_subject_mismatch_is_rejected():
    provider = FakeProvider({"sub": "s1"}, userinfo={"sub": "someone-else"})
    oauth = OAuthSettings(client_id="c", client_secret="s", userinfo_url="https://x/ui")
    client, response = oauth_login(oauth_app(provider, oauth=oauth))
    assert response.status_code == 400
    assert "non corrisponde" in response.text
    assert client.get("/api/me").json()["authenticated"] is False


@pytest.mark.parametrize(
    ("error", "status", "text"),
    [
        (OAuthError(error="access_denied"), 400, "Accesso non riuscito"),
        (MismatchingStateError(), 400, "Accesso non riuscito"),
        (httpx.ConnectError("down"), 502, "provider"),
        (RuntimeError('Missing "jwks_uri" in metadata'), 500, "OAUTH_JWKS_URI"),
        (ValueError("not json"), 502, "non valida"),
    ],
)
def test_oauth_callback_errors_render_an_error_page(error, status, text):
    client, response = oauth_login(oauth_app(FakeProvider(error=error)))
    assert response.status_code == status
    assert text in response.text
    assert "IKEA Scraper" in response.text
    assert "text/html" in response.headers["content-type"]
    assert response.headers["content-security-policy"] == gui.CONTENT_SECURITY_POLICY
    assert client.get("/api/me").json()["authenticated"] is False


def test_oauth_provider_timeout_renders_an_error_page():
    class Slow(FakeProvider):
        async def authorize_access_token(self, request):
            await asyncio.sleep(5)

    oauth = OAuthSettings(client_id="c", client_secret="s", timeout=0.05)
    _, response = oauth_login(oauth_app(Slow(), oauth=oauth))
    assert response.status_code == 504


def test_oauth_without_identity_is_refused():
    _, response = oauth_login(oauth_app(FakeProvider({"name": "Nobody"})))
    assert response.status_code == 400
    assert "identità" in response.text


def test_oauth_callback_without_provider():
    response = TestClient(make_app()).get("/auth")
    assert response.status_code == 400
    assert "OAuth" in response.text


def test_login_start_failure_renders_an_error_page():
    class Broken(FakeProvider):
        async def authorize_redirect(self, request, redirect_uri):
            raise httpx.ConnectError("no discovery")

    response = TestClient(oauth_app(Broken())).get("/login")
    assert response.status_code == 502
    assert "accedi con il token amministratore" in response.text
    assert 'href="login?method=token"' in response.text
    oauth_only = TestClient(oauth_app(Broken(), admin_token=None)).get("/login")
    assert oauth_only.status_code == 502
    assert "token" not in oauth_only.text.lower()


def test_the_token_form_is_reachable_when_oauth_is_configured():
    provider = FakeProvider({"sub": "u"})
    client = TestClient(oauth_app(provider))
    assert client.get("/login", follow_redirects=False).status_code == 302
    form = client.get("/login?method=token", follow_redirects=False)
    assert form.status_code == 200
    assert 'name="token"' in form.text
    refused = TestClient(oauth_app(provider, admin_token=None)).get(
        "/login?method=token"
    )
    assert refused.status_code == 400
    assert "ADMIN_TOKEN" in refused.text


def test_oauth_sessions_need_oauth_to_stay_enabled():
    provider = FakeProvider({"sub": "a", "email": "a@example.com", "email_verified": 1})
    db.add_user(email="a@example.com", role="admin")
    app = oauth_app(provider)
    client, _ = oauth_login(app)
    assert client.get(ADMIN_GET).status_code == 200
    app.state.gui.oauth = SimpleNamespace()  # OAuth turned off
    assert client.get(ADMIN_GET).status_code == 401


def test_identity_from_claims():
    identity = gui_auth.OAuthIdentity.from_claims(
        {
            "sub": "s",
            "iss": "https://idp",
            "email": " a@example.com ",
            "email_verified": "TRUE",
            "nickname": "nick",
            "groups": ["a", 3, None, {"x": 1}, " b "],
        }
    )
    assert identity.email == "a@example.com"
    assert identity.email_verified is True
    assert identity.username == "nick"
    assert identity.groups == ("a", "3", "b")
    assert gui_auth.OAuthIdentity.from_claims({"name": "only a name"}) is None


def test_real_authlib_oidc_flow_verifies_the_id_token_with_jwks():
    """Full OIDC flow through authlib with explicit URLs + OAUTH_JWKS_URI."""
    from authlib.integrations.starlette_client import OAuth
    from joserfc import jwt
    from joserfc.jwk import KeySet, RSAKey

    key = RSAKey.generate_key(2048, parameters={"kid": "k1"})
    issued = {}

    def handler(request):
        if request.url.path == "/token":
            form = parse_qs(request.content.decode())
            assert form["code"] == ["the-code"]
            assert "code_verifier" in form  # PKCE
            now = int(time.time())
            claims = {
                "iss": "https://idp.example.com",
                "sub": "oidc-user",
                "aud": "cid",
                "iat": now,
                "exp": now + 300,
                "nonce": issued["nonce"],
                "email": "OIDC@example.com",
                "email_verified": True,
                "groups": ["admins"],
            }
            id_token = jwt.encode({"alg": "RS256", "kid": "k1"}, claims, key)
            return httpx.Response(
                200,
                json={
                    "access_token": "at",
                    "token_type": "Bearer",
                    "id_token": id_token,
                },
            )
        if request.url.path == "/jwks":
            return httpx.Response(200, json=KeySet([key]).as_dict(private=False))
        if request.url.path == "/userinfo":
            assert request.headers["authorization"] == "Bearer at"
            return httpx.Response(200, json={"sub": "oidc-user", "name": "OIDC User"})
        return httpx.Response(404)

    oauth_settings = OAuthSettings(
        client_id="cid",
        client_secret="secret",
        authorize_url="https://idp.example.com/authorize",
        token_url="https://idp.example.com/token",
        userinfo_url="https://idp.example.com/userinfo",
        jwks_uri="https://idp.example.com/jwks",
        issuer="https://idp.example.com",
        redirect_uri="http://testserver/auth",
    )
    kwargs = oauth_settings.register_kwargs()
    kwargs["client_kwargs"]["transport"] = httpx.MockTransport(handler)
    registry = OAuth()
    registry.register(**kwargs)
    app = make_app(
        settings(oauth=oauth_settings, admin_groups=frozenset({"admins"})),
        oauth_registry=registry,
    )
    client = TestClient(app)
    start = client.get("/login", follow_redirects=False)
    assert start.status_code == 302
    location = urlsplit(start.headers["location"])
    params = parse_qs(location.query)
    assert location.netloc == "idp.example.com"
    assert params["redirect_uri"] == ["http://testserver/auth"]
    assert params["code_challenge_method"] == ["S256"]
    issued["nonce"] = params["nonce"][0]
    callback = client.get(
        "/auth",
        params={"code": "the-code", "state": params["state"][0]},
        follow_redirects=False,
    )
    assert callback.status_code == 302, callback.text
    me = client.get("/api/me").json()
    assert me["is_admin"] is True
    assert me["user"]["sub"] == "oidc-user"
    assert me["user"]["email"] == "OIDC@example.com"
    assert me["user"]["name"] == "OIDC User"
    replay = client.get(
        "/auth", params={"code": "the-code", "state": params["state"][0]}
    )
    assert replay.status_code == 400


def test_dataclass_settings_are_immutable():
    config = settings()
    with pytest.raises(dataclasses.FrozenInstanceError):
        config.admin_token = "x"  # type: ignore[misc]
