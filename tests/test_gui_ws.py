"""Live updates: WebSocket auth, DB event tailing, hub and lifespan."""

import asyncio
import contextlib
import json
import sqlite3
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient
from gui_testlib import BEARER, SAME, TOKEN, heartbeat
from gui_testlib import make_app as base_app
from starlette.responses import RedirectResponse
from starlette.websockets import WebSocketDisconnect

from src import db, ws_broadcast
from src.gui_auth import AuthSettings


def make_app(**kwargs):
    settings = kwargs.pop("settings", None) or AuthSettings(
        secret_key="k" * 40, admin_token=TOKEN
    )
    kwargs.setdefault("poll_interval", 0.05)
    return base_app(settings, **kwargs)


def recv(ws, timeout=5.0):
    """Next JSON message (raises WebSocketDisconnect on close), with a timeout."""

    async def _next():
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    message = ws.portal.call(_next)
    ws._raise_on_close(message)
    return json.loads(message["text"])


def recv_type(ws, kind, timeout=5.0):
    message = recv(ws, timeout)
    while message["type"] != kind:
        message = recv(ws, timeout)
    return message


def refused_code(client, url="/ws/updates", headers=None):
    """Close code of a WebSocket handshake that the server refuses."""
    with (
        pytest.raises(WebSocketDisconnect) as refused,
        client.websocket_connect(url, headers=headers or {}),
    ):
        pass
    return refused.value.code


class OAuthProvider:
    def __init__(self, email):
        self.email = email

    async def authorize_redirect(self, request, redirect_uri):
        return RedirectResponse("/auth")

    async def authorize_access_token(self, request):
        userinfo = {"sub": "u", "email": self.email, "email_verified": True}
        return {"access_token": "t", "userinfo": userinfo}


# ---------------------------------------------------------------------------
# Authentication before accept
# ---------------------------------------------------------------------------
def test_websocket_requires_authentication_before_accept():
    with TestClient(make_app()) as client:
        for headers in ({}, SAME, {"Authorization": "Bearer wrong"}):
            assert refused_code(client, headers=headers) == 1008
        assert refused_code(client, f"/ws/updates?token={TOKEN}") == 1008


def test_websocket_bearer_and_session_authentication():
    with TestClient(make_app()) as client:
        with client.websocket_connect("/ws/updates", headers=BEARER) as ws:
            hello = recv(ws)
            assert hello["type"] == "hello"
            assert isinstance(hello["last_event_id"], int)
            assert hello["scanner"]["state"] == "never"
            assert {"server_time", "version", "asset_version"} <= set(hello)
        login = client.post("/login", json={"token": TOKEN}, headers=SAME)
        assert login.status_code == 200
        with client.websocket_connect("/ws/updates", headers=SAME) as ws:
            assert recv(ws)["type"] == "hello"
        # a cookie session must come from the GUI's own origin
        for headers in ({}, {"Origin": "https://evil.example.com"}):
            assert refused_code(client, headers=headers) == 1008


def test_websocket_rejects_non_admin_sessions_and_db_errors(monkeypatch):
    app = make_app(
        settings=AuthSettings(secret_key="k" * 40),
        oauth_registry=SimpleNamespace(provider=OAuthProvider("user@example.com")),
    )
    with TestClient(app) as client:
        client.get("/login")
        assert client.get("/api/me").json()["authenticated"] is True
        assert refused_code(client, headers=SAME) == 1008

        def broken(email):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(db, "get_user_by_email", broken)
        assert refused_code(client, headers=SAME) == 1008


# ---------------------------------------------------------------------------
# Event tailing
# ---------------------------------------------------------------------------
def test_each_new_event_is_streamed_once_in_order_without_history_replay():
    db.create_watch("Old", actor="test")
    history_end = db.latest_event_id()
    app = make_app()
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/updates", headers=BEARER) as ws,
    ):
        assert recv(ws)["type"] == "hello"
        watch_id = db.create_watch("Billy", actor="test")
        db.update_watch(watch_id, enabled=False, actor="test")
        run_id, _ = db.queue_scan(actor="test")
        db.cancel_scan(run_id, actor="test")
        wanted = list(range(history_end + 1, db.latest_event_id() + 1))
        events = []
        while not set(wanted) <= {event["id"] for event in events}:
            message = recv(ws)
            if message["type"] == "events":
                events.extend(message["events"])
                assert message["last_id"] == message["events"][-1]["id"]
        ids = [event["id"] for event in events]
        assert ids == sorted(set(ids))  # exactly once, in order
        assert min(ids) > history_end  # nothing from before startup
        types = [event["type"] for event in events]
        assert types == [
            "watch_created",
            "watch_updated",
            "scan_queued",
            "scan_cancelled",
        ]
        first = events[0]
        assert set(first) == {"id", "type", "payload", "created_at"}
        assert first["payload"]["query"] == "Billy"


