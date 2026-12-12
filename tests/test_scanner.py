"""The scanner process: scheduling, GUI commands, heartbeat, health, shutdown."""

from __future__ import annotations

import asyncio
import socket
import sqlite3

import httpx
import pytest

from src import config, db, scanner
from tests.helpers import STORES, FakeIkea, FakeTelegram, raw_offer


def run(coro):
    return asyncio.run(coro)


class Clock:
    def __init__(self, start: float = 1_800_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def fakes(monkeypatch):
    monkeypatch.setattr(config, "SCAN_ON_START", True)
    monkeypatch.setattr(config, "STORES_REFRESH_HOURS", 24.0)
    return FakeIkea([raw_offer(1, "456", "BILLY")]), FakeTelegram()


def make(fake_ikea, fake_bot=None, clock=None, **kwargs):
    clock = clock or Clock()
    return (
        scanner.Scanner(
            ikea=fake_ikea.client(),
            bot=fake_bot.client() if fake_bot else None,
            clock=clock,
            monotonic=clock,
            rng=lambda: 0.0,
            **kwargs,
        ),
        clock,
    )


def test_startup_downloads_stores_and_scans_at_once(fakes):
    fake_ikea, fake_bot = fakes
    sc, clock = make(fake_ikea, fake_bot)

    async def go():
        stop = asyncio.Event()
        await sc.startup()
        assert sc.telegram_bot == "iks_bot"
        # the store list of a fresh database is downloaded before any scan
        assert db.count_stores() == 3 and db.count_scans() == 0
        assert db.get_scanner_status()["activity"] == "starting"
        # 1st step: nothing queued, the startup scan is due
        assert await sc.step(stop)
        scans = db.list_scans()
        assert scans[0]["trigger"] == "startup"
        # 2nd step: pruning; then idle
        assert await sc.step(stop)
        assert not await sc.step(stop)
        assert sc.next_scan_at == clock.now + 600

    run(go())


def test_schedule_follows_interval_and_pause(fakes):
    fake_ikea, _ = fakes
    sc, clock = make(fake_ikea)

    async def go():
        stop = asyncio.Event()
        await sc.startup()
        while await sc.step(stop):
            pass
        assert db.count_scans() == 1
        db.update_settings({"scan_interval_seconds": 120}, actor="a")
        clock.now += 119
        assert not await sc.step(stop)
        assert sc.interval == 120
        clock.now += 1
        assert await sc.step(stop)
        assert db.list_scans()[0]["trigger"] == "schedule"
        db.update_settings({"scans_paused": True}, actor="a")
        clock.now += 10_000
        while await sc.step(stop):  # maintenance only (pruning)
            pass
        assert db.count_scans() == 2
        assert sc.status_payload()["next_scan_at"] is None
        # a manual scan still runs while paused
        db.queue_scan(actor="admin")
        assert await sc.step(stop)
        assert db.list_scans()[0]["trigger"] == "manual"
        assert db.list_scans()[0]["status"] == "done"

    run(go())


def test_commands_from_the_gui(fakes):
    fake_ikea, fake_bot = fakes
    sc, _ = make(fake_ikea, fake_bot)

    async def go():
        stop = asyncio.Event()
        await sc.startup()
        ok = db.queue_command("test_notification", {"chat_id": "42"}, actor="a")
        bad = db.queue_command("test_notification", {"chat_id": "nope"}, actor="a")
        refresh = db.queue_command("refresh_stores", actor="a")
        for _ in range(3):
            assert await sc.step(stop)
        return ok, bad, refresh

    ok, bad, refresh = run(go())
    assert db.get_command(ok)["status"] == "done"
    assert db.get_command(ok)["result"] == {"message_id": 101}
    assert db.get_command(bad)["status"] == "failed"
    assert "non valido" in db.get_command(bad)["error"]
    assert db.get_command(refresh)["result"]["total"] == 3
    assert fake_bot.sent("sendMessage")[0]["chat_id"] == "42"


def test_test_message_without_token_fails_cleanly(fakes):
    fake_ikea, _ = fakes
    sc, _ = make(fake_ikea)

    async def go():
        await sc.startup()
        cid = db.queue_command("test_notification", {"chat_id": "42"}, actor="a")
        await sc.step(asyncio.Event())
        return cid

    cid = run(go())
    assert "TELEGRAM_BOT_TOKEN" in db.get_command(cid)["error"]


def test_store_refresh_failure_is_retried_later(fakes):
    fake_ikea, _ = fakes
    fake_ikea.stores = []
    sc, clock = make(fake_ikea)

    async def go():
        await sc.startup()  # the first download fails: retried later
        assert db.count_stores() == 0
        assert sc._next_store_refresh == clock.now + scanner.STORES_RETRY_SECONDS
        clock.now += scanner.STORES_RETRY_SECONDS
        fake_ikea.stores = list(STORES)
        assert await sc.maintenance()
        assert db.count_stores() == 3

    run(go())


def test_restart_recovers_interrupted_work(fakes):
    fake_ikea, _ = fakes
    db.init_db()
    stale = db.start_scan("schedule")
    sc, _ = make(fake_ikea)
    run(sc.startup())
    assert db.get_scan(stale["id"])["status"] == "failed"


def test_heartbeat_payload_and_health(fakes, monkeypatch):
    fake_ikea, fake_bot = fakes
    sc, clock = make(fake_ikea, fake_bot, env_chat_ids=("@canale",), warnings=["w1"])
    run(sc.startup())
    run(sc.publish())
    status = db.get_scanner_status()
    for key in (
        "version",
        "pid",
        "started_at",
        "activity",
        "current_run_id",
        "current_watch",
        "progress",
        "next_scan_at",
        "scans_paused",
        "scan_interval_seconds",
        "last_scan",
        "telegram_configured",
        "env_recipients",
        "stores_refreshed_at",
        "last_error",
        "warnings",
        "config",
        "heartbeat_seconds",
    ):
        assert key in status
    assert status["env_recipients"] == ["@canale"] and status["warnings"] == ["w1"]
    assert status["telegram_configured"] is True
    assert sc.health()[0]
    clock.now += scanner.STUCK_LOOP_SECONDS + 1
    ok, details = sc.health()
    assert not ok and details["reason"] == "stuck"
    sc.loop_progress_at = clock.now
    sc.heartbeat_failures = scanner.HEARTBEAT_FAILURES_UNHEALTHY
    ok, details = sc.health()
    assert not ok and details["reason"] == "database"


def test_legacy_token_fallback_warns(monkeypatch, db_path):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", None)
    db_path.parent.mkdir(parents=True)
    (db_path.parent / "config.json").write_text(
        '{"telegram": {"token": "999:old-token"}}'
    )
    warnings: list[str] = []
    assert scanner._bot_token(warnings) == "999:old-token"
    assert "TELEGRAM_BOT_TOKEN" in warnings[0]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_serve_end_to_end(monkeypatch):
    """The real process loop: health endpoint up, a scan, SIGTERM-like stop."""
    port = free_port()
    monkeypatch.setattr(config, "HOST", "127.0.0.1")
    monkeypatch.setattr(config, "PORT", port)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", None)
    monkeypatch.setattr(config, "SCANNER_POLL_SECONDS", 0.05)
    monkeypatch.setattr(config, "SCANNER_HEARTBEAT_SECONDS", 1.0)
    fake = FakeIkea([raw_offer(1, "456", "BILLY")])
    original = scanner.IkeaClient

    def fake_client(**kwargs):
        return fake.client()

    monkeypatch.setattr(scanner, "IkeaClient", fake_client)
    assert original is not fake_client

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(scanner.serve(stop))
        async with httpx.AsyncClient() as http:
            for _ in range(100):
                await asyncio.sleep(0.05)
                try:
                    health = await http.get(f"http://127.0.0.1:{port}/health")
                except httpx.TransportError:
                    continue
                if db.count_scans() and db.list_scans()[0]["status"] == "done":
                    break
            metrics = await http.get(f"http://127.0.0.1:{port}/metrics")
        stop.set()
        return health, metrics, await asyncio.wait_for(task, 10)

    health, metrics, code = run(go())
    assert code == 0
    assert health.status_code == 200 and health.json()["ok"] is True
    assert "iks_build_info" in metrics.text and "iks_scans_total" in metrics.text
    assert db.get_scanner_status()["activity"] == "stopping"
    types = [e["type"] for e in db.list_events(limit=50)]
    assert types[0] == "scanner_stopped" and "scanner_started" in types


def test_serve_refuses_a_busy_port(monkeypatch):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        monkeypatch.setattr(config, "HOST", "127.0.0.1")
        monkeypatch.setattr(config, "PORT", busy.getsockname()[1])
        assert run(scanner.serve(asyncio.Event())) == 1


def test_serve_reports_an_unusable_database(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("DB_PATH", str(blocker / "sub" / "db.sqlite"))
    monkeypatch.setattr(config, "HOST", "127.0.0.1")
    monkeypatch.setattr(config, "PORT", free_port())
    assert run(scanner.serve(asyncio.Event())) == 1


def test_database_errors_do_not_kill_the_loop(fakes, monkeypatch):
    fake_ikea, _ = fakes
    sc, _ = make(fake_ikea)
    monkeypatch.setattr(scanner, "DB_ERROR_PAUSE_SECONDS", 0.0)
    calls = {"n": 0}
    original = sc.step

    async def flaky(stop):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        stop.set()
        return await original(stop)

    monkeypatch.setattr(sc, "step", flaky)
    run(sc.run(asyncio.Event()))
    assert calls["n"] == 2  # the loop went on after the error


def test_a_crashed_loop_ends_the_process(monkeypatch):
    monkeypatch.setattr(config, "HOST", "127.0.0.1")
    monkeypatch.setattr(config, "PORT", free_port())
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", None)

    async def boom(self, stop):
        raise RuntimeError("bug")

    monkeypatch.setattr(scanner.Scanner, "run", boom)
    monkeypatch.setattr(scanner, "IkeaClient", lambda **kw: FakeIkea().client())
    assert run(asyncio.wait_for(scanner.serve(asyncio.Event()), 10)) == 1
