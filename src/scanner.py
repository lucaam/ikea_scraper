"""The scanner process: ``python -m src.scanner`` (also ``python -m src``).

One instance per database. It runs, in one event loop:

* the main loop (:meth:`Scanner.run`): work queued from the GUI first
  (commands: store list refresh, test message; then "scan now" requests),
  then the scheduled scan when it is due (interval and pause are console
  settings, read on every iteration), then maintenance (history pruning once
  an hour, store list refresh every ``STORES_REFRESH_HOURS``);
* the heartbeat task: every ``SCANNER_HEARTBEAT_SECONDS`` the scanner state
  goes to the database (``scanner_status``), where the GUI reads it;
* ``/health`` and ``/metrics`` on ``HOST:PORT`` (src.health, uvicorn).

SIGTERM/SIGINT stop it: a scan in progress stops after the current product
(at most ``SCANNER_SHUTDOWN_TIMEOUT_SECONDS``, then it is cut and recorded as
failed). Scans and commands left ``running`` by a crash are marked failed at
the next start.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import signal
import socket
import sqlite3
import time
from collections.abc import Mapping, Sequence
from typing import Any

import uvicorn

from . import __version__, config, db, health, legacy, log
from .engine import Notifier, ScanEngine, retry_db
from .ikea import IkeaClient, IkeaError
from .telegram import TelegramClient, TelegramError

logger = logging.getLogger(__name__)

PRUNE_EVERY_SECONDS = 3600.0
# A failed store list download is retried after this long.
STORES_RETRY_SECONDS = 600.0
# Scheduled scans start up to this fraction of the interval late, so that
# several deployments do not hit IKEA at the same second.
SCHEDULE_JITTER = 0.05
# /health fails when the main loop made no progress for this long (a search
# with its retries and pages takes a few minutes at most) ...
STUCK_LOOP_SECONDS = 900.0
# ... or when the heartbeat could not be written for this many periods.
HEARTBEAT_FAILURES_UNHEALTHY = 3
# After a database error (locked, I/O) the main loop waits this long.
DB_ERROR_PAUSE_SECONDS = 5.0


class Scanner:
    """State and main loop of the scanner process."""

    def __init__(
        self,
        *,
        ikea: IkeaClient,
        bot: TelegramClient | None,
        env_chat_ids: Sequence[str] = (),
        warnings: Sequence[str] = (),
        clock=time.time,
        monotonic=time.monotonic,
        rng=random.random,
    ) -> None:
        self.ikea = ikea
        self.bot = bot
        self.notifier = Notifier(bot, env_chat_ids, on_activity=self._on_activity)
        self.engine = ScanEngine(ikea, self.notifier, on_progress=self._on_progress)
        self.env_chat_ids = tuple(env_chat_ids)
        self.warnings = list(warnings)
        self._clock = clock
        self._monotonic = monotonic
        self._rng = rng
        self.started_at = db.now_iso()
        self.activity = "starting"
        self.current_run_id: int | None = None
        self.current_watch: dict[str, Any] | None = None
        self.progress: dict[str, int] | None = None
        self.next_scan_at: float | None = None
        self.interval: int = config.SCAN_INTERVAL_SECONDS
        self.paused = False
        self.last_scan: dict[str, Any] | None = None
        self.last_error: str | None = None
        self.telegram_bot: str | None = None
        self.stores_refreshed_at: str | None = None
        self.loop_progress_at = monotonic()
        self.heartbeat_failures = 0
        self._next_prune = 0.0
        self._next_store_refresh: float | None = None
        self._first_scan = True
        self._started = False

    # -- state ------------------------------------------------------------
    def _on_activity(self) -> None:
        self.loop_progress_at = self._monotonic()

    def _on_progress(
        self, done: int, total: int, watch: Mapping[str, Any] | None
    ) -> None:
        self.loop_progress_at = self._monotonic()
        self.progress = {"done": done, "total": total}
        self.current_watch = (
            {"id": watch["id"], "query": watch["query"]} if watch is not None else None
        )

    def status_payload(self) -> dict[str, Any]:
        """What the heartbeat publishes (see the GUI's scanner view)."""
        next_scan = None
        if self.next_scan_at is not None and not self.paused:
            next_scan = db.iso_from_ts(self.next_scan_at)
        return {
            "version": __version__,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "activity": self.activity,
            "current_run_id": self.current_run_id,
            "current_watch": self.current_watch,
            "progress": self.progress,
            "next_scan_at": next_scan,
            "scans_paused": self.paused,
            "scan_interval_seconds": self.interval,
            "last_scan": self.last_scan,
            "telegram_configured": self.bot is not None,
            "telegram_bot": self.telegram_bot,
            "env_recipients": list(self.env_chat_ids),
            "stores_refreshed_at": self.stores_refreshed_at,
            "last_error": self.last_error,
            "warnings": list(self.warnings),
            "config": config.summary(),
            "heartbeat_seconds": config.SCANNER_HEARTBEAT_SECONDS,
        }

    def health(self) -> tuple[bool, dict[str, Any]]:
        stuck_for = self._monotonic() - self.loop_progress_at
        details: dict[str, Any] = {
            "version": __version__,
            "activity": self.activity,
            "heartbeat_failures": self.heartbeat_failures,
            "loop_idle_seconds": round(stuck_for, 1),
            "reason": None,
        }
        if self.heartbeat_failures >= HEARTBEAT_FAILURES_UNHEALTHY:
            details["reason"] = "database"
            return False, details
        if stuck_for > STUCK_LOOP_SECONDS:
            details["reason"] = "stuck"
            return False, details
        return True, details

    async def publish(self) -> None:
        try:
            await db.aio(db.set_scanner_status, self.status_payload())
        except sqlite3.Error as exc:
            self.heartbeat_failures += 1
            logger.warning("Cannot write the heartbeat: %s", exc)
            return
        self.heartbeat_failures = 0

    async def heartbeat_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self.publish()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), config.SCANNER_HEARTBEAT_SECONDS)

    # -- startup ----------------------------------------------------------
    async def startup(self) -> None:
        """Open (and migrate) the database, recover, import, plan the work."""
        await db.aio(db.init_db)
        recovered = await db.aio(db.recover_interrupted)
        if any(recovered.values()):
            logger.warning(
                "Marked as failed after a restart: %d scans, %d commands",
                recovered["scans"],
                recovered["commands"],
            )
        imported = await db.aio(legacy.import_legacy)
        if imported:
            for name in imported.get("unknown_stores") or []:
                self.warnings.append(
                    f"legacy store {name!r} is unknown: enable it again"
                )
        await self.publish()  # the GUI sees the scanner while it starts
        if self.bot is not None:
            try:
                # No retries: a slow Telegram must not delay the startup.
                me = await self.bot.get_me(max_retries=0)
                self.telegram_bot = me.get("username")
                logger.info("Telegram bot: @%s", self.telegram_bot)
            except TelegramError as exc:
                logger.warning("Telegram getMe failed: %s", exc)
                self.warnings.append(f"Telegram: {exc.description}")
        refreshed = await db.aio(db.get_meta, "stores_refreshed_at")
        self.stores_refreshed_at = refreshed if isinstance(refreshed, str) else None
        now = self._clock()
        if self.stores_refreshed_at is None or await db.aio(db.count_stores) == 0:
            # A fresh installation: the store list comes before the first scan
            # (an outage only delays it, maintenance retries).
            try:
                await self.refresh_stores()
            except IkeaError as exc:
                logger.warning("Cannot download the store list: %s", exc)
                self._next_store_refresh = now + STORES_RETRY_SECONDS
        elif config.STORES_REFRESH_HOURS > 0:
            self._next_store_refresh = (
                db.ts_from_iso(self.stores_refreshed_at)
                + config.STORES_REFRESH_HOURS * 3600
            )
        settings = await db.aio(db.get_settings)
        self.interval = int(settings["scan_interval_seconds"])
        self.paused = bool(settings["scans_paused"])
        self.next_scan_at = now if config.SCAN_ON_START else now + self.interval
        await db.aio(
            db.add_event,
            db.EventType.SCANNER_STARTED,
            version=__version__,
            pid=os.getpid(),
        )
        logger.info(
            "Scanner %s started (interval %d s, %s, Telegram %s)",
            __version__,
            self.interval,
            "paused" if self.paused else "scheduled",
            "configured" if self.bot else "not configured",
        )
        self._started = True

    # -- main loop --------------------------------------------------------
    async def run(self, stop: asyncio.Event) -> None:
        if not self._started:
            await self.startup()
        self.activity = "idle"
        await self.publish()
        while not stop.is_set():
            self.loop_progress_at = self._monotonic()
            try:
                worked = await self.step(stop)
            except sqlite3.Error as exc:
                # e.g. "database is locked" on a busy network filesystem: the
                # work is in the database, the next iteration retries it.
                logger.warning("Database error in the main loop: %s", exc)
                self.last_error = f"database: {exc}"
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), DB_ERROR_PAUSE_SECONDS)
                continue
            if not worked and not stop.is_set():
                await self._idle(stop)
        self.activity = "stopping"
        await self.publish()
        await db.aio(db.add_event, db.EventType.SCANNER_STOPPED, version=__version__)

    async def _idle(self, stop: asyncio.Event) -> None:
        timeout = config.SCANNER_POLL_SECONDS
        if self.next_scan_at is not None and not self.paused:
            timeout = max(0.0, min(timeout, self.next_scan_at - self._clock()))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout)

    async def step(self, stop: asyncio.Event) -> bool:
        """One unit of work; False when there was nothing to do."""
        command = await db.aio(db.claim_command)
        if command is not None:
            await self.handle_command(command)
            return True
        queued = await db.aio(db.claim_queued_scan, version=__version__)
        if queued is not None:
            await self.run_scan(queued, stop)
            return True
        await self._reload_schedule()
        now = self._clock()
        if (
            not self.paused
            and self.next_scan_at is not None
            and now >= self.next_scan_at
        ):
            trigger = (
                db.ScanTrigger.STARTUP if self._first_scan else db.ScanTrigger.SCHEDULE
            )
            self._first_scan = False
            jitter = self._rng() * SCHEDULE_JITTER * self.interval
            self.next_scan_at = now + self.interval + jitter
            run = await db.aio(db.start_scan, trigger, version=__version__)
            await self.run_scan(run, stop)
            return True
        return await self.maintenance()

    async def _reload_schedule(self) -> None:
        settings = await db.aio(db.get_settings)
        interval = int(settings["scan_interval_seconds"])
        self.paused = bool(settings["scans_paused"])
        if interval != self.interval and self.next_scan_at is not None:
            # Keep the time of the previous scan: the next one moves with
            # the new interval (a shorter one may make it due at once).
            self.next_scan_at += interval - self.interval
            logger.info("Scan interval changed to %d s", interval)
        self.interval = interval

    async def run_scan(self, run: Mapping[str, Any], stop: asyncio.Event) -> None:
        self.activity = "scanning"
        self.current_run_id = int(run["id"])
        self.progress = {"done": 0, "total": 0}
        await self.publish()
        try:
            result = await self.engine.run(run, stop=stop)
        finally:
            self.activity = "idle"
            self.current_run_id = None
            self.current_watch = None
            self.progress = None
        self.last_scan = {
            "run_id": result["run_id"],
            "status": result["status"],
            "finished_at": db.now_iso(),
        }
        self.last_error = result.get("error")
        await self.publish()

    async def handle_command(self, command: Mapping[str, Any]) -> None:
        kind = command.get("kind")
        payload = command.get("payload") or {}
        command_id = int(command["id"])
        try:
            if kind == db.CommandKind.REFRESH_STORES:
                result = await self.refresh_stores()
            elif kind == db.CommandKind.TEST_NOTIFICATION:
                chat_id = str(payload.get("chat_id") or "").strip()
                if not config.CHAT_ID_RE.match(chat_id):
                    raise ValueError("chat id non valido")
                result = await self.notifier.send_test(chat_id)
            else:
                raise ValueError(f"comando sconosciuto: {kind}")
        except (IkeaError, TelegramError, RuntimeError, ValueError) as exc:
            logger.warning("Command %d (%s) failed: %s", command_id, kind, exc)
            await retry_db(db.finish_command, command_id, ok=False, error=str(exc))
            return
        await retry_db(db.finish_command, command_id, ok=True, result=result)

    async def refresh_stores(self) -> dict[str, Any]:
        stores = await self.ikea.stores()
        result = await db.aio(db.refresh_store_catalogue, stores)
        self.stores_refreshed_at = db.now_iso()
        if config.STORES_REFRESH_HOURS > 0:
            self._next_store_refresh = (
                self._clock() + config.STORES_REFRESH_HOURS * 3600
            )
        else:
            self._next_store_refresh = None
        logger.info("Store list refreshed: %s", result)
        return result

    async def maintenance(self) -> bool:
        now = self._clock()
        if self._next_store_refresh is not None and now >= self._next_store_refresh:
            try:
                await self.refresh_stores()
            except IkeaError as exc:
                logger.warning("Cannot download the store list: %s", exc)
                self._next_store_refresh = now + STORES_RETRY_SECONDS
            return True
        if now >= self._next_prune:
            self._next_prune = now + PRUNE_EVERY_SECONDS
            counts = await db.aio(
                db.prune,
                scan_days=config.SCAN_RETENTION_DAYS,
                events_days=config.EVENTS_RETENTION_DAYS,
                gone_offer_days=config.GONE_OFFERS_RETENTION_DAYS,
            )
            if any(counts.values()):
                logger.info("Pruned old history: %s", counts)
            return True
        return False