def test_two_clients_receive_the_same_batches():
    with TestClient(make_app()) as client:
        with (
            client.websocket_connect("/ws/updates", headers=BEARER) as first,
            client.websocket_connect("/ws/updates", headers=BEARER) as second,
        ):
            recv(first)
            recv(second)
            assert client.app.state.gui.hub.client_count == 2
            watch_id = db.create_watch("Billy", actor="test")
            for ws in (first, second):
                message = recv_type(ws, "events")
                assert message["events"][0]["payload"]["watch_id"] == watch_id
        assert client.app.state.gui.hub.client_count == 0


def test_scanner_status_changes_are_pushed():
    app = make_app()
    app.state.gui.tailer.status_interval = 0.1
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/updates", headers=BEARER) as ws,
    ):
        recv(ws)
        heartbeat(pid=99, activity="scanning")
        message = recv(ws)
        while message["type"] != "scanner" or message["scanner"]["state"] != "online":
            message = recv(ws)
        assert message["scanner"]["pid"] == 99
        assert message["scanner"]["activity"] == "scanning"


def test_websocket_is_closed_when_admin_rights_are_revoked():
    uid = db.add_user(email="boss@example.com", role="admin")
    app = make_app(
        settings=AuthSettings(secret_key="k" * 40),
        oauth_registry=SimpleNamespace(provider=OAuthProvider("boss@example.com")),
        ws_recheck_seconds=0.05,
    )
    with TestClient(app) as client:
        client.get("/login")
        with client.websocket_connect("/ws/updates", headers=SAME) as ws:
            assert recv(ws)["type"] == "hello"
            db.set_user_role(uid, "user")
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    recv(ws)
            assert closed.value.code == 1008


def test_websocket_is_closed_when_its_session_is_revoked():
    app = make_app(ws_recheck_seconds=0.05)
    with TestClient(app) as client:
        login = client.post("/login", json={"token": TOKEN}, headers=SAME)
        session_id = login.json()["me"]["session_id"]
        with client.websocket_connect("/ws/updates", headers=SAME) as ws:
            assert recv(ws)["type"] == "hello"
            assert db.revoke_gui_sessions(session_ids=[session_id]) == [session_id]
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    recv(ws)
            assert closed.value.code == 1008


def test_slow_clients_are_dropped_and_shutdown_closes_sockets():
    app = make_app()
    hub = app.state.gui.hub
    with TestClient(app) as client:
        hub.queue_size = 2
        with client.websocket_connect("/ws/updates", headers=BEARER) as ws:
            assert recv(ws)["type"] == "hello"

            def burst():
                for number in range(10):
                    hub.publish({"type": "events", "events": [], "n": number})

            client.portal.call(burst)
            with pytest.raises(WebSocketDisconnect) as dropped:
                while True:
                    recv(ws)
            assert dropped.value.code == 1013
        hub.queue_size = 64
        with client.websocket_connect("/ws/updates", headers=BEARER) as ws:
            assert recv(ws)["type"] == "hello"
            client.portal.call(hub.close_all)
            with pytest.raises(WebSocketDisconnect) as going_away:
                while True:
                    recv(ws)
            assert going_away.value.code == 1001


def test_clients_receive_a_keepalive_ping():
    app = make_app()
    assert app.state.gui.tailer.ping_interval == ws_broadcast.PING_SECONDS == 25.0
    app.state.gui.tailer.ping_interval = 0.05
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/updates", headers=BEARER) as ws,
    ):
        assert recv(ws)["type"] == "hello"
        message = recv_type(ws, "ping")
        assert set(message) == {"type", "server_time"}
        assert message["server_time"].endswith("+00:00")


@pytest.mark.parametrize("limit", [0, 1])
def test_clients_over_the_cap_get_hello_then_try_again_later(monkeypatch, limit):
    monkeypatch.setattr(ws_broadcast, "DEFAULT_MAX_CLIENTS", limit)
    app = make_app()
    hub = app.state.gui.hub
    assert hub.max_clients == limit
    with TestClient(app) as client, contextlib.ExitStack() as connected:
        for _ in range(limit):
            ws = connected.enter_context(
                client.websocket_connect("/ws/updates", headers=BEARER)
            )
            assert recv(ws)["type"] == "hello"
        assert hub.client_count == limit
        with client.websocket_connect("/ws/updates", headers=BEARER) as refused:
            assert recv(refused)["type"] == "hello"
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    recv(refused)
            assert closed.value.code == 1013
        assert hub.client_count == limit
    assert hub.client_count == 0


