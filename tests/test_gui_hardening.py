"""Admin GUI hardening: idle sessions, request body cap, request throttling,
strict request bodies and the uvicorn flags of the deployment files."""

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient
from gui_testlib import (
    BEARER,
    SAME,
    TOKEN,
    bearer_client,
    logged_in,
    make_app,
    settings,
)
from starlette.responses import RedirectResponse
from starlette.websockets import WebSocketDisconnect

from src import db, gui, gui_auth

ROOT = Path(__file__).resolve().parents[1]
CAP = gui_auth.MAX_REQUEST_BODY
TOO_LARGE = {"detail": "Richiesta troppo grande"}


def set_session_times(**columns):
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with db.write() as conn:
        conn.execute(f"UPDATE gui_sessions SET {assignments}", tuple(columns.values()))


def ago(seconds):
    return db.iso_from_ts(time.time() - seconds)


def session_rows():
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, revoked_at, revoked_by, last_seen_at FROM gui_sessions"
        ).fetchall()
    return [dict(row) for row in rows]


def recv(ws, timeout=5.0):
    async def _next():
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    message = ws.portal.call(_next)
    ws._raise_on_close(message)
    return json.loads(message["text"])


class OAuthProvider:
    def __init__(self, email):
        self.email = email

    async def authorize_redirect(self, request, redirect_uri):
        return RedirectResponse("/auth")

    async def authorize_access_token(self, request):
        userinfo = {"sub": "u", "email": self.email, "email_verified": True}
        return {"access_token": "t", "userinfo": userinfo}


# ---------------------------------------------------------------------------
# Idle sessions
# ---------------------------------------------------------------------------
def test_an_idle_session_is_revoked_and_the_caller_is_anonymous():
    client = logged_in()
    set_session_times(last_seen_at=ago(gui_auth.DEFAULT_SESSION_IDLE_TIMEOUT + 5))
    me = client.get("/api/me").json()
    assert me["authenticated"] is False
    (row,) = session_rows()
    assert row["revoked_by"] == gui_auth.IDLE_ACTOR
    revoked = [
        e for e in db.list_events_after(0) if e["type"] == "gui_sessions_revoked"
    ]
    assert revoked[-1]["payload"]["actor"] == gui_auth.IDLE_ACTOR


def test_the_idle_time_counts_from_creation_when_never_seen():
    client = logged_in()
    set_session_times(
        last_seen_at=None, created_at=ago(gui_auth.DEFAULT_SESSION_IDLE_TIMEOUT + 5)
    )
    assert client.get("/api/watches").status_code == 401


def test_the_idle_timeout_can_be_disabled():
    client = logged_in(make_app(settings(session_idle_timeout=0.0)))
    set_session_times(last_seen_at=ago(10 * 86400))
    assert client.get("/api/watches").status_code == 200


def test_idle_oauth_sessions_end_too():
    db.add_user(email="boss@example.com", role="admin")
    app = make_app(
        settings(admin_token=None),
        oauth_registry=SimpleNamespace(provider=OAuthProvider("boss@example.com")),
    )
    client = TestClient(app)
    client.get("/login")
    assert client.get("/api/watches").status_code == 200
    set_session_times(last_seen_at=ago(gui_auth.DEFAULT_SESSION_IDLE_TIMEOUT + 5))
    assert client.get("/api/watches").status_code == 401


def test_logout_of_an_idle_session_is_harmless():
    client = logged_in()
    set_session_times(last_seen_at=ago(gui_auth.DEFAULT_SESSION_IDLE_TIMEOUT + 5))
    assert client.post("/logout", json={}, headers=SAME).json() == {"ok": True}