class _EmbeddedServer(uvicorn.Server):
    """uvicorn without its own signal handlers (the scanner owns them)."""

    def capture_signals(self):  # type: ignore[override]
        return contextlib.nullcontext()


def _bot_token(warnings: list[str]) -> str | None:
    if config.TELEGRAM_BOT_TOKEN:
        return config.TELEGRAM_BOT_TOKEN
    token = legacy.legacy_bot_token()
    if token:
        warnings.append(
            "using the Telegram token of the old data/config.json: set"
            " TELEGRAM_BOT_TOKEN instead"
        )
    return token


def _bind(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    sock.set_inheritable(True)
    return sock


async def serve(stop: asyncio.Event) -> int:
    """Run the scanner until ``stop`` is set; the process exit code."""
    warnings = config.validate()
    token = _bot_token(warnings)
    if token and not config.TELEGRAM_BOT_TOKEN:
        warnings = [w for w in warnings if not w.startswith("TELEGRAM_BOT_TOKEN")]
    secrets = [token, config.proxy_password()]
    log.configure(config.LOG_LEVEL, secrets=[s for s in secrets if s])
    for warning in warnings:
        logger.warning("Configuration: %s", warning)
    try:
        sock = _bind(config.HOST, config.PORT)
    except OSError as exc:
        logger.error("Cannot listen on %s:%d: %s", config.HOST, config.PORT, exc)
        return 1
    async with contextlib.AsyncExitStack() as stack:
        stack.callback(sock.close)
        ikea = await stack.enter_async_context(IkeaClient())
        bot = await stack.enter_async_context(TelegramClient(token)) if token else None
        scanner = Scanner(
            ikea=ikea, bot=bot, env_chat_ids=config.TELEGRAM_CHAT_IDS, warnings=warnings
        )
        server = _EmbeddedServer(
            uvicorn.Config(
                health.create_app(scanner.health),
                log_level="warning",
                access_log=False,
                lifespan="off",
                server_header=False,
            )
        )
        http = asyncio.create_task(server.serve(sockets=[sock]), name="health-server")
        try:
            await scanner.startup()
        except (sqlite3.Error, OSError) as exc:
            logger.error(
                "Cannot open the database DB_PATH=%s (%s): the directory must be"
                " writable by uid 1000 (check the volume / fsGroup; on NFS set"
                " SQLITE_JOURNAL_MODE=delete)",
                db.db_path(),
                exc,
            )
            server.should_exit = True
            await asyncio.gather(http, return_exceptions=True)
            return 1
        heartbeat = asyncio.create_task(scanner.heartbeat_loop(stop), name="heartbeat")
        main_task = asyncio.create_task(scanner.run(stop), name="scanner")
        stopping = asyncio.create_task(stop.wait(), name="stop")
        await asyncio.wait({main_task, stopping}, return_when=asyncio.FIRST_COMPLETED)
        if main_task.done() and not stop.is_set():
            logger.error("The scanner loop ended unexpectedly: stopping")
        stop.set()
        await stopping
        logger.info("Stopping the scanner")
        done, _pending = await asyncio.wait(
            {main_task}, timeout=config.SCANNER_SHUTDOWN_TIMEOUT_SECONDS
        )
        if main_task not in done:
            logger.warning(
                "The scan did not stop within %d s: cutting it",
                config.SCANNER_SHUTDOWN_TIMEOUT_SECONDS,
            )
            main_task.cancel()
        results = await asyncio.gather(main_task, heartbeat, return_exceptions=True)
        server.should_exit = True
        await asyncio.gather(http, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException) and not isinstance(
                result, asyncio.CancelledError
            ):
                logger.error("Scanner task failed", exc_info=result)
                return 1
        return 0


def main() -> int:
    log.configure(config.LOG_LEVEL)

    async def _run() -> int:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        return await serve(stop)

    return asyncio.run(_run())


if __name__ == "__main__":
    raise SystemExit(main())