# ---------------------------------------------------------------------------
# Hub and tailer units
# ---------------------------------------------------------------------------
def test_hub_refuses_clients_over_its_cap(caplog):
    async def scenario():
        hub = ws_broadcast.Hub(max_clients=2)
        first, second = hub.subscribe(), hub.subscribe()
        extra = hub.subscribe()
        assert extra.dropped and extra.closed
        assert await extra.get() is None
        assert hub.client_count == 2
        assert hub.publish({"n": 1}) == 2
        hub.unsubscribe(extra)
        hub.unsubscribe(first)
        replacement = hub.subscribe()
        assert not replacement.dropped and hub.client_count == 2
        assert await second.get() == {"n": 1}
        assert ws_broadcast.Hub(max_clients=-1).max_clients == 0

    asyncio.run(scenario())
    assert "Refusing a live-update client" in caplog.text


def test_hub_bounded_queues():
    async def scenario():
        hub = ws_broadcast.Hub(queue_size=2)
        slow = hub.subscribe()
        fast = hub.subscribe()
        assert hub.publish({"n": 1}) == 2
        assert await fast.get() == {"n": 1}
        assert hub.publish({"n": 2}) == 2
        assert await fast.get() == {"n": 2}
        assert hub.publish({"n": 3}) == 1  # slow overflows and is dropped
        assert slow.dropped and slow.closed
        assert hub.client_count == 1
        assert await slow.get() is None
        assert slow.offer({"n": 4}) is False
        hub.close_all()
        assert await fast.get() is None
        assert hub.client_count == 0

    asyncio.run(scenario())


def test_tailer_pings_only_while_clients_are_connected():
    async def scenario():
        hub = ws_broadcast.Hub()
        tailer = ws_broadcast.EventTailer(
            hub,
            poll_interval=0.01,
            ping_interval=0.02,
            list_events_after=lambda last, limit: [],
            latest_event_id=lambda: 0,
        )
        assert tailer.publish_ping() is False
        await tailer.start()
        try:
            sub = hub.subscribe()
            first = await asyncio.wait_for(sub.get(), timeout=5)
            assert first["type"] == "ping"
        finally:
            await tailer.stop()
        assert tailer._ping_task is None and not tailer.running

    asyncio.run(scenario())


def test_pings_continue_while_the_event_log_is_unreadable():
    def broken(last, limit):
        raise sqlite3.OperationalError("database is locked")

    async def scenario():
        hub = ws_broadcast.Hub()
        sub = hub.subscribe()
        tailer = ws_broadcast.EventTailer(
            hub,
            poll_interval=0.01,
            ping_interval=0.02,
            list_events_after=broken,
            latest_event_id=lambda: 0,
        )
        await tailer.start()
        try:
            for _ in range(3):
                message = await asyncio.wait_for(sub.get(), timeout=5)
                assert message["type"] == "ping"
        finally:
            await tailer.stop()

    asyncio.run(scenario())


def fake_log(count):
    return [
        {"id": i, "created_at": "2026-01-01T00:00:00+00:00", "type": "t", "payload": {}}
        for i in range(1, count + 1)
    ]


def test_tailer_publishes_batches_after_the_cursor():
    events = fake_log(7)
    calls = []

    def list_after(last, limit):
        calls.append((last, limit))
        return [event for event in events if event["id"] > last][:limit]

    async def scenario():
        hub = ws_broadcast.Hub()
        sub = hub.subscribe()
        tailer = ws_broadcast.EventTailer(
            hub, batch_size=2, list_events_after=list_after, latest_event_id=lambda: 3
        )
        published = [await tailer.poll_once() for _ in range(4)]
        assert published == [2, 2, 0, 0]
        assert tailer.last_id == 7
        batches = [await sub.get(), await sub.get()]
        assert [[e["id"] for e in b["events"]] for b in batches] == [[4, 5], [6, 7]]
        assert all(b["type"] == "events" for b in batches)

    asyncio.run(scenario())
    assert calls[0] == (3, 2)