def test_an_idle_session_that_cannot_be_revoked_is_still_anonymous(caplog):
    config = settings()
    session: dict = {}
    gui_auth.start_token_session(session, config)
    record = dict(db.get_gui_session(gui_auth.session_hash(session["sid"])))
    record["last_seen_at"] = ago(gui_auth.DEFAULT_SESSION_IDLE_TIMEOUT + 5)

    def broken(session_id):
        raise sqlite3.OperationalError("database is locked")

    principal = gui_auth.session_principal(
        session,
        config,
        oauth_enabled=False,
        lookup_session=lambda _hash: record,
        revoke_session=broken,
    )
    assert principal == gui_auth.ANONYMOUS
    assert "Could not revoke idle GUI session" in caplog.text


def test_websocket_rechecks_are_not_activity_and_close_idle_sessions():
    app = make_app(poll_interval=0.05, ws_recheck_seconds=0.05)
    with TestClient(app) as client:
        assert client.post("/login", json={"token": TOKEN}, headers=SAME).is_success
        seen = ago(120)
        set_session_times(last_seen_at=seen)
        with client.websocket_connect("/ws/updates", headers=SAME) as ws:
            assert recv(ws)["type"] == "hello"
            time.sleep(0.3)  # several re-checks
            assert session_rows()[0]["last_seen_at"] == seen
            set_session_times(
                last_seen_at=ago(gui_auth.DEFAULT_SESSION_IDLE_TIMEOUT + 1)
            )
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    recv(ws)
            assert closed.value.code == 1008
    (row,) = session_rows()
    assert row["revoked_by"] == "gui:idle"