def test_tailer_cursor_retries_and_never_starts_from_zero():
    attempts = []

    def latest():
        attempts.append(1)
        if len(attempts) < 3:
            raise sqlite3.OperationalError("database is locked")
        return 41

    async def scenario():
        tailer = ws_broadcast.EventTailer(
            ws_broadcast.Hub(),
            poll_interval=0.01,
            list_events_after=lambda last, limit: [],
            latest_event_id=latest,
        )
        assert await tailer.init_cursor() == 41

    asyncio.run(scenario())
    assert len(attempts) == 3


def test_tailer_follows_a_reset_log():
    async def scenario():
        tailer = ws_broadcast.EventTailer(
            ws_broadcast.Hub(),
            list_events_after=lambda last, limit: [],
            latest_event_id=lambda: 5,
        )
        tailer.last_id = 100
        for _ in range(ws_broadcast._RESET_CHECK_EVERY):
            await tailer.poll_once()
        assert tailer.last_id == 5

    asyncio.run(scenario())


def test_tailer_loop_survives_errors_and_stops_cleanly():
    responses = [
        sqlite3.OperationalError("locked"),
        RuntimeError("bug"),
        fake_log(2),
    ]

    def list_after(last, limit):
        item = responses.pop(0) if responses else []
        if isinstance(item, Exception):
            raise item
        return [event for event in item if event["id"] > last]

    async def scenario():
        hub = ws_broadcast.Hub()
        sub = hub.subscribe()
        tailer = ws_broadcast.EventTailer(
            hub,
            poll_interval=0.01,
            list_events_after=list_after,
            latest_event_id=lambda: 0,
        )
        await tailer.start()
        assert tailer.running
        message = await asyncio.wait_for(sub.get(), timeout=5)
        assert [event["id"] for event in message["events"]] == [1, 2]
        await tailer.stop()
        assert not tailer.running
        assert tailer.last_id is None

    asyncio.run(scenario())


def test_tailer_publishes_scanner_status_only_on_change():
    statuses = [
        {"state": "online", "heartbeat_at": "a"},
        {"state": "online", "heartbeat_at": "a"},
        {"state": "offline", "heartbeat_at": "a"},
    ]

    async def scenario():
        hub = ws_broadcast.Hub()
        sub = hub.subscribe()
        tailer = ws_broadcast.EventTailer(
            hub,
            status_interval=0.1,
            status_source=lambda: statuses.pop(0),
            list_events_after=lambda last, limit: [],
            latest_event_id=lambda: 0,
        )
        assert await tailer.publish_status(force=True) is True
        assert await tailer.publish_status() is False  # interval not elapsed
        assert await tailer.publish_status(force=True) is False  # unchanged
        assert await tailer.publish_status(force=True) is True
        messages = [await sub.get(), await sub.get()]
        assert [m["type"] for m in messages] == ["scanner", "scanner"]
        assert [m["scanner"]["state"] for m in messages] == ["online", "offline"]

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------
def test_lifespan_starts_and_stops_the_tailer(tmp_path, monkeypatch):
    fresh = tmp_path / "sub" / "fresh.db"
    monkeypatch.setenv("DB_PATH", str(fresh))
    app = make_app()
    tailer = app.state.gui.tailer
    assert not tailer.running
    with TestClient(app) as client:
        assert fresh.exists()  # init_db ran at startup
        assert tailer.running
        assert client.get("/health").json()["ok"] is True
    assert not tailer.running
    with TestClient(app):
        assert tailer.running
    assert not tailer.running


def test_lifespan_refuses_to_start_without_any_login_method():
    app = make_app(settings=AuthSettings(secret_key="k" * 40))
    with pytest.raises(RuntimeError), TestClient(app):
        pass
    assert "ADMIN_TOKEN" in app.state.gui.startup_error
    oauth_only = make_app(
        settings=AuthSettings(secret_key="k" * 40),
        oauth_registry=SimpleNamespace(provider=OAuthProvider("x@example.com")),
    )
    with TestClient(oauth_only):
        assert oauth_only.state.gui.tailer.running


def test_lifespan_refuses_to_start_without_the_console_shell(tmp_path, caplog):
    app = make_app(static_dir=tmp_path / "empty")
    assert TestClient(app).get("/").status_code == 503
    with pytest.raises(RuntimeError), TestClient(app):
        pass
    assert "index.html is missing" in app.state.gui.startup_error
    assert "index.html is missing" in caplog.text


def test_lifespan_reports_an_unusable_database(tmp_path, monkeypatch, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("DB_PATH", str(blocker / "db" / "x.db"))
    app = make_app()
    with pytest.raises(RuntimeError), TestClient(app):
        pass
    assert "Impossibile aprire il database DB_PATH=" in app.state.gui.startup_error
    assert "uid 1000" in app.state.gui.startup_error