# ---------------------------------------------------------------------------
# Request body cap
# ---------------------------------------------------------------------------
def test_a_declared_body_over_the_cap_is_refused_before_routing():
    client = TestClient(make_app())
    body = b"{" + b" " * CAP + b"}"
    for headers in (BEARER, {**BEARER, "Origin": "https://evil.example.com"}):
        response = client.post(
            "/api/scans",
            content=body,
            headers={**headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 413
        assert response.json() == TOO_LARGE
        assert (
            response.headers["content-security-policy"] == gui.CONTENT_SECURITY_POLICY
        )
    cookie = logged_in()
    response = cookie.post(
        "/api/scans", content=body, headers={**SAME, "Content-Type": "application/json"}
    )
    assert response.status_code == 413
    assert db.count_scans() == 0
    assert client.put("/nowhere", content=body, headers=BEARER).status_code == 413


def test_a_streamed_body_without_content_length_is_capped():
    def chunks(total):
        sent = 0
        while sent < total:
            size = min(4096, total - sent)
            sent += size
            yield b" " * size

    client = TestClient(make_app())
    headers = {**BEARER, "Content-Type": "application/json"}
    over = client.post("/api/scans", content=chunks(CAP + 1), headers=headers)
    assert over.status_code == 413
    assert over.json() == TOO_LARGE
    payload = b"{}" + b" " * (CAP - 2)
    ok = client.post("/api/scans", content=iter([payload]), headers=headers)
    assert ok.status_code == 202, ok.text
    assert db.count_scans() == 1


def test_the_login_form_keeps_its_own_smaller_limit():
    client = TestClient(make_app())
    form = {**SAME, "Content-Type": "application/x-www-form-urlencoded"}
    at_limit = b"token=" + b"a" * (gui.MAX_LOGIN_BODY - 6)
    assert client.post("/login", content=at_limit, headers=form).status_code == 401
    over = client.post("/login", content=at_limit + b"a", headers=form)
    assert over.status_code == 413
    assert over.json() == TOO_LARGE


def test_csrf_is_checked_before_the_body_cap():
    client = logged_in()
    response = client.post(
        "/api/scans",
        content=b"x" * (CAP + 1),
        headers={"Origin": "https://evil.example.com"},
    )
    assert response.status_code == 403
    assert response.json() == {
        "detail": "Richiesta rifiutata: origine non consentita (CSRF)"
    }


def run_asgi(middleware, scope, messages):
    pending = list(messages)
    sent = []

    async def receive():
        if pending:
            return pending.pop(0)
        await asyncio.sleep(3600)

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    start = next((m for m in sent if m["type"] == "http.response.start"), None)
    body = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    return (start["status"] if start else None), body


def http_scope(method="POST", path="/x", headers=(), client=("10.0.0.1", 1234)):
    return {
        "type": "http",
        "method": method,
        "path": path,
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
        "client": client,
        "scheme": "http",
        "query_string": b"",
    }


def echo_app():
    received = []

    async def app(scope, receive, send):
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        received.append(body)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    return app, received


def test_the_body_is_buffered_up_to_the_cap_and_replayed_in_one_piece():
    app, received = echo_app()
    middleware = gui_auth.CSRFMiddleware(app, settings=settings(), max_body=10)
    bearer = [("Authorization", f"Bearer {TOKEN}")]
    chunks = [
        {"type": "http.request", "body": b"12345", "more_body": True},
        {"type": "http.request", "body": b"", "more_body": True},
        {"type": "http.request", "body": b"67890", "more_body": False},
    ]
    assert run_asgi(middleware, http_scope(headers=bearer), chunks) == (200, b"ok")
    assert received == [b"1234567890"]
    over = [*chunks[:2], {"type": "http.request", "body": b"678901", "more_body": True}]
    status, body = run_asgi(middleware, http_scope(headers=bearer), over)
    assert (status, json.loads(body)) == (413, TOO_LARGE)
    gone = [chunks[0], {"type": "http.disconnect"}]
    assert run_asgi(middleware, http_scope(headers=bearer), gone) == (None, b"")


# ---------------------------------------------------------------------------
# Throttling
# ---------------------------------------------------------------------------
def throttled(response, window=60):
    assert response.status_code == 429
    retry = int(response.headers["retry-after"])
    assert 1 <= retry <= window
    assert response.json() == {
        "detail": f"Troppe richieste: riprova tra {retry} secondi"
    }
    return retry


def test_the_121st_unsafe_cookie_request_in_a_minute_is_throttled():
    client = logged_in()  # the login is the first unsafe request
    for _ in range(gui_auth.MAX_UNSAFE_REQUESTS - 1):
        response = client.put("/api/settings", json={}, headers=SAME)
        assert response.status_code == 200
    throttled(client.put("/api/settings", json={}, headers=SAME))
    throttled(client.post("/logout", json={}, headers=SAME))
    assert client.get("/api/me").json()["is_admin"] is True
    for _ in range(10):
        assert client.put("/api/settings", json={}, headers=BEARER).status_code == 200
    assert logged_in().put("/api/settings", json={}, headers=SAME).is_success


def test_refused_cross_origin_requests_do_not_spend_the_budget():
    client = logged_in()
    evil = {"Origin": "https://evil.example.com"}
    for _ in range(gui_auth.MAX_UNSAFE_REQUESTS + 5):
        assert client.put("/api/settings", json={}, headers=evil).status_code == 403
    assert client.put("/api/settings", json={}, headers=SAME).is_success


def test_login_and_oauth_callback_pages_are_throttled():
    client = TestClient(make_app())
    for number in range(gui_auth.MAX_LOGIN_PAGE_REQUESTS):
        path = "/login" if number % 2 else "/auth"
        assert client.get(path).status_code in (200, 400)
    throttled(client.get("/login"))
    throttled(client.get("/auth"))
    for _ in range(5):
        assert client.get("/health").status_code == 200
        assert client.get("/").status_code == 200
    assert client.post("/login", json={"token": TOKEN}, headers=SAME).is_success


def test_throttling_is_per_client_address(monkeypatch):
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    monkeypatch.setattr(gui_auth, "MAX_LOGIN_PAGE_REQUESTS", 2)
    client = TestClient(ProxyHeadersMiddleware(make_app(), trusted_hosts="*"))

    def page(address):
        return client.get("/login", headers={"X-Forwarded-For": address})

    assert [page("198.51.100.1").status_code for _ in range(3)] == [200, 200, 429]
    assert page("198.51.100.2").status_code == 200


def test_request_rate_limiter_window_and_shared_budget():
    now = [1000.0]
    limiter = gui_auth.RequestRateLimiter(
        max_requests=2, window_seconds=10, max_keys=2, clock=lambda: now[0]
    )
    assert limiter.hit("a") is None
    now[0] += 4
    assert limiter.hit("a") is None
    assert limiter.hit("a") == pytest.approx(6)
    now[0] += 6
    assert limiter.hit("a") is None
    for key in ("b", "c", "d"):
        assert limiter.hit(key) is None
    assert len(limiter) == 2  # bounded memory
    shared = gui_auth.RequestRateLimiter(
        max_requests=2, window_seconds=10, max_total_requests=3, clock=lambda: now[0]
    )
    assert [shared.hit(k) for k in "abc"] == [None, None, None]
    assert shared.shared_budget_spent()
    assert shared.hit("d") == pytest.approx(10)


def test_route_path_ignores_the_root_path():
    assert gui_auth.route_path({"path": "/login", "root_path": ""}) == "/login"
    assert gui_auth.route_path({"path": "/admin/login", "root_path": "/admin"}) == (
        "/login"
    )
    assert gui_auth.route_path({"path": "/admin", "root_path": "/admin"}) == "/"


# ---------------------------------------------------------------------------
# Strict request bodies
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/watches", {"query": "Billy", "enabled": "yes"}),
        ("/api/watches", {"query": "Billy", "max_price": "12"}),
        ("/api/watches", {"query": 12}),
        ("/api/watches", {"query": "Billy", "store_ids": [456]}),
        ("/api/scans", {"watch_ids": ["1"]}),
        ("/api/recipients", {"chat_id": 123}),
        ("/api/users", {"email": "a@example.com", "role": "user", "admin": True}),
    ],
)
def test_request_bodies_are_strict(path, body):
    response = bearer_client().post(path, json=body)
    assert response.status_code == 422
    assert db.list_watches() == [] and db.count_scans() == 0
    assert db.list_recipients() == [] and db.list_users() == []


def test_huge_ids_are_validation_errors_not_crashes():
    client = bearer_client()
    for path in ("/api/watches/", "/api/offers/", "/api/scans/", "/api/commands/"):
        assert client.get(path + str(2**70)).status_code == 422
    assert client.get("/api/offers", params={"offset": 2**70}).status_code == 422


# ---------------------------------------------------------------------------
# uvicorn flags of the deployment files (written by the deployment work)
# ---------------------------------------------------------------------------
UVICORN_FLAGS = ("--no-server-header", "--ws-max-size 65536")


@pytest.mark.parametrize(
    "relative",
    [
        "Dockerfile",
        "docker-compose.yml",
        "scripts/run-dev.sh",
        "scripts/smoke_test_image.sh",
    ],
)
def test_every_gui_command_hides_the_server_header_and_caps_ws_frames(relative):
    path = ROOT / relative
    if not path.is_file():
        pytest.skip(f"{relative} does not exist")
    commands = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if "uvicorn src.gui:app" in line
    ]
    if not commands:
        pytest.skip(f"no uvicorn command in {relative}")
    for line in commands:
        for flag in UVICORN_FLAGS:
            assert flag in line, f"{relative}: {line.strip()!r} lacks {flag}"


def test_the_helm_chart_runs_uvicorn_with_the_same_flags():
    templates = sorted((ROOT / "charts").glob("*/templates/gui-deployment.yaml"))
    if not templates:
        pytest.skip("no Helm chart yet")
    text = templates[0].read_text(encoding="utf-8")
    assert "uvicorn" in text and "src.gui:app" in text
    for flag in ("--no-server-header", "--ws-max-size", "--proxy-headers"):
        assert flag in text, f"the GUI Deployment lacks {flag}"
