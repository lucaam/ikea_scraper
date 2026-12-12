"""SQLite persistence shared by the scanner process and the admin GUI process.

The database is the single source of truth and the only channel between the
two processes:

* the GUI writes what an administrator decides (watched products, enabled
  stores, recipients, settings, "scan now" requests, users, sessions);
* the scanner writes what it finds (offers, their price history and matches,
  scan runs and results, notifications, the store catalogue, its heartbeat);
* both append to the event log (table ``events``), which the GUI tails for
  its live view and which doubles as the audit log.

Rules followed by every function in this module:

* Each call opens its own short-lived connection through :func:`connect` and
  closes it before returning: connections are never shared between threads
  and nothing leaks when a statement fails.
* Connections use the journal mode of ``config.SQLITE_JOURNAL_MODE`` (WAL with
  ``synchronous=NORMAL`` by default; a rollback journal with
  ``synchronous=FULL`` for network filesystems), foreign keys and a busy
  timeout of :data:`BUSY_TIMEOUT_SECONDS`. They run in autocommit mode; every
  write is an explicit ``BEGIN IMMEDIATE`` transaction (:func:`write`), so
  read-modify-write sequences are atomic across threads and processes.
* Errors are raised, never swallowed. ``DB_PATH=":memory:"`` is an explicit,
  test-only mode.
* Everything is synchronous: async code calls these functions through
  :func:`aio` so the event loop is never blocked.
* Timestamps are fixed-width UTC ISO-8601 strings with an explicit ``+00:00``
  offset (:func:`now_iso`), so string order is chronological order.

Never call another function of this module while holding a write transaction
(``with write() as conn:``): the nested call opens a second connection and
waits for the lock the caller holds.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from . import config

logger = logging.getLogger(__name__)

# Version written to ``PRAGMA user_version`` once every migration has run.
SCHEMA_VERSION = 1
# Seconds a connection waits for a lock held by another connection before
# raising ``sqlite3.OperationalError: database is locked``. Read on every
# connect, so tests may lower it.
BUSY_TIMEOUT_SECONDS = 10.0
# Seconds a process waits for a schema migration that another process is
# running (scanner and GUI start together after an upgrade) before giving up.
MIGRATION_TIMEOUT_SECONDS = 600.0
MEMORY_PATH = ":memory:"
MAX_PAGE_SIZE = 500
MAX_ERROR_LENGTH = 2000
MAX_TEXT_LENGTH = 2000
MAX_QUERY_LENGTH = 100
MAX_NOTE_LENGTH = 500
MAX_LABEL_LENGTH = 100
MAX_WATCHES = 500
MAX_RECIPIENTS = 50
# A "new offer" announcement is retried on the next scans while it failed for
# every recipient, at most this many times.
MAX_NOTIFY_ATTEMPTS = 3
# Prices are compared with this tolerance (they are floats from JSON).
PRICE_EPSILON = 0.005
_SQL_CHUNK = 500
_DELETE_BATCH = 500


class ScanStatus(StrEnum):
    QUEUED = "queued"  # requested from the GUI, waiting for the scanner
    RUNNING = "running"
    DONE = "done"  # every product searched without errors
    PARTIAL = "partial"  # finished, but some searches failed
    FAILED = "failed"  # stopped by an error (or interrupted)
    CANCELLED = "cancelled"  # a queued scan cancelled from the GUI


FINISHED_SCAN_STATUSES = (
    ScanStatus.DONE,
    ScanStatus.PARTIAL,
    ScanStatus.FAILED,
    ScanStatus.CANCELLED,
)


class ScanTrigger(StrEnum):
    SCHEDULE = "schedule"
    STARTUP = "startup"
    MANUAL = "manual"


class ResultStatus(StrEnum):
    OK = "ok"  # every page read
    TRUNCATED = "truncated"  # more results than IKEA_MAX_PAGES pages
    ERROR = "error"
    SKIPPED = "skipped"  # no enabled store for the product


class CommandKind(StrEnum):
    REFRESH_STORES = "refresh_stores"
    TEST_NOTIFICATION = "test_notification"


class CommandStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class MatchMode(StrEnum):
    EXACT = "exact"  # the product name equals the query (the old behaviour)
    WORDS = "words"  # every word of the query is in the name or description
    ANY = "any"  # every result of IKEA's own search


class NotificationKind(StrEnum):
    NEW = "new"
    PRICE_DROP = "price_drop"
    TEST = "test"


class NotificationStatus(StrEnum):
    SENT = "sent"
    FAILED = "failed"


class OfferStatus(StrEnum):
    AVAILABLE = "available"
    GONE = "gone"
    ALL = "all"


class EventType(StrEnum):
    SCAN_QUEUED = "scan_queued"
    SCAN_STARTED = "scan_started"
    SCAN_FINISHED = "scan_finished"
    SCAN_CANCELLED = "scan_cancelled"
    OFFER_NEW = "offer_new"
    OFFER_PRICE_DROP = "offer_price_drop"
    OFFER_GONE = "offer_gone"
    OFFER_BACK = "offer_back"
    OFFERS_EXPORTED = "offers_exported"
    NOTIFICATION_SENT = "notification_sent"
    NOTIFICATION_FAILED = "notification_failed"
    NOTIFICATIONS_SKIPPED = "notifications_skipped"
    WATCH_CREATED = "watch_created"
    WATCH_UPDATED = "watch_updated"
    WATCH_DELETED = "watch_deleted"
    STORE_UPDATED = "store_updated"
    STORES_REFRESHED = "stores_refreshed"
    SETTINGS_UPDATED = "settings_updated"
    RECIPIENT_CREATED = "recipient_created"
    RECIPIENT_UPDATED = "recipient_updated"
    RECIPIENT_DELETED = "recipient_deleted"
    COMMAND_QUEUED = "command_queued"
    COMMAND_FINISHED = "command_finished"
    LEGACY_IMPORTED = "legacy_imported"
    HISTORY_PRUNED = "history_pruned"
    SCANNER_STARTED = "scanner_started"
    SCANNER_STOPPED = "scanner_stopped"
    GUI_LOGIN = "gui_login"
    GUI_LOGOUT = "gui_logout"
    GUI_SESSIONS_REVOKED = "gui_sessions_revoked"
    USER_CREATED = "user_created"
    USER_UPDATED = "user_updated"
    USER_DELETED = "user_deleted"


ROLES = frozenset({"admin", "user"})


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------
def _format_dt(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _utc_now() -> str:
    return _format_dt(datetime.now(UTC))


def now_iso() -> str:
    """Current time as ``YYYY-MM-DDTHH:MM:SS.ffffff+00:00`` (fixed width, UTC)."""
    return _utc_now()


def iso_from_ts(ts: float) -> str:
    """Epoch seconds -> canonical UTC ISO string (see :func:`now_iso`)."""
    return _format_dt(datetime.fromtimestamp(ts, UTC))


def _parse_iso(value: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError(f"expected an ISO-8601 string, got {type(value).__name__}")
    text = value.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    if len(text) == 19 and text[10] == " ":
        # SQLite's datetime('now') (the old app): "YYYY-MM-DD HH:MM:SS", UTC.
        text = text.replace(" ", "T")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def ts_from_iso(s: str) -> float:
    """ISO-8601 string -> epoch seconds (naive values are UTC)."""
    return _parse_iso(s).timestamp()


def canonical_iso(value: str | datetime) -> str:
    """Any accepted timestamp -> the canonical form of :func:`now_iso`."""
    if isinstance(value, datetime):
        aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return _format_dt(aware)
    return _format_dt(_parse_iso(value))


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return None if row is None else dict(row)


def _dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def _marks(count: int) -> str:
    return ", ".join("?" * count)


def _chunks(items: Sequence[Any], size: int = _SQL_CHUNK) -> Iterator[Sequence[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _page(limit: int, offset: int) -> tuple[int, int]:
    return min(max(int(limit), 0), MAX_PAGE_SIZE), max(int(offset), 0)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _loads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _truncate(value: Any, limit: int = MAX_ERROR_LENGTH) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _clean_text(value: Any, limit: int) -> str | None:
    """Stripped text (control characters removed), None when empty."""
    if value is None:
        return None
    text = "".join(ch for ch in str(value) if ch.isprintable() or ch == " ")
    text = " ".join(text.split())
    return text[:limit] or None


def _bool_int(value: Any) -> int | None:
    return None if value is None else int(bool(value))


def _normalize_email(email: Any) -> str | None:
    if email is None:
        return None
    return str(email).strip().casefold() or None


def _validate_role(role: str) -> str:
    if role not in ROLES:
        raise ValueError(f"invalid role {role!r}; expected 'admin' or 'user'")
    return str(role)


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------
_memory_lock = threading.RLock()
_memory_conn: sqlite3.Connection | None = None
_wal_ready: set[str] = set()
# Files still in WAL although a rollback journal is configured (warned once).
_wal_exit_pending: set[str] = set()
_newer_schema_warned: set[int] = set()


def db_path() -> str:
    """Database path, read from ``DB_PATH`` on every call.

    Defaults to ``<cwd>/data/ikea_tracker.db`` (the file of the old app); an
    empty value counts as unset (``sqlite3.connect("")`` would silently open a
    throw-away database).
    """
    path = os.environ.get("DB_PATH", "").strip()
    if path == MEMORY_PATH:
        return path
    return path or os.path.join(os.getcwd(), config.DEFAULT_DB_PATH)


def _configure(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if code is None:
        return "locked" in str(exc)
    return code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _enable_wal(conn: sqlite3.Connection) -> str:
    """``PRAGMA journal_mode = WAL``; returns the resulting mode.

    Switching a rollback-journal database to WAL needs an exclusive lock.
    When several connections switch at once (scanner and GUI starting
    together) SQLite returns SQLITE_BUSY immediately, without calling the
    busy handler, to avoid a deadlock: retry until the busy timeout.
    """
    deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
    pause = 0.005
    while True:
        try:
            return str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower()
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc) or time.monotonic() >= deadline:
                raise
        time.sleep(pause)
        pause = min(pause * 2, 0.1)


def _ensure_wal(conn: sqlite3.Connection, path: str) -> None:
    if path in _wal_ready:
        return
    mode = _enable_wal(conn)
    if mode == "wal":
        _wal_ready.add(path)
    else:
        logger.warning("Could not enable WAL for %s (journal_mode=%s)", path, mode)


def journal_mode_setting() -> str:
    """The configured journal mode: ``config.SQLITE_JOURNAL_MODE`` (default WAL)."""
    mode = str(getattr(config, "SQLITE_JOURNAL_MODE", "wal") or "wal").lower()
    return mode if mode in config.SQLITE_JOURNAL_MODES else "wal"


def _set_rollback_journal(conn: sqlite3.Connection, path: str, mode: str) -> None:
    """Use a rollback journal (``delete`` or ``truncate``) with ``synchronous=FULL``.

    Runs on every connection: a file in WAL stays in WAL for every new
    connection until one switches it back, and leaving WAL needs every other
    connection to the file closed (SQLite answers SQLITE_BUSY at once
    otherwise). This connection then keeps WAL (safe with
    ``synchronous=NORMAL``) and the next one retries: every call opens a
    short-lived connection, so the switch happens as soon as no other
    connection is open.
    """
    before = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    current = before
    if before != mode:
        try:
            current = str(
                conn.execute(f"PRAGMA journal_mode = {mode.upper()}").fetchone()[0]
            ).lower()
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc):
                raise
    if current == "wal":
        if path not in _wal_exit_pending:
            _wal_exit_pending.add(path)
            logger.warning(
                "%s is in WAL mode: it switches to journal_mode=%s as soon as no"
                " other connection to it is open",
                path,
                mode,
            )
        return
    conn.execute("PRAGMA synchronous = FULL")
    if before == "wal":
        _wal_exit_pending.discard(path)
        logger.info("%s switched from WAL to journal_mode=%s", path, current)


def _ensure_journal_mode(conn: sqlite3.Connection, path: str) -> None:
    mode = journal_mode_setting()
    if mode == "wal":
        _ensure_wal(conn, path)
    else:
        _set_rollback_journal(conn, path, mode)


def _open_file(path: str) -> sqlite3.Connection:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
    except sqlite3.Error as exc:
        raise sqlite3.OperationalError(f"cannot open database {path!r}: {exc}") from exc
    try:
        _configure(conn)
        _ensure_journal_mode(conn, path)
        _ensure_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _memory_connection() -> sqlite3.Connection:
    """The process-wide in-memory connection (caller holds ``_memory_lock``)."""
    global _memory_conn
    if _memory_conn is None:
        conn = sqlite3.connect(
            MEMORY_PATH, check_same_thread=False, isolation_level=None
        )
        try:
            _configure(conn)
            _ensure_schema(conn)
        except BaseException:
            conn.close()
            raise
        _memory_conn = conn
    return _memory_conn


def close_memory_db() -> None:
    """Drop the shared ``:memory:`` database (tests only)."""
    global _memory_conn
    with _memory_lock:
        if _memory_conn is not None:
            _memory_conn.close()
            _memory_conn = None


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Yield a configured connection and close it on exit.

    Autocommit mode (``isolation_level=None``), ``sqlite3.Row`` rows, the
    configured journal mode, ``foreign_keys=ON``, busy timeout. The schema is
    created/migrated on first use of a database file. ``DB_PATH=":memory:"``
    yields one shared, lock-protected connection (tests only). A database
    that cannot be opened raises ``sqlite3.OperationalError``.
    """
    path = db_path()
    if path == MEMORY_PATH:
        with _memory_lock:
            conn = _memory_connection()
            try:
                yield conn
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
        return
    conn = _open_file(path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """``BEGIN IMMEDIATE`` ... ``COMMIT`` (``ROLLBACK`` on any exception)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


@contextmanager
def write() -> Iterator[sqlite3.Connection]:
    """``with db.write() as conn:`` = :func:`connect` + :func:`transaction`."""
    with connect() as conn, transaction(conn):
        yield conn


@contextmanager
def read_snapshot() -> Iterator[sqlite3.Connection]:
    """A connection whose SELECTs all see one consistent snapshot."""
    with connect() as conn:
        conn.execute("BEGIN")
        try:
            yield conn
        finally:
            if conn.in_transaction:
                conn.execute("COMMIT")


def init_db() -> None:
    """Create the schema and run pending migrations (idempotent).

    Safe to call concurrently from several threads and processes: migrations
    run in one ``BEGIN IMMEDIATE`` transaction and re-check
    ``PRAGMA user_version`` under the lock; a caller that finds a migration in
    progress waits for it (up to :data:`MIGRATION_TIMEOUT_SECONDS`).
    """
    with connect():
        pass


async def aio[**P, R](fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
    """Run a synchronous db function in a worker thread (never block the loop)."""
    return await asyncio.to_thread(fn, *args, **kwargs)


# ---------------------------------------------------------------------------
# Schema and migrations
# ---------------------------------------------------------------------------
_SCHEMA_V1 = (
    """CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        updated_by TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS stores (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        city TEXT,
        kind TEXT,
        enabled INTEGER NOT NULL DEFAULT 0,
        in_catalogue INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        catalogue_seen_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS watches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        query TEXT NOT NULL,
        match_mode TEXT NOT NULL DEFAULT 'words',
        max_price REAL,
        store_ids TEXT,
        enabled INTEGER NOT NULL DEFAULT 1,
        note TEXT,
        created_at TEXT NOT NULL,
        created_by TEXT,
        updated_at TEXT NOT NULL,
        updated_by TEXT,
        criteria_changed_at TEXT NOT NULL,
        last_scan_at TEXT,
        last_scan_status TEXT,
        last_match_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS offers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ikea_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT,
        price REAL,
        original_price REAL,
        currency TEXT,
        condition TEXT,
        reason_code TEXT,
        reason TEXT,
        additional_info TEXT,
        in_box INTEGER,
        image_url TEXT,
        url TEXT,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        gone_at TEXT,
        UNIQUE (store_id, ikea_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_offers_gone ON offers(gone_at, first_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_offers_first_seen ON offers(first_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_offers_store ON offers(store_id, gone_at)",
    """CREATE TABLE IF NOT EXISTS offer_prices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
        price REAL NOT NULL,
        seen_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_offer_prices_offer ON offer_prices(offer_id, id)",
    """CREATE TABLE IF NOT EXISTS watch_matches (
        watch_id INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
        offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
        active INTEGER NOT NULL DEFAULT 1,
        first_matched_at TEXT NOT NULL,
        last_matched_at TEXT NOT NULL,
        ended_at TEXT,
        notified_at TEXT,
        notified_price REAL,
        notify_attempts INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (watch_id, offer_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_watch_matches_offer ON watch_matches(offer_id)",
    """CREATE TABLE IF NOT EXISTS recipients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id TEXT NOT NULL UNIQUE,
        label TEXT,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        created_by TEXT,
        updated_at TEXT NOT NULL,
        last_sent_at TEXT,
        last_error TEXT,
        last_error_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        offer_id INTEGER REFERENCES offers(id) ON DELETE SET NULL,
        run_id INTEGER,
        chat_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        title TEXT,
        price REAL,
        error TEXT,
        telegram_message_id INTEGER,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_notifications_created ON notifications(created_at)",
    (
        "CREATE INDEX IF NOT EXISTS idx_notifications_offer"
        " ON notifications(offer_id, kind, chat_id, status)"
    ),
    """CREATE TABLE IF NOT EXISTS scan_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trigger TEXT NOT NULL,
        status TEXT NOT NULL,
        watch_ids TEXT,
        requested_by TEXT,
        requested_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        duration_seconds REAL,
        watches INTEGER NOT NULL DEFAULT 0,
        requests INTEGER NOT NULL DEFAULT 0,
        items INTEGER NOT NULL DEFAULT 0,
        matches INTEGER NOT NULL DEFAULT 0,
        new_offers INTEGER NOT NULL DEFAULT 0,
        price_drops INTEGER NOT NULL DEFAULT 0,
        gone_offers INTEGER NOT NULL DEFAULT 0,
        notifications_sent INTEGER NOT NULL DEFAULT 0,
        notifications_failed INTEGER NOT NULL DEFAULT 0,
        errors INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        version TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_scan_runs_status ON scan_runs(status, id)",
    "CREATE INDEX IF NOT EXISTS idx_scan_runs_requested ON scan_runs(requested_at)",
    """CREATE TABLE IF NOT EXISTS scan_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER NOT NULL REFERENCES scan_runs(id) ON DELETE CASCADE,
        watch_id INTEGER REFERENCES watches(id) ON DELETE SET NULL,
        query TEXT NOT NULL,
        match_mode TEXT,
        store_ids TEXT NOT NULL,
        status TEXT NOT NULL,
        http_status INTEGER,
        pages INTEGER NOT NULL DEFAULT 0,
        requests INTEGER NOT NULL DEFAULT 0,
        items INTEGER NOT NULL DEFAULT 0,
        total INTEGER,
        matches INTEGER NOT NULL DEFAULT 0,
        new_matches INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER,
        error TEXT,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_scan_results_run ON scan_results(run_id)",
    (
        "CREATE INDEX IF NOT EXISTS idx_scan_results_watch"
        " ON scan_results(watch_id, created_at)"
    ),
    """CREATE TABLE IF NOT EXISTS commands (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        payload TEXT,
        status TEXT NOT NULL,
        requested_by TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        result TEXT,
        error TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_commands_status ON commands(status, id)",
    """CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_events_type ON events(type, id)",
    """CREATE TABLE IF NOT EXISTS scanner_status (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        heartbeat_at TEXT NOT NULL,
        payload TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        email TEXT,
        email_norm TEXT UNIQUE,
        role TEXT NOT NULL DEFAULT 'user',
        created_at TEXT NOT NULL,
        created_by TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS gui_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token_hash TEXT NOT NULL UNIQUE,
        auth TEXT NOT NULL,
        subject TEXT,
        issuer TEXT,
        email TEXT,
        email_verified INTEGER,
        name TEXT,
        username TEXT,
        groups TEXT,
        token_fp TEXT,
        client TEXT,
        user_agent TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        last_seen_at TEXT,
        revoked_at TEXT,
        revoked_by TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_gui_sessions_expires ON gui_sessions(expires_at)",
)


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _migration_1_baseline(conn: sqlite3.Connection) -> None:
    """The schema of the rewrite.

    The old Flask app kept everything in one table, ``scans`` (one row per
    product, store and scan). It is renamed ``legacy_scans`` and kept as is:
    :mod:`src.legacy` reads it once to import the offers that were already
    notified, so they are not announced again.
    """
    if _table_exists(conn, "scans") and "notification" in _table_columns(conn, "scans"):
        logger.info("Keeping the table of the old app as legacy_scans")
        conn.execute("ALTER TABLE scans RENAME TO legacy_scans")
    for statement in _SCHEMA_V1:
        conn.execute(statement)


_MIGRATIONS: tuple[tuple[int, Callable[[sqlite3.Connection], None]], ...] = (
    (1, _migration_1_baseline),
)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    version = _user_version(conn)
    if version < SCHEMA_VERSION:
        _migrate(conn)
    elif version > SCHEMA_VERSION and version not in _newer_schema_warned:
        _newer_schema_warned.add(version)
        logger.warning(
            "Database schema version %d is newer than this code (%d)",
            version,
            SCHEMA_VERSION,
        )


def _set_busy_timeout(conn: sqlite3.Connection, seconds: float) -> None:
    conn.execute(f"PRAGMA busy_timeout = {max(0, int(seconds * 1000))}")


def _migrate(conn: sqlite3.Connection) -> None:
    # Another process may be running this migration right now: wait for its
    # lock (the re-check below then finds the schema up to date).
    _set_busy_timeout(conn, MIGRATION_TIMEOUT_SECONDS)
    try:
        with transaction(conn):
            version = _user_version(conn)  # re-check under the write lock
            if version >= SCHEMA_VERSION:
                return
            for target, migration in _MIGRATIONS:
                if version < target:
                    logger.info("Migrating database schema to version %d", target)
                    migration(conn)
                    version = target
            conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
    finally:
        _set_busy_timeout(conn, BUSY_TIMEOUT_SECONDS)


# ---------------------------------------------------------------------------
# Event log
# ---------------------------------------------------------------------------
def _append_event(
    conn: sqlite3.Connection,
    event_type: str,
    payload: Mapping[str, Any] | None = None,
    created_at: str | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO events (type, payload, created_at) VALUES (?, ?, ?)",
        (str(event_type), _json(dict(payload or {})), created_at or _utc_now()),
    )
    return int(cur.lastrowid or 0)


def add_event(event_type: str, /, **payload: Any) -> int:
    """Append one event (its own transaction); returns its id."""
    with write() as conn:
        return _append_event(conn, event_type, payload)


def _event_view(row: sqlite3.Row) -> dict[str, Any]:
    payload = _loads(row["payload"], {})
    return {
        "id": int(row["id"]),
        "type": row["type"],
        "payload": payload if isinstance(payload, dict) else {"value": payload},
        "created_at": row["created_at"],
    }


def list_events_after(last_id: int, limit: int = 500) -> list[dict[str, Any]]:
    """Events with ``id > last_id``, oldest first (the GUI's live tail)."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, type, payload, created_at FROM events WHERE id > ?"
            " ORDER BY id LIMIT ?",
            (int(last_id), min(max(int(limit), 1), 5000)),
        ).fetchall()
    return [_event_view(row) for row in rows]


def latest_event_id() -> int:
    with connect() as conn:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()
    return int(row[0])


def _event_filters(
    types: Sequence[str] | None, before_id: int | None
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if types:
        clauses.append(f"type IN ({_marks(len(types))})")
        params.extend(types)
    if before_id is not None:
        clauses.append("id < ?")
        params.append(int(before_id))
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def list_events(
    *,
    types: Sequence[str] | None = None,
    before_id: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Events newest first (activity log)."""
    page, skip = _page(limit, offset)
    where, params = _event_filters(types, before_id)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT id, type, payload, created_at FROM events{where}"
            " ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, page, skip),
        ).fetchall()
    return [_event_view(row) for row in rows]


def count_events(*, types: Sequence[str] | None = None) -> int:
    where, params = _event_filters(types, None)
    with connect() as conn:
        return int(
            conn.execute(f"SELECT COUNT(*) FROM events{where}", params).fetchone()[0]
        )


# ---------------------------------------------------------------------------
# Meta (internal state: legacy import, store refresh)
# ---------------------------------------------------------------------------
def get_meta(key: str) -> Any:
    with connect() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else _loads(row["value"])


def _set_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at",
        (key, _json(value), _utc_now()),
    )


def set_meta(key: str, value: Any) -> None:
    with write() as conn:
        _set_meta(conn, key, value)


# ---------------------------------------------------------------------------
# Settings (edited in the GUI; unset = the default)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Setting:
    key: str
    kind: type
    default: Callable[[], Any]
    minimum: int | None = None
    maximum: int | None = None

    def parse(self, value: Any) -> Any:
        """The value to store, or ValueError."""
        if self.kind is bool:
            if isinstance(value, bool):
                return value
            raise ValueError(f"{self.key} must be true or false")
        if self.kind is int:
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError(f"{self.key} must be a number")
            if isinstance(value, float) and not value.is_integer():
                raise ValueError(f"{self.key} must be a whole number")
            number = int(value)
            if self.minimum is not None and number < self.minimum:
                raise ValueError(f"{self.key} must be at least {self.minimum}")
            if self.maximum is not None and number > self.maximum:
                raise ValueError(f"{self.key} must be at most {self.maximum}")
            return number
        raise ValueError(f"{self.key}: unsupported setting type")


SETTINGS: dict[str, Setting] = {
    setting.key: setting
    for setting in (
        Setting(
            "scan_interval_seconds",
            int,
            lambda: config.SCAN_INTERVAL_SECONDS,
            config.MIN_SCAN_INTERVAL_SECONDS,
            config.MAX_SCAN_INTERVAL_SECONDS,
        ),
        # Scheduled scans paused (manual scans from the GUI still run).
        Setting("scans_paused", bool, lambda: False),
        Setting("notify_new_offers", bool, lambda: True),
        Setting("notify_price_drops", bool, lambda: True),
        # Send the product photo with the message (text only otherwise).
        Setting("send_photos", bool, lambda: True),
    )
}


def _stored_settings(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    return {
        row["key"]: row
        for row in conn.execute(
            "SELECT key, value, updated_at, updated_by FROM settings"
        )
    }


def get_settings() -> dict[str, Any]:
    """Effective values of every setting (defaults filled in)."""
    with connect() as conn:
        stored = _stored_settings(conn)
    values: dict[str, Any] = {}
    for key, setting in SETTINGS.items():
        value = setting.default()
        if key in stored:
            try:
                value = setting.parse(_loads(stored[key]["value"]))
            except ValueError:
                logger.warning("Ignoring the invalid stored setting %s", key)
        values[key] = value
    return values


def get_settings_detail() -> dict[str, dict[str, Any]]:
    """Per setting: value, default, source (default / console) and who set it."""
    with connect() as conn:
        stored = _stored_settings(conn)
    detail: dict[str, dict[str, Any]] = {}
    for key, setting in SETTINGS.items():
        default = setting.default()
        item = {
            "value": default,
            "default": default,
            "source": "default",
            "updated_at": None,
            "updated_by": None,
            "minimum": setting.minimum,
            "maximum": setting.maximum,
            "type": setting.kind.__name__,
        }
        row = stored.get(key)
        if row is not None:
            try:
                item["value"] = setting.parse(_loads(row["value"]))
                item["source"] = "console"
                item["updated_at"] = row["updated_at"]
                item["updated_by"] = row["updated_by"]
            except ValueError:
                pass
        detail[key] = item
    return detail


def update_settings(values: Mapping[str, Any], *, actor: str | None) -> dict[str, Any]:
    """Store some settings (``None`` resets one to its default).

    Every value is validated first (ValueError, nothing stored); returns the
    changed keys with their new effective values.
    """
    parsed: dict[str, Any] = {}
    for key, value in values.items():
        setting = SETTINGS.get(key)
        if setting is None:
            raise ValueError(f"unknown setting {key!r}")
        parsed[key] = None if value is None else setting.parse(value)
    if not parsed:
        return {}
    now = _utc_now()
    changed: dict[str, Any] = {}
    with write() as conn:
        stored = _stored_settings(conn)
        for key, value in parsed.items():
            before = (
                SETTINGS[key].parse(_loads(stored[key]["value"]))
                if key in stored
                else SETTINGS[key].default()
            )
            if value is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
                after = SETTINGS[key].default()
            else:
                conn.execute(
                    "INSERT INTO settings (key, value, updated_at, updated_by)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET"
                    " value = excluded.value, updated_at = excluded.updated_at,"
                    " updated_by = excluded.updated_by",
                    (key, _json(value), now, actor),
                )
                after = value
            if after != before:
                changed[key] = after
        if changed:
            _append_event(
                conn,
                EventType.SETTINGS_UPDATED,
                {"changes": changed, "actor": actor},
                now,
            )
    return changed


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------
_STORE_COLUMNS = (
    "id, name, city, kind, enabled, in_catalogue, created_at, updated_at,"
    " catalogue_seen_at"
)


def _store_view(row: sqlite3.Row | Mapping[str, Any]) -> dict[str, Any]:
    item = dict(row)
    item["enabled"] = bool(item.get("enabled"))
    item["in_catalogue"] = bool(item.get("in_catalogue"))
    return item


def list_stores(*, enabled_only: bool = False) -> list[dict[str, Any]]:
    where = " WHERE enabled = 1" if enabled_only else ""
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_STORE_COLUMNS} FROM stores{where} ORDER BY name COLLATE NOCASE"
        ).fetchall()
    return [_store_view(row) for row in rows]


def get_store(store_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            f"SELECT {_STORE_COLUMNS} FROM stores WHERE id = ?", (str(store_id),)
        ).fetchone()
    return None if row is None else _store_view(row)


def enabled_store_ids() -> list[str]:
    with connect() as conn:
        rows = conn.execute("SELECT id FROM stores WHERE enabled = 1 ORDER BY id")
        return [str(row[0]) for row in rows]


def set_store_enabled(store_id: str, enabled: bool, *, actor: str | None) -> bool:
    """Enable or disable a store; False if there is no such store."""
    now = _utc_now()
    with write() as conn:
        cur = conn.execute(
            "UPDATE stores SET enabled = ?, updated_at = ? WHERE id = ? AND enabled != ?",
            (int(bool(enabled)), now, str(store_id), int(bool(enabled))),
        )
        if cur.rowcount:
            _append_event(
                conn,
                EventType.STORE_UPDATED,
                {"store_id": str(store_id), "enabled": bool(enabled), "actor": actor},
                now,
            )
            return True
        row = conn.execute("SELECT 1 FROM stores WHERE id = ?", (str(store_id),))
        return row.fetchone() is not None


def ensure_store(
    conn: sqlite3.Connection, store_id: str, name: str, *, enabled: bool
) -> None:
    """Insert a store if missing (inside the caller's transaction)."""
    now = _utc_now()
    conn.execute(
        "INSERT INTO stores (id, name, enabled, in_catalogue, created_at, updated_at)"
        " VALUES (?, ?, ?, 1, ?, ?) ON CONFLICT(id) DO UPDATE SET"
        " enabled = MAX(stores.enabled, excluded.enabled)",
        (str(store_id), name, int(enabled), now, now),
    )


def refresh_store_catalogue(stores: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Merge the store list downloaded from IKEA.

    New stores are added disabled; known ones get their name, city and kind
    updated; stores missing from the list are kept (with ``in_catalogue = 0``,
    the GUI flags them) and keep their ``enabled`` flag. An empty list changes
    nothing (an outage must not empty the catalogue).
    """
    if not stores:
        return {"added": 0, "updated": 0, "missing": 0, "total": 0}
    now = _utc_now()
    added = updated = 0
    seen: list[str] = []
    with write() as conn:
        for store in stores:
            store_id = str(store["id"])
            seen.append(store_id)
            name = _clean_text(store.get("name"), 200) or store_id
            city = _clean_text(store.get("city"), 200)
            kind = _clean_text(store.get("kind"), 32)
            before = conn.execute(
                "SELECT name, city, kind, in_catalogue FROM stores WHERE id = ?",
                (store_id,),
            ).fetchone()
            if before is None:
                conn.execute(
                    "INSERT INTO stores (id, name, city, kind, enabled, in_catalogue,"
                    " created_at, updated_at, catalogue_seen_at)"
                    " VALUES (?, ?, ?, ?, 0, 1, ?, ?, ?)",
                    (store_id, name, city, kind, now, now, now),
                )
                added += 1
                continue
            changed = (before["name"], before["city"], before["kind"]) != (
                name,
                city,
                kind,
            ) or not before["in_catalogue"]
            conn.execute(
                "UPDATE stores SET name = ?, city = ?, kind = ?, in_catalogue = 1,"
                " catalogue_seen_at = ?, updated_at = CASE WHEN ? THEN ?"
                " ELSE updated_at END WHERE id = ?",
                (name, city, kind, now, int(changed), now, store_id),
            )
            updated += int(changed)
        missing = conn.execute(
            f"UPDATE stores SET in_catalogue = 0, updated_at = ?"
            f" WHERE in_catalogue = 1 AND id NOT IN ({_marks(len(seen))})",
            (now, *seen),
        ).rowcount
        result = {
            "added": added,
            "updated": updated,
            "missing": missing,
            "total": len(seen),
        }
        _set_meta(conn, "stores_refreshed_at", now)
        _append_event(conn, EventType.STORES_REFRESHED, result, now)
    return result


def count_stores() -> int:
    with connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM stores").fetchone()[0])


# ---------------------------------------------------------------------------
# Watches (the products an administrator watches)
# ---------------------------------------------------------------------------
_WATCH_COLUMNS = (
    "id, query, match_mode, max_price, store_ids, enabled, note, created_at,"
    " created_by, updated_at, updated_by, criteria_changed_at, last_scan_at,"
    " last_scan_status, last_match_at"
)
_CRITERIA_FIELDS = ("query", "match_mode", "max_price", "store_ids")
_WATCH_FIELDS = frozenset((*_CRITERIA_FIELDS, "enabled", "note"))


def _watch_view(row: sqlite3.Row | Mapping[str, Any]) -> dict[str, Any]:
    item = dict(row)
    stores = _loads(item.get("store_ids"))
    item["store_ids"] = [str(s) for s in stores] if isinstance(stores, list) else None
    item["enabled"] = bool(item.get("enabled"))
    return item


def _clean_watch_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Validate watch fields (ValueError with a message for the GUI)."""
    clean: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in _WATCH_FIELDS:
            raise ValueError(f"unknown field {key!r}")
        if key == "query":
            query = _clean_text(value, MAX_QUERY_LENGTH + 1)
            if not query or len(query) < 2:
                raise ValueError("the product name needs at least 2 characters")
            if len(query) > MAX_QUERY_LENGTH:
                raise ValueError(f"the product name is longer than {MAX_QUERY_LENGTH}")
            clean[key] = query
        elif key == "match_mode":
            try:
                clean[key] = MatchMode(value).value
            except ValueError:
                raise ValueError(f"invalid match mode {value!r}") from None
        elif key == "max_price":
            if value is None or value == "":
                clean[key] = None
            elif isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError("the maximum price must be a number")
            elif not 0 < float(value) < 1_000_000:
                raise ValueError("the maximum price must be above 0")
            else:
                clean[key] = round(float(value), 2)
        elif key == "store_ids":
            if value is None:
                clean[key] = None
            else:
                if isinstance(value, str) or not isinstance(value, Iterable):
                    raise ValueError("store_ids must be a list")
                ids = sorted({str(item).strip() for item in value if str(item).strip()})
                if not ids:
                    raise ValueError("choose at least one store, or all stores")
                if len(ids) > 200 or any(len(item) > 16 for item in ids):
                    raise ValueError("invalid store list")
                clean[key] = _json(ids)
        elif key == "enabled":
            clean[key] = int(bool(value))
        elif key == "note":
            clean[key] = _clean_text(value, MAX_NOTE_LENGTH)
    return clean


def _unknown_stores(conn: sqlite3.Connection, store_ids_json: str | None) -> list[str]:
    ids = _loads(store_ids_json)
    if not ids:
        return []
    known = {
        str(row[0])
        for row in conn.execute(
            f"SELECT id FROM stores WHERE id IN ({_marks(len(ids))})", ids
        )
    }
    return [item for item in ids if item not in known]


def list_watches(*, enabled_only: bool = False) -> list[dict[str, Any]]:
    where = " WHERE enabled = 1" if enabled_only else ""
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_WATCH_COLUMNS} FROM watches{where} ORDER BY query COLLATE NOCASE, id"
        ).fetchall()
    return [_watch_view(row) for row in rows]


def get_watch(watch_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            f"SELECT {_WATCH_COLUMNS} FROM watches WHERE id = ?", (int(watch_id),)
        ).fetchone()
    return None if row is None else _watch_view(row)


def create_watch(
    query: str,
    *,
    match_mode: str = MatchMode.WORDS,
    max_price: float | None = None,
    store_ids: Sequence[str] | None = None,
    enabled: bool = True,
    note: str | None = None,
    actor: str | None = None,
) -> int:
    """Add a watched product; ValueError for invalid fields or a duplicate."""
    clean = _clean_watch_fields(
        {
            "query": query,
            "match_mode": match_mode,
            "max_price": max_price,
            "store_ids": store_ids,
            "enabled": enabled,
            "note": note,
        }
    )
    now = _utc_now()
    with write() as conn:
        count = conn.execute("SELECT COUNT(*) FROM watches").fetchone()[0]
        if count >= MAX_WATCHES:
            raise ValueError(f"at most {MAX_WATCHES} watched products")
        unknown = _unknown_stores(conn, clean["store_ids"])
        if unknown:
            raise ValueError(f"unknown stores: {', '.join(unknown)}")
        duplicate = conn.execute(
            "SELECT id FROM watches WHERE query = ? COLLATE NOCASE AND match_mode = ?"
            " AND COALESCE(store_ids, '') = COALESCE(?, '')"
            " AND COALESCE(max_price, -1) = COALESCE(?, -1)",
            (
                clean["query"],
                clean["match_mode"],
                clean["store_ids"],
                clean["max_price"],
            ),
        ).fetchone()
        if duplicate is not None:
            raise ValueError("this product is already watched with the same criteria")
        cur = conn.execute(
            "INSERT INTO watches (query, match_mode, max_price, store_ids, enabled,"
            " note, created_at, created_by, updated_at, updated_by,"
            " criteria_changed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean["query"],
                clean["match_mode"],
                clean["max_price"],
                clean["store_ids"],
                clean["enabled"],
                clean["note"],
                now,
                actor,
                now,
                actor,
                now,
            ),
        )
        watch_id = int(cur.lastrowid or 0)
        _append_event(
            conn,
            EventType.WATCH_CREATED,
            {"watch_id": watch_id, "query": clean["query"], "actor": actor},
            now,
        )
    return watch_id


def update_watch(watch_id: int, *, actor: str | None, **fields: Any) -> bool:
    """Change some fields of a watch; False if there is no such watch.

    Changing the criteria (query, match mode, maximum price, stores) records
    ``criteria_changed_at``: the next scan re-evaluates the matches, and an
    offer that stops matching because of the change is not reported as sold.
    """
    clean = _clean_watch_fields(fields)
    if not clean:
        return get_watch(watch_id) is not None
    now = _utc_now()
    with write() as conn:
        before = conn.execute(
            f"SELECT {_WATCH_COLUMNS} FROM watches WHERE id = ?", (int(watch_id),)
        ).fetchone()
        if before is None:
            return False
        if "store_ids" in clean:
            unknown = _unknown_stores(conn, clean["store_ids"])
            if unknown:
                raise ValueError(f"unknown stores: {', '.join(unknown)}")
        changes = {key: value for key, value in clean.items() if before[key] != value}
        if not changes:
            return True
        assignments = [f"{key} = ?" for key in changes]
        params: list[Any] = list(changes.values())
        if any(key in _CRITERIA_FIELDS for key in changes):
            assignments.append("criteria_changed_at = ?")
            params.append(now)
        assignments += ["updated_at = ?", "updated_by = ?"]
        params += [now, actor, int(watch_id)]
        conn.execute(
            f"UPDATE watches SET {', '.join(assignments)} WHERE id = ?", params
        )
        if changes.get("enabled") == 0:
            # A disabled watch is not searched: its offers are not "available".
            conn.execute(
                "UPDATE watch_matches SET active = 0, ended_at = ?"
                " WHERE watch_id = ? AND active = 1",
                (now, int(watch_id)),
            )
        shown = {
            key: (_loads(value) if key == "store_ids" else value)
            for key, value in changes.items()
        }
        if "enabled" in shown:
            shown["enabled"] = bool(shown["enabled"])
        _append_event(
            conn,
            EventType.WATCH_UPDATED,
            {"watch_id": int(watch_id), "changes": shown, "actor": actor},
            now,
        )
    return True


def delete_watch(watch_id: int, *, actor: str | None) -> bool:
    """Delete a watch and its matches (the offers and their history stay)."""
    now = _utc_now()
    with write() as conn:
        row = conn.execute(
            "DELETE FROM watches WHERE id = ? RETURNING query", (int(watch_id),)
        ).fetchone()
        if row is None:
            return False
        _append_event(
            conn,
            EventType.WATCH_DELETED,
            {"watch_id": int(watch_id), "query": row["query"], "actor": actor},
            now,
        )
    return True


# ---------------------------------------------------------------------------
# Offers
# ---------------------------------------------------------------------------
OFFER_FIELDS = (
    "title",
    "description",
    "price",
    "original_price",
    "currency",
    "condition",
    "reason_code",
    "reason",
    "additional_info",
    "in_box",
    "image_url",
    "url",
)
_OFFER_COLUMNS = (
    "o.id, o.ikea_id, o.store_id, s.name AS store_name, o.title, o.description,"
    " o.price, o.original_price, o.currency, o.condition, o.reason_code, o.reason,"
    " o.additional_info, o.in_box, o.image_url, o.url, o.first_seen_at,"
    " o.last_seen_at, o.gone_at,"
    " CASE WHEN o.original_price > 0 AND o.price IS NOT NULL"
    " AND o.price < o.original_price"
    " THEN CAST(ROUND((1 - o.price / o.original_price) * 100) AS INTEGER)"
    " END AS discount_percent,"
    " (SELECT json_group_array(json_object('id', w.id, 'query', w.query,"
    " 'active', m.active)) FROM watch_matches m JOIN watches w ON w.id = m.watch_id"
    " WHERE m.offer_id = o.id) AS watches"
)
OFFER_SORT_COLUMNS: dict[str, str] = {
    "first_seen": "o.first_seen_at",
    "last_seen": "o.last_seen_at",
    "price": "o.price",
    "discount": "discount_percent",
    "title": "o.title COLLATE NOCASE",
    "store": "store_name COLLATE NOCASE",
}
_SORT_ORDERS = {"asc": "ASC", "desc": "DESC"}


def _offer_view(row: sqlite3.Row | Mapping[str, Any]) -> dict[str, Any]:
    item = dict(row)
    watches = _loads(item.get("watches"), [])
    item["watches"] = [
        {"id": int(w["id"]), "query": w["query"], "active": bool(w["active"])}
        for w in watches
        if isinstance(w, dict) and w.get("id") is not None
    ]
    item["in_box"] = None if item.get("in_box") is None else bool(item["in_box"])
    item["available"] = item.get("gone_at") is None and any(
        w["active"] for w in item["watches"]
    )
    return item


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class OfferFilters:
    status: str = OfferStatus.AVAILABLE
    store_ids: Sequence[str] | None = None
    watch_id: int | None = None
    q: str | None = None
    since: str | None = None  # first seen at or after this instant
    max_price: float | None = None

    def where(self) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if self.status == OfferStatus.AVAILABLE:
            # Listed by IKEA and matching a watched product right now.
            clauses.append(
                "o.gone_at IS NULL AND EXISTS (SELECT 1 FROM watch_matches m"
                " WHERE m.offer_id = o.id AND m.active = 1)"
            )
        elif self.status == OfferStatus.GONE:
            clauses.append("o.gone_at IS NOT NULL")
        if self.store_ids:
            clauses.append(f"o.store_id IN ({_marks(len(self.store_ids))})")
            params.extend(str(s) for s in self.store_ids)
        if self.watch_id is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM watch_matches m WHERE m.offer_id = o.id"
                " AND m.watch_id = ?)"
            )
            params.append(int(self.watch_id))
        if self.q:
            pattern = f"%{_escape_like(self.q)}%"
            clauses.append(
                "(o.title LIKE ? ESCAPE '\\' OR o.description LIKE ? ESCAPE '\\'"
                " OR o.ikea_id = ?)"
            )
            params.extend([pattern, pattern, self.q])
        if self.since:
            clauses.append("o.first_seen_at >= ?")
            params.append(canonical_iso(self.since))
        if self.max_price is not None:
            clauses.append("o.price <= ?")
            params.append(float(self.max_price))
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def list_offers(
    filters: OfferFilters | None = None,
    *,
    sort: str = "first_seen",
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    filters = filters or OfferFilters()
    page, skip = _page(limit, offset)
    column = OFFER_SORT_COLUMNS.get(sort, OFFER_SORT_COLUMNS["first_seen"])
    direction = _SORT_ORDERS.get(order, "DESC")
    where, params = filters.where()
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_OFFER_COLUMNS} FROM offers o"
            f" LEFT JOIN stores s ON s.id = o.store_id{where}"
            f" ORDER BY {column} {direction} NULLS LAST, o.id DESC LIMIT ? OFFSET ?",
            (*params, page, skip),
        ).fetchall()
    return [_offer_view(row) for row in rows]


def count_offers(filters: OfferFilters | None = None) -> int:
    where, params = (filters or OfferFilters()).where()
    with connect() as conn:
        row = conn.execute(f"SELECT COUNT(*) FROM offers o{where}", params).fetchone()
    return int(row[0])


def get_offer(offer_id: int) -> dict[str, Any] | None:
    """An offer with its price history and notifications."""
    with read_snapshot() as conn:
        row = conn.execute(
            f"SELECT {_OFFER_COLUMNS} FROM offers o"
            " LEFT JOIN stores s ON s.id = o.store_id WHERE o.id = ?",
            (int(offer_id),),
        ).fetchone()
        if row is None:
            return None
        offer = _offer_view(row)
        offer["prices"] = _dicts(
            conn.execute(
                "SELECT price, seen_at FROM offer_prices WHERE offer_id = ? ORDER BY id",
                (int(offer_id),),
            )
        )
        offer["notifications"] = _dicts(
            conn.execute(
                "SELECT id, chat_id, kind, status, price, error, created_at"
                " FROM notifications WHERE offer_id = ? ORDER BY id DESC LIMIT 100",
                (int(offer_id),),
            )
        )
        offer["matches"] = _dicts(
            conn.execute(
                "SELECT m.watch_id, w.query, m.active, m.first_matched_at,"
                " m.last_matched_at, m.ended_at, m.notified_at, m.notified_price"
                " FROM watch_matches m JOIN watches w ON w.id = m.watch_id"
                " WHERE m.offer_id = ? ORDER BY m.first_matched_at",
                (int(offer_id),),
            )
        )
    for match in offer["matches"]:
        match["active"] = bool(match["active"])
    return offer


# ---------------------------------------------------------------------------
# Scanner side: applying the results of one search
# ---------------------------------------------------------------------------
@dataclass
class WatchScanOutcome:
    """What applying one product search changed."""

    items: int = 0
    matches: int = 0
    created: list[int] = field(default_factory=list)  # offers seen for the first time
    new_matches: list[int] = field(default_factory=list)  # offer ids
    price_changes: list[tuple[int, float | None, float | None]] = field(
        default_factory=list
    )
    back: list[int] = field(default_factory=list)  # offers seen again
    ended: int = 0  # matches that stopped matching
    gone_candidates: list[int] = field(default_factory=list)
    # The watch was deleted or its criteria edited while the scan ran: the
    # results answer the old criteria, so no match was recorded or ended.
    stale: bool = False


def _offer_key(item: Mapping[str, Any]) -> tuple[str, str]:
    return str(item["store_id"]), str(item["ikea_id"])


def _offer_values(item: Mapping[str, Any]) -> dict[str, Any]:
    values = {key: item.get(key) for key in OFFER_FIELDS}
    values["title"] = _clean_text(values["title"], 200) or "?"
    for key in ("description", "reason", "additional_info"):
        values[key] = _clean_text(values[key], MAX_TEXT_LENGTH)
    for key in ("currency", "condition", "reason_code"):
        values[key] = _clean_text(values[key], 64)
    for key in ("price", "original_price"):
        value = values[key]
        values[key] = (
            round(float(value), 2)
            if isinstance(value, int | float) and not isinstance(value, bool)
            else None
        )
    values["in_box"] = _bool_int(values["in_box"])
    return values


def _upsert_offer(
    conn: sqlite3.Connection,
    item: Mapping[str, Any],
    seen_at: str,
    outcome: WatchScanOutcome,
    *,
    create: bool,
) -> int | None:
    """Insert or refresh one offer; its id (None: unknown and ``create`` false).

    A new price is appended to ``offer_prices``; an offer that had been marked
    gone and is listed again is "back" (``gone_at`` cleared).
    """
    store_id, ikea_id = _offer_key(item)
    values = _offer_values(item)
    row = conn.execute(
        "SELECT id, price, gone_at FROM offers WHERE store_id = ? AND ikea_id = ?",
        (store_id, ikea_id),
    ).fetchone()
    if row is None:
        if not create:
            return None
        cur = conn.execute(
            f"INSERT INTO offers (ikea_id, store_id, {', '.join(OFFER_FIELDS)},"
            f" first_seen_at, last_seen_at) VALUES"
            f" (?, ?, {_marks(len(OFFER_FIELDS))}, ?, ?)",
            (ikea_id, store_id, *values.values(), seen_at, seen_at),
        )
        offer_id = int(cur.lastrowid or 0)
        outcome.created.append(offer_id)
        if values["price"] is not None:
            conn.execute(
                "INSERT INTO offer_prices (offer_id, price, seen_at) VALUES (?, ?, ?)",
                (offer_id, values["price"], seen_at),
            )
        return offer_id
    offer_id = int(row["id"])
    old_price = row["price"]
    conn.execute(
        f"UPDATE offers SET {', '.join(f'{key} = ?' for key in OFFER_FIELDS)},"
        " last_seen_at = ?, gone_at = NULL WHERE id = ?",
        (*values.values(), seen_at, offer_id),
    )
    new_price = values["price"]
    if new_price is not None and (
        old_price is None or abs(float(old_price) - new_price) > PRICE_EPSILON
    ):
        conn.execute(
            "INSERT INTO offer_prices (offer_id, price, seen_at) VALUES (?, ?, ?)",
            (offer_id, new_price, seen_at),
        )
        outcome.price_changes.append((offer_id, old_price, new_price))
        if old_price is not None and new_price < float(old_price) - PRICE_EPSILON:
            _append_event(
                conn,
                EventType.OFFER_PRICE_DROP,
                {
                    "offer_id": offer_id,
                    "title": values["title"],
                    "store_id": store_id,
                    "old_price": float(old_price),
                    "price": new_price,
                },
                seen_at,
            )
    if row["gone_at"] is not None:
        outcome.back.append(offer_id)
        _append_event(
            conn,
            EventType.OFFER_BACK,
            {"offer_id": offer_id, "title": values["title"], "store_id": store_id},
            seen_at,
        )
    return offer_id


def apply_watch_scan(
    *,
    run_id: int | None,
    watch: Mapping[str, Any],
    store_ids: Sequence[str],
    items: Sequence[Mapping[str, Any]],
    matched: Iterable[tuple[str, str]],
    complete: bool,
    result: Mapping[str, Any],
    seen_at: str | None = None,
) -> WatchScanOutcome:
    """Record the results of one product search, in one transaction.

    ``items`` are every offer IKEA returned (dicts with ``ikea_id``,
    ``store_id`` and :data:`OFFER_FIELDS`), ``matched`` the keys
    ``(store_id, ikea_id)`` of those that satisfy the watch's criteria.
    Matching offers are inserted or refreshed and their match recorded; the
    other items only refresh offers already known (so a known offer above a
    lowered maximum price is not taken for sold).

    When the search was ``complete`` (every page read, no error), the active
    matches of this watch in ``store_ids`` that were not matched are ended;
    those whose offer was not even listed are returned as
    ``gone_candidates`` (see :func:`mark_gone`). ``result`` becomes the
    ``scan_results`` row (status, pages, requests, total, duration_ms,
    error, http_status).
    """
    now = seen_at or _utc_now()
    watch_id = int(watch["id"])
    matched_keys = set(matched)
    listed_keys = {_offer_key(item) for item in items}
    outcome = WatchScanOutcome(items=len(items))
    with write() as conn:
        current = conn.execute(
            "SELECT criteria_changed_at FROM watches WHERE id = ?", (watch_id,)
        ).fetchone()
        if current is None or str(current["criteria_changed_at"]) != str(
            watch.get("criteria_changed_at")
        ):
            # Deleted or edited after the scan read it: refresh the offers
            # already known, record the result, touch no match.
            outcome.stale = True
            for item in items:
                _upsert_offer(conn, item, now, outcome, create=False)
            if run_id is not None:
                reason = "deleted" if current is None else "changed"
                _insert_scan_result(
                    conn,
                    run_id,
                    {**watch, "id": None if current is None else watch_id},
                    store_ids,
                    outcome,
                    {
                        **result,
                        "status": ResultStatus.SKIPPED,
                        "error": f"the product was {reason} during the scan",
                    },
                    now,
                )
            return outcome
        matched_ids: set[int] = set()
        for item in items:
            key = _offer_key(item)
            offer_id = _upsert_offer(
                conn, item, now, outcome, create=key in matched_keys
            )
            if offer_id is None or key not in matched_keys:
                continue
            matched_ids.add(offer_id)
            existing = conn.execute(
                "SELECT active FROM watch_matches WHERE watch_id = ? AND offer_id = ?",
                (watch_id, offer_id),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO watch_matches (watch_id, offer_id, active,"
                    " first_matched_at, last_matched_at) VALUES (?, ?, 1, ?, ?)",
                    (watch_id, offer_id, now, now),
                )
                outcome.new_matches.append(offer_id)
                if offer_id in outcome.created:
                    _append_event(
                        conn,
                        EventType.OFFER_NEW,
                        {
                            "offer_id": offer_id,
                            "title": _clean_text(item.get("title"), 200),
                            "price": item.get("price"),
                            "store_id": key[0],
                            "watch_id": watch_id,
                            "query": watch.get("query"),
                        },
                        now,
                    )
            else:
                conn.execute(
                    "UPDATE watch_matches SET active = 1, ended_at = NULL,"
                    " last_matched_at = ? WHERE watch_id = ? AND offer_id = ?",
                    (now, watch_id, offer_id),
                )
        outcome.matches = len(matched_ids)
        if complete and store_ids:
            # Every active match of this watch that the search did not
            # confirm ends: also those in stores no longer searched (removed
            # from the watch, or disabled). Only an offer of a searched store
            # that the search did not even list may have been sold, and only
            # if the match was confirmed under the current criteria (a new
            # query, price or store list does not mean "sold").
            criteria_at = str(watch.get("criteria_changed_at") or "")
            searched = {str(s) for s in store_ids}
            active = conn.execute(
                "SELECT m.offer_id, m.last_matched_at, o.store_id, o.ikea_id"
                " FROM watch_matches m JOIN offers o ON o.id = m.offer_id"
                " WHERE m.watch_id = ? AND m.active = 1",
                (watch_id,),
            ).fetchall()
            for row in active:
                if int(row["offer_id"]) in matched_ids:
                    continue
                conn.execute(
                    "UPDATE watch_matches SET active = 0, ended_at = ?"
                    " WHERE watch_id = ? AND offer_id = ?",
                    (now, watch_id, row["offer_id"]),
                )
                outcome.ended += 1
                if (
                    str(row["store_id"]) in searched
                    and (row["store_id"], row["ikea_id"]) not in listed_keys
                    and str(row["last_matched_at"]) >= criteria_at
                ):
                    outcome.gone_candidates.append(int(row["offer_id"]))
        status = str(result.get("status") or ResultStatus.OK)
        conn.execute(
            "UPDATE watches SET last_scan_at = ?, last_scan_status = ?,"
            " last_match_at = CASE WHEN ? > 0 THEN ? ELSE last_match_at END"
            " WHERE id = ?",
            (now, status, outcome.matches, now, watch_id),
        )
        if run_id is not None:
            _insert_scan_result(conn, run_id, watch, store_ids, outcome, result, now)
    return outcome


def _insert_scan_result(
    conn: sqlite3.Connection,
    run_id: int,
    watch: Mapping[str, Any],
    store_ids: Sequence[str],
    outcome: WatchScanOutcome | None,
    result: Mapping[str, Any],
    now: str,
) -> None:
    conn.execute(
        "INSERT INTO scan_results (run_id, watch_id, query, match_mode, store_ids,"
        " status, http_status, pages, requests, items, total, matches, new_matches,"
        " duration_ms, error, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            int(run_id),
            watch.get("id"),
            str(watch.get("query") or "?"),
            watch.get("match_mode"),
            _json([str(s) for s in store_ids]),
            str(result.get("status") or ResultStatus.OK),
            result.get("http_status"),
            int(result.get("pages") or 0),
            int(result.get("requests") or 0),
            outcome.items if outcome else 0,
            result.get("total"),
            outcome.matches if outcome else 0,
            len(outcome.new_matches) if outcome else 0,
            result.get("duration_ms"),
            _truncate(result.get("error")),
            now,
        ),
    )


def record_failed_search(
    *,
    run_id: int | None,
    watch: Mapping[str, Any],
    store_ids: Sequence[str],
    result: Mapping[str, Any],
) -> None:
    """A search that failed or was skipped: its result row.

    A skipped search (no enabled store left for the watch) also ends the
    watch's active matches: none of its offers is in a store it covers.
    """
    now = _utc_now()
    status = str(result.get("status") or ResultStatus.ERROR)
    with write() as conn:
        exists = conn.execute(
            "SELECT 1 FROM watches WHERE id = ?", (watch.get("id"),)
        ).fetchone()
        if exists is not None:
            conn.execute(
                "UPDATE watches SET last_scan_at = ?, last_scan_status = ?"
                " WHERE id = ?",
                (now, status, watch.get("id")),
            )
            if status == ResultStatus.SKIPPED:
                conn.execute(
                    "UPDATE watch_matches SET active = 0, ended_at = ?"
                    " WHERE watch_id = ? AND active = 1",
                    (now, watch.get("id")),
                )
        if run_id is not None:
            row_watch = watch if exists is not None else {**watch, "id": None}
            _insert_scan_result(conn, run_id, row_watch, store_ids, None, result, now)


def mark_gone(offer_ids: Iterable[int], *, not_seen_since: str) -> list[int]:
    """Mark offers as no longer available, if no search saw them since
    ``not_seen_since`` (the start of the scan); their matches end too."""
    ids = sorted({int(i) for i in offer_ids})
    if not ids:
        return []
    now = _utc_now()
    gone: list[int] = []
    with write() as conn:
        for chunk in _chunks(ids):
            rows = conn.execute(
                f"UPDATE offers SET gone_at = ? WHERE id IN ({_marks(len(chunk))})"
                " AND gone_at IS NULL AND last_seen_at < ? RETURNING id, title, store_id",
                (now, *chunk, canonical_iso(not_seen_since)),
            ).fetchall()
            for row in rows:
                gone.append(int(row["id"]))
                _append_event(
                    conn,
                    EventType.OFFER_GONE,
                    {
                        "offer_id": int(row["id"]),
                        "title": row["title"],
                        "store_id": row["store_id"],
                    },
                    now,
                )
            if rows:
                done = [int(row["id"]) for row in rows]
                conn.execute(
                    f"UPDATE watch_matches SET active = 0, ended_at = COALESCE(ended_at, ?)"
                    f" WHERE offer_id IN ({_marks(len(done))})",
                    (now, *done),
                )
    return gone


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------
_PENDING_OFFER_COLUMNS = (
    "o.id, o.ikea_id, o.store_id, s.name AS store_name, o.title, o.description,"
    " o.price, o.original_price, o.currency, o.condition, o.reason_code, o.reason,"
    " o.additional_info, o.in_box, o.image_url, o.url, o.first_seen_at"
)


def _attach_watches(
    conn: sqlite3.Connection, offers: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    for offer in offers:
        offer["watches"] = _dicts(
            conn.execute(
                "SELECT w.id, w.query, w.max_price FROM watch_matches m"
                " JOIN watches w ON w.id = m.watch_id"
                " WHERE m.offer_id = ? AND m.active = 1 ORDER BY w.query",
                (offer["id"],),
            )
        )
    return offers


def pending_new_offers(limit: int = 50) -> list[dict[str, Any]]:
    """Available offers with an active match never announced (and not given
    up after :data:`MAX_NOTIFY_ATTEMPTS` failed attempts), oldest first."""
    with read_snapshot() as conn:
        offers = _dicts(
            conn.execute(
                f"SELECT {_PENDING_OFFER_COLUMNS} FROM offers o"
                " LEFT JOIN stores s ON s.id = o.store_id"
                " WHERE o.gone_at IS NULL AND EXISTS (SELECT 1 FROM watch_matches m"
                " WHERE m.offer_id = o.id AND m.active = 1)"
                " AND NOT EXISTS (SELECT 1 FROM watch_matches m"
                " WHERE m.offer_id = o.id AND m.notified_at IS NOT NULL)"
                " AND NOT EXISTS (SELECT 1 FROM watch_matches m WHERE m.offer_id = o.id"
                f" AND m.notify_attempts >= {MAX_NOTIFY_ATTEMPTS})"
                " ORDER BY o.first_seen_at, o.id LIMIT ?",
                (max(1, int(limit)),),
            )
        )
        return _attach_watches(conn, offers)


def pending_price_drops(limit: int = 50) -> list[dict[str, Any]]:
    """Available, announced offers now cheaper than when last announced.

    ``notified_price`` is the lowest announced price of the offer's active
    matches.
    """
    with read_snapshot() as conn:
        offers = _dicts(
            conn.execute(
                f"SELECT {_PENDING_OFFER_COLUMNS}, MIN(m.notified_price) AS notified_price"
                " FROM offers o JOIN watch_matches m ON m.offer_id = o.id"
                " LEFT JOIN stores s ON s.id = o.store_id"
                " WHERE o.gone_at IS NULL AND m.active = 1"
                " AND m.notified_at IS NOT NULL AND m.notified_price IS NOT NULL"
                " AND o.price IS NOT NULL GROUP BY o.id"
                f" HAVING o.price < MIN(m.notified_price) - {PRICE_EPSILON}"
                " ORDER BY o.id LIMIT ?",
                (max(1, int(limit)),),
            )
        )
        return _attach_watches(conn, offers)


def sent_chat_ids(offer_id: int, kind: str, *, price: float | None = None) -> set[str]:
    """Chats that already received this announcement (retries skip them)."""
    sql = (
        "SELECT DISTINCT chat_id FROM notifications WHERE offer_id = ? AND kind = ?"
        " AND status = 'sent'"
    )
    params: list[Any] = [int(offer_id), str(kind)]
    if price is not None:
        sql += " AND ABS(price - ?) <= ?"
        params += [float(price), PRICE_EPSILON]
    with connect() as conn:
        return {str(row[0]) for row in conn.execute(sql, params)}


def record_notification(
    *,
    chat_id: str,
    kind: str,
    status: str,
    offer_id: int | None = None,
    run_id: int | None = None,
    title: str | None = None,
    price: float | None = None,
    error: str | None = None,
    telegram_message_id: int | None = None,
) -> int:
    """Log one message (sent or failed) and update the recipient's status."""
    now = _utc_now()
    kind = NotificationKind(kind).value
    status = NotificationStatus(status).value
    with write() as conn:
        cur = conn.execute(
            "INSERT INTO notifications (offer_id, run_id, chat_id, kind, status,"
            " title, price, error, telegram_message_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                offer_id,
                run_id,
                str(chat_id),
                kind,
                status,
                _clean_text(title, 200),
                price,
                _truncate(error),
                telegram_message_id,
                now,
            ),
        )
        if status == NotificationStatus.SENT:
            conn.execute(
                "UPDATE recipients SET last_sent_at = ? WHERE chat_id = ?",
                (now, str(chat_id)),
            )
        else:
            conn.execute(
                "UPDATE recipients SET last_error = ?, last_error_at = ? WHERE chat_id = ?",
                (_truncate(error, 500), now, str(chat_id)),
            )
        _append_event(
            conn,
            (
                EventType.NOTIFICATION_SENT
                if status == NotificationStatus.SENT
                else EventType.NOTIFICATION_FAILED
            ),
            {
                "notification_id": int(cur.lastrowid or 0),
                "offer_id": offer_id,
                "kind": kind,
                "chat_id": str(chat_id),
                "error": _truncate(error, 300),
            },
            now,
        )
        return int(cur.lastrowid or 0)


def mark_announced(offer_id: int, *, kind: str, price: float | None, ok: bool) -> None:
    """After announcing an offer (``ok``: delivered to at least one chat, or
    deliberately skipped).

    ``new``: success marks every active match announced at ``price``; a
    failure counts an attempt (retried by the next scans up to
    :data:`MAX_NOTIFY_ATTEMPTS`). ``price_drop``: success records the new
    announced price; a failure leaves it for the next scan.
    """
    now = _utc_now()
    with write() as conn:
        if kind == NotificationKind.NEW:
            if ok:
                conn.execute(
                    "UPDATE watch_matches SET notified_at = ?, notified_price = ?"
                    " WHERE offer_id = ? AND active = 1 AND notified_at IS NULL",
                    (now, price, int(offer_id)),
                )
            else:
                conn.execute(
                    "UPDATE watch_matches SET notify_attempts = notify_attempts + 1"
                    " WHERE offer_id = ? AND active = 1 AND notified_at IS NULL",
                    (int(offer_id),),
                )
        elif kind == NotificationKind.PRICE_DROP and ok:
            conn.execute(
                "UPDATE watch_matches SET notified_price = ?, notified_at = ?"
                " WHERE offer_id = ? AND active = 1 AND notified_at IS NOT NULL",
                (price, now, int(offer_id)),
            )


def skip_announcements(offer_ids: Iterable[int], *, reason: str) -> int:
    """Mark pending announcements as done without sending anything
    (notifications disabled, no recipient, no bot token): they are never
    sent later, so enabling notifications does not flood a chat."""
    ids = sorted({int(i) for i in offer_ids})
    if not ids:
        return 0
    now = _utc_now()
    count = 0
    with write() as conn:
        for chunk in _chunks(ids):
            count += conn.execute(
                "UPDATE watch_matches SET notified_at = ?, notified_price = ("
                " SELECT price FROM offers WHERE offers.id = watch_matches.offer_id)"
                f" WHERE offer_id IN ({_marks(len(chunk))}) AND active = 1"
                " AND notified_at IS NULL",
                (now, *chunk),
            ).rowcount
        _append_event(
            conn,
            EventType.NOTIFICATIONS_SKIPPED,
            {"offers": len(ids), "reason": reason},
            now,
        )
    return count


def skip_price_drops(offer_ids: Iterable[int]) -> None:
    """Accept the current price of these offers as announced (no message)."""
    ids = sorted({int(i) for i in offer_ids})
    with write() as conn:
        for chunk in _chunks(ids):
            conn.execute(
                "UPDATE watch_matches SET notified_price = ("
                " SELECT price FROM offers WHERE offers.id = watch_matches.offer_id)"
                f" WHERE offer_id IN ({_marks(len(chunk))}) AND active = 1"
                " AND notified_at IS NOT NULL",
                tuple(chunk),
            )


_NOTIFICATION_COLUMNS = (
    "n.id, n.offer_id, n.run_id, n.chat_id, r.label AS recipient_label, n.kind,"
    " n.status, n.title, n.price, n.error, n.telegram_message_id, n.created_at,"
    " o.store_id, s.name AS store_name, o.url"
)


def _notification_filters(
    status: str | None, kind: str | None
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("n.status = ?")
        params.append(status)
    if kind:
        clauses.append("n.kind = ?")
        params.append(kind)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def list_notifications(
    *,
    status: str | None = None,
    kind: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    page, skip = _page(limit, offset)
    where, params = _notification_filters(status, kind)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_NOTIFICATION_COLUMNS} FROM notifications n"
            " LEFT JOIN recipients r ON r.chat_id = n.chat_id"
            " LEFT JOIN offers o ON o.id = n.offer_id"
            f" LEFT JOIN stores s ON s.id = o.store_id{where}"
            " ORDER BY n.id DESC LIMIT ? OFFSET ?",
            (*params, page, skip),
        ).fetchall()
    return _dicts(rows)


def count_notifications(*, status: str | None = None, kind: str | None = None) -> int:
    where, params = _notification_filters(status, kind)
    with connect() as conn:
        row = conn.execute(f"SELECT COUNT(*) FROM notifications n{where}", params)
        return int(row.fetchone()[0])


# ---------------------------------------------------------------------------
# Recipients (Telegram chats managed in the GUI)
# ---------------------------------------------------------------------------
_RECIPIENT_COLUMNS = (
    "id, chat_id, label, enabled, created_at, created_by, updated_at,"
    " last_sent_at, last_error, last_error_at"
)


def _recipient_view(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["enabled"] = bool(item["enabled"])
    return item


def _clean_chat_id(chat_id: Any) -> str:
    text = str(chat_id or "").strip()
    if not config.CHAT_ID_RE.match(text):
        raise ValueError(
            "invalid chat id: a number (negative for groups) or @channelname"
        )
    return text


def list_recipients() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_RECIPIENT_COLUMNS} FROM recipients ORDER BY id"
        ).fetchall()
    return [_recipient_view(row) for row in rows]


def get_recipient(recipient_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            f"SELECT {_RECIPIENT_COLUMNS} FROM recipients WHERE id = ?",
            (int(recipient_id),),
        ).fetchone()
    return None if row is None else _recipient_view(row)


def create_recipient(
    chat_id: str, *, label: str | None = None, actor: str | None = None
) -> int:
    """Add a Telegram chat; ValueError when invalid or already present."""
    clean_id = _clean_chat_id(chat_id)
    clean_label = _clean_text(label, MAX_LABEL_LENGTH)
    now = _utc_now()
    with write() as conn:
        count = conn.execute("SELECT COUNT(*) FROM recipients").fetchone()[0]
        if count >= MAX_RECIPIENTS:
            raise ValueError(f"at most {MAX_RECIPIENTS} recipients")
        try:
            cur = conn.execute(
                "INSERT INTO recipients (chat_id, label, enabled, created_at,"
                " created_by, updated_at) VALUES (?, ?, 1, ?, ?, ?)",
                (clean_id, clean_label, now, actor, now),
            )
        except sqlite3.IntegrityError:
            raise ValueError("this chat is already a recipient") from None
        recipient_id = int(cur.lastrowid or 0)
        _append_event(
            conn,
            EventType.RECIPIENT_CREATED,
            {"recipient_id": recipient_id, "chat_id": clean_id, "actor": actor},
            now,
        )
    return recipient_id


def update_recipient(
    recipient_id: int,
    *,
    actor: str | None,
    label: Any = ...,
    enabled: bool | None = None,
) -> bool:
    """Change the label (``None`` clears it) or the enabled flag."""
    assignments: list[str] = []
    params: list[Any] = []
    changes: dict[str, Any] = {}
    if label is not ...:
        clean = _clean_text(label, MAX_LABEL_LENGTH)
        assignments.append("label = ?")
        params.append(clean)
        changes["label"] = clean
    if enabled is not None:
        assignments.append("enabled = ?")
        params.append(int(bool(enabled)))
        changes["enabled"] = bool(enabled)
    now = _utc_now()
    with write() as conn:
        exists = conn.execute(
            "SELECT 1 FROM recipients WHERE id = ?", (int(recipient_id),)
        ).fetchone()
        if exists is None:
            return False
        if not assignments:
            return True
        conn.execute(
            f"UPDATE recipients SET {', '.join(assignments)}, updated_at = ?"
            " WHERE id = ?",
            (*params, now, int(recipient_id)),
        )
        _append_event(
            conn,
            EventType.RECIPIENT_UPDATED,
            {"recipient_id": int(recipient_id), "changes": changes, "actor": actor},
            now,
        )
    return True


def delete_recipient(recipient_id: int, *, actor: str | None) -> bool:
    now = _utc_now()
    with write() as conn:
        row = conn.execute(
            "DELETE FROM recipients WHERE id = ? RETURNING chat_id",
            (int(recipient_id),),
        ).fetchone()
        if row is None:
            return False
        _append_event(
            conn,
            EventType.RECIPIENT_DELETED,
            {
                "recipient_id": int(recipient_id),
                "chat_id": row["chat_id"],
                "actor": actor,
            },
            now,
        )
    return True


def enabled_chat_ids() -> list[str]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT chat_id FROM recipients WHERE enabled = 1 ORDER BY id"
        )
        return [str(row[0]) for row in rows]


# ---------------------------------------------------------------------------
# Scan runs
# ---------------------------------------------------------------------------
_SCAN_COLUMNS = (
    "id, trigger, status, watch_ids, requested_by, requested_at, started_at,"
    " finished_at, duration_seconds, watches, requests, items, matches, new_offers,"
    " price_drops, gone_offers, notifications_sent, notifications_failed, errors,"
    " error, version"
)
SCAN_COUNTERS = (
    "watches",
    "requests",
    "items",
    "matches",
    "new_offers",
    "price_drops",
    "gone_offers",
    "notifications_sent",
    "notifications_failed",
    "errors",
)


def _scan_view(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    ids = _loads(item.get("watch_ids"))
    item["watch_ids"] = [int(i) for i in ids] if isinstance(ids, list) else None
    return item


def _clean_watch_ids(watch_ids: Iterable[int] | None) -> str | None:
    if watch_ids is None:
        return None
    ids = sorted({int(i) for i in watch_ids})
    if not ids:
        raise ValueError("choose at least one product")
    if len(ids) > MAX_WATCHES:
        raise ValueError("too many products")
    return _json(ids)


def queue_scan(
    *, watch_ids: Iterable[int] | None = None, actor: str | None = None
) -> tuple[int, bool]:
    """Ask the scanner for a scan (all enabled products, or ``watch_ids``).

    An identical scan still waiting in the queue is reused: returns
    ``(run_id, created)``.
    """
    ids_json = _clean_watch_ids(watch_ids)
    now = _utc_now()
    with write() as conn:
        existing = conn.execute(
            "SELECT id FROM scan_runs WHERE status = 'queued'"
            " AND COALESCE(watch_ids, '') = COALESCE(?, '') ORDER BY id LIMIT 1",
            (ids_json,),
        ).fetchone()
        if existing is not None:
            return int(existing["id"]), False
        cur = conn.execute(
            "INSERT INTO scan_runs (trigger, status, watch_ids, requested_by,"
            " requested_at) VALUES (?, 'queued', ?, ?, ?)",
            (ScanTrigger.MANUAL.value, ids_json, actor, now),
        )
        run_id = int(cur.lastrowid or 0)
        _append_event(
            conn,
            EventType.SCAN_QUEUED,
            {"run_id": run_id, "watch_ids": _loads(ids_json), "actor": actor},
            now,
        )
    return run_id, True


def claim_queued_scan(*, version: str | None = None) -> dict[str, Any] | None:
    """The oldest queued scan, now running (None when the queue is empty)."""
    now = _utc_now()
    with write() as conn:
        row = conn.execute(
            f"UPDATE scan_runs SET status = 'running', started_at = ?, version = ?"
            f" WHERE id = (SELECT id FROM scan_runs WHERE status = 'queued'"
            f" ORDER BY id LIMIT 1) RETURNING {_SCAN_COLUMNS}",
            (now, version),
        ).fetchone()
        if row is None:
            return None
        _append_event(
            conn,
            EventType.SCAN_STARTED,
            {"run_id": int(row["id"]), "trigger": row["trigger"]},
            now,
        )
        return _scan_view(row)


def start_scan(trigger: str, *, version: str | None = None) -> dict[str, Any]:
    """A scheduled (or startup) scan, running from now."""
    trigger = ScanTrigger(trigger).value
    now = _utc_now()
    with write() as conn:
        row = conn.execute(
            f"INSERT INTO scan_runs (trigger, status, requested_by, requested_at,"
            f" started_at, version) VALUES (?, 'running', 'scanner', ?, ?, ?)"
            f" RETURNING {_SCAN_COLUMNS}",
            (trigger, now, now, version),
        ).fetchone()
        _append_event(
            conn,
            EventType.SCAN_STARTED,
            {"run_id": int(row["id"]), "trigger": trigger},
            now,
        )
        view = _scan_view(row)
    assert view is not None
    return view


def finish_scan(
    run_id: int,
    *,
    status: str,
    counters: Mapping[str, int],
    error: str | None = None,
) -> None:
    status = ScanStatus(status).value
    now = _utc_now()
    values = {key: int(counters.get(key) or 0) for key in SCAN_COUNTERS}
    with write() as conn:
        row = conn.execute(
            "SELECT started_at FROM scan_runs WHERE id = ?", (int(run_id),)
        ).fetchone()
        duration = None
        if row is not None and row["started_at"]:
            duration = round(max(0.0, time.time() - ts_from_iso(row["started_at"])), 3)
        conn.execute(
            f"UPDATE scan_runs SET status = ?, finished_at = ?, duration_seconds = ?,"
            f" {', '.join(f'{key} = ?' for key in values)}, error = ? WHERE id = ?",
            (status, now, duration, *values.values(), _truncate(error), int(run_id)),
        )
        _append_event(
            conn,
            EventType.SCAN_FINISHED,
            {
                "run_id": int(run_id),
                "status": status,
                "duration_seconds": duration,
                **values,
                "error": _truncate(error, 300),
            },
            now,
        )


def cancel_scan(run_id: int, *, actor: str | None) -> bool:
    """Cancel a scan still waiting in the queue."""
    now = _utc_now()
    with write() as conn:
        cur = conn.execute(
            "UPDATE scan_runs SET status = 'cancelled', finished_at = ?"
            " WHERE id = ? AND status = 'queued'",
            (now, int(run_id)),
        )
        if not cur.rowcount:
            return False
        _append_event(
            conn, EventType.SCAN_CANCELLED, {"run_id": int(run_id), "actor": actor}, now
        )
    return True


def recover_interrupted() -> dict[str, int]:
    """At scanner start: scans and commands left running by a previous
    process (crash, kill) are marked failed."""
    now = _utc_now()
    with write() as conn:
        scans = conn.execute(
            "UPDATE scan_runs SET status = 'failed', finished_at = ?,"
            " error = 'interrupted (the scanner stopped)' WHERE status = 'running'",
            (now,),
        ).rowcount
        commands = conn.execute(
            "UPDATE commands SET status = 'failed', finished_at = ?,"
            " error = 'interrupted (the scanner stopped)' WHERE status = 'running'",
            (now,),
        ).rowcount
    return {"scans": scans, "commands": commands}


def _scan_filters(status: str | None, trigger: str | None) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if trigger:
        clauses.append("trigger = ?")
        params.append(trigger)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def list_scans(
    *,
    status: str | None = None,
    trigger: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    page, skip = _page(limit, offset)
    where, params = _scan_filters(status, trigger)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_SCAN_COLUMNS} FROM scan_runs{where} ORDER BY id DESC"
            " LIMIT ? OFFSET ?",
            (*params, page, skip),
        ).fetchall()
    return [view for row in rows if (view := _scan_view(row)) is not None]


def count_scans(*, status: str | None = None, trigger: str | None = None) -> int:
    where, params = _scan_filters(status, trigger)
    with connect() as conn:
        return int(
            conn.execute(f"SELECT COUNT(*) FROM scan_runs{where}", params).fetchone()[0]
        )


def get_scan(run_id: int) -> dict[str, Any] | None:
    """A scan run with its per-product results."""
    with read_snapshot() as conn:
        scan = _scan_view(
            conn.execute(
                f"SELECT {_SCAN_COLUMNS} FROM scan_runs WHERE id = ?", (int(run_id),)
            ).fetchone()
        )
        if scan is None:
            return None
        results = _dicts(
            conn.execute(
                "SELECT id, watch_id, query, match_mode, store_ids, status, http_status,"
                " pages, requests, items, total, matches, new_matches, duration_ms,"
                " error, created_at FROM scan_results WHERE run_id = ? ORDER BY id",
                (int(run_id),),
            )
        )
    for result in results:
        stores = _loads(result.get("store_ids"), [])
        result["store_ids"] = stores if isinstance(stores, list) else []
    scan["results"] = results
    return scan


def last_finished_scan() -> dict[str, Any] | None:
    with connect() as conn:
        return _scan_view(
            conn.execute(
                f"SELECT {_SCAN_COLUMNS} FROM scan_runs"
                " WHERE status IN ('done', 'partial', 'failed') ORDER BY id DESC LIMIT 1"
            ).fetchone()
        )


def active_scans() -> list[dict[str, Any]]:
    """Queued and running scans, oldest first."""
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_SCAN_COLUMNS} FROM scan_runs"
            " WHERE status IN ('queued', 'running') ORDER BY id"
        ).fetchall()
    return [view for row in rows if (view := _scan_view(row)) is not None]


# ---------------------------------------------------------------------------
# Commands (GUI -> scanner)
# ---------------------------------------------------------------------------
_COMMAND_COLUMNS = (
    "id, kind, payload, status, requested_by, created_at, started_at, finished_at,"
    " result, error"
)
MAX_QUEUED_COMMANDS = 20


def _command_view(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    item["payload"] = _loads(item.get("payload"), {})
    item["result"] = _loads(item.get("result"))
    return item


def queue_command(
    kind: str, payload: Mapping[str, Any] | None = None, *, actor: str | None = None
) -> int:
    """Queue work for the scanner (ValueError when the queue is full)."""
    kind = CommandKind(kind).value
    now = _utc_now()
    with write() as conn:
        queued = conn.execute(
            "SELECT COUNT(*) FROM commands WHERE status = 'queued'"
        ).fetchone()[0]
        if queued >= MAX_QUEUED_COMMANDS:
            raise ValueError("too many requests waiting for the scanner")
        cur = conn.execute(
            "INSERT INTO commands (kind, payload, status, requested_by, created_at)"
            " VALUES (?, ?, 'queued', ?, ?)",
            (kind, _json(dict(payload or {})), actor, now),
        )
        command_id = int(cur.lastrowid or 0)
        _append_event(
            conn,
            EventType.COMMAND_QUEUED,
            {"command_id": command_id, "kind": kind, "actor": actor},
            now,
        )
    return command_id


def claim_command() -> dict[str, Any] | None:
    now = _utc_now()
    with write() as conn:
        row = conn.execute(
            f"UPDATE commands SET status = 'running', started_at = ?"
            f" WHERE id = (SELECT id FROM commands WHERE status = 'queued'"
            f" ORDER BY id LIMIT 1) RETURNING {_COMMAND_COLUMNS}",
            (now,),
        ).fetchone()
    return _command_view(row)


def finish_command(
    command_id: int,
    *,
    ok: bool,
    result: Mapping[str, Any] | None = None,
    error: str | None = None,
) -> None:
    now = _utc_now()
    status = CommandStatus.DONE if ok else CommandStatus.FAILED
    with write() as conn:
        row = conn.execute(
            "UPDATE commands SET status = ?, finished_at = ?, result = ?, error = ?"
            " WHERE id = ? RETURNING kind",
            (
                status.value,
                now,
                _json(dict(result or {})),
                _truncate(error),
                int(command_id),
            ),
        ).fetchone()
        _append_event(
            conn,
            EventType.COMMAND_FINISHED,
            {
                "command_id": int(command_id),
                "kind": row["kind"] if row else None,
                "status": status.value,
                "result": dict(result or {}),
                "error": _truncate(error, 300),
            },
            now,
        )


def get_command(command_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _command_view(
            conn.execute(
                f"SELECT {_COMMAND_COLUMNS} FROM commands WHERE id = ?",
                (int(command_id),),
            ).fetchone()
        )


def list_commands(limit: int = 20) -> list[dict[str, Any]]:
    page, _ = _page(limit, 0)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_COMMAND_COLUMNS} FROM commands ORDER BY id DESC LIMIT ?", (page,)
        ).fetchall()
    return [view for row in rows if (view := _command_view(row)) is not None]


# ---------------------------------------------------------------------------
# Scanner heartbeat
# ---------------------------------------------------------------------------
def set_scanner_status(payload: Mapping[str, Any]) -> None:
    now = _utc_now()
    with write() as conn:
        conn.execute(
            "INSERT INTO scanner_status (id, heartbeat_at, payload) VALUES (1, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET heartbeat_at = excluded.heartbeat_at,"
            " payload = excluded.payload",
            (now, _json(dict(payload))),
        )


def get_scanner_status() -> dict[str, Any] | None:
    """``{"heartbeat_at", "age_seconds", **payload}`` or None if never written."""
    with connect() as conn:
        row = conn.execute(
            "SELECT heartbeat_at, payload FROM scanner_status WHERE id = 1"
        ).fetchone()
    if row is None:
        return None
    payload = _loads(row["payload"], {})
    status: dict[str, Any] = payload if isinstance(payload, dict) else {}
    status["heartbeat_at"] = row["heartbeat_at"]
    status["age_seconds"] = max(0.0, time.time() - ts_from_iso(row["heartbeat_at"]))
    return status


# ---------------------------------------------------------------------------
# Users (OAuth e-mails that get a role without an admin group)
# ---------------------------------------------------------------------------
_USER_COLUMNS = "id, username, email, role, created_at, created_by"


def add_user(
    username: str | None = None,
    email: str | None = None,
    role: str = "user",
    *,
    actor: str | None = None,
) -> int:
    """Create a user. ValueError for an invalid role or an already used email
    (compared case-insensitively, surrounding spaces ignored)."""
    role = _validate_role(role)
    email_norm = _normalize_email(email)
    stored_email = email.strip() if isinstance(email, str) and email.strip() else None
    now = _utc_now()
    with write() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO users (username, email, email_norm, role, created_at,"
                " created_by) VALUES (?, ?, ?, ?, ?, ?)",
                (username, stored_email, email_norm, role, now, actor),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"a user with email {email!r} already exists") from exc
        user_id = int(cur.lastrowid or 0)
        _append_event(
            conn,
            EventType.USER_CREATED,
            {"user_id": user_id, "email": stored_email, "role": role, "actor": actor},
            now,
        )
        return user_id


def get_user(user_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _dict(
            conn.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE id = ?", (int(user_id),)
            ).fetchone()
        )


def get_user_by_email(email: str | None) -> dict[str, Any] | None:
    """The user whose email matches case-insensitively, or None."""
    email_norm = _normalize_email(email)
    if email_norm is None:
        return None
    with connect() as conn:
        row = conn.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE email_norm = ?", (email_norm,)
        ).fetchone()
    return _dict(row)


def list_users(limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    page, skip = _page(limit, offset)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {_USER_COLUMNS} FROM users ORDER BY id DESC LIMIT ? OFFSET ?",
            (page, skip),
        ).fetchall()
    return _dicts(rows)


def count_users(*, role: str | None = None) -> int:
    with connect() as conn:
        if role is None:
            row = conn.execute("SELECT COUNT(*) FROM users")
        else:
            row = conn.execute("SELECT COUNT(*) FROM users WHERE role = ?", (role,))
        return int(row.fetchone()[0])


def set_user_role(user_id: int, role: str, *, actor: str | None = None) -> bool:
    """Change a user's role (ValueError if invalid); False if no such user."""
    role = _validate_role(role)
    now = _utc_now()
    with write() as conn:
        cur = conn.execute(
            "UPDATE users SET role = ? WHERE id = ?", (role, int(user_id))
        )
        if not cur.rowcount:
            return False
        _append_event(
            conn,
            EventType.USER_UPDATED,
            {"user_id": int(user_id), "role": role, "actor": actor},
            now,
        )
        return True


def delete_user(user_id: int, *, actor: str | None = None) -> bool:
    now = _utc_now()
    with write() as conn:
        row = conn.execute(
            "DELETE FROM users WHERE id = ? RETURNING email", (int(user_id),)
        ).fetchone()
        if row is None:
            return False
        _append_event(
            conn,
            EventType.USER_DELETED,
            {"user_id": int(user_id), "email": row["email"], "actor": actor},
            now,
        )
        return True


# ---------------------------------------------------------------------------
# Admin GUI sessions
# ---------------------------------------------------------------------------
GUI_SESSION_AUTHS = frozenset({"token", "oauth"})
# last_seen_at is refreshed at most this often (a write per request otherwise).
GUI_SESSION_TOUCH_SECONDS = 60.0
# Revoked/expired sessions are kept this long for the GUI, then pruned.
GUI_SESSION_KEEP_SECONDS = 7 * 86400
_GUI_SESSION_PUBLIC_COLUMNS = (
    "id, auth, subject, issuer, email, email_verified, name, username, groups,"
    " client, user_agent, created_at, expires_at, last_seen_at, revoked_at,"
    " revoked_by"
)


def _gui_session_view(row: sqlite3.Row | None) -> dict[str, Any] | None:
    item = _dict(row)
    if item is None:
        return None
    groups = _loads(item.get("groups"), [])
    item["groups"] = (
        [g for g in groups if isinstance(g, str)] if isinstance(groups, list) else []
    )
    verified = item.get("email_verified")
    item["email_verified"] = None if verified is None else bool(verified)
    return item


def create_gui_session(
    token_hash: str,
    *,
    auth: str,
    expires_at: str,
    subject: str | None = None,
    issuer: str | None = None,
    email: str | None = None,
    email_verified: bool | None = None,
    name: str | None = None,
    username: str | None = None,
    groups: Iterable[str] = (),
    token_fp: str | None = None,
    client: str | None = None,
    user_agent: str | None = None,
) -> int:
    """Store a new admin GUI session (``token_hash`` = SHA-256 of its id)."""
    if auth not in GUI_SESSION_AUTHS:
        raise ValueError(f"invalid session kind {auth!r}")
    now = _utc_now()
    verified = None if email_verified is None else int(bool(email_verified))
    with write() as conn:
        cur = conn.execute(
            """INSERT INTO gui_sessions (token_hash, auth, subject, issuer, email,
                   email_verified, name, username, groups, token_fp, client,
                   user_agent, created_at, expires_at, last_seen_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                token_hash,
                auth,
                subject,
                issuer,
                email,
                verified,
                name,
                username,
                json.dumps(list(groups)),
                token_fp,
                (client or "")[:64] or None,
                (user_agent or "")[:200] or None,
                now,
                canonical_iso(expires_at),
                now,
            ),
        )
        session_id = int(cur.lastrowid or 0)
        _append_event(
            conn,
            EventType.GUI_LOGIN,
            {
                "session_id": session_id,
                "auth": auth,
                "who": email or username or subject,
                "client": client,
            },
            now,
        )
        return session_id


def get_gui_session(
    token_hash: str, *, now_iso: str | None = None
) -> dict[str, Any] | None:
    """The active (not revoked, not expired) session with this hash, or None."""
    now = canonical_iso(now_iso) if now_iso is not None else _utc_now()
    with connect() as conn:
        row = conn.execute(
            f"""SELECT {_GUI_SESSION_PUBLIC_COLUMNS}, token_fp FROM gui_sessions
                WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?""",
            (token_hash, now),
        ).fetchone()
    return _gui_session_view(row)


def touch_gui_session(session_id: int, *, now_iso: str | None = None) -> None:
    """Record activity (at most every ``GUI_SESSION_TOUCH_SECONDS``)."""
    now = canonical_iso(now_iso) if now_iso is not None else _utc_now()
    stale = iso_from_ts(ts_from_iso(now) - GUI_SESSION_TOUCH_SECONDS)
    with write() as conn:
        conn.execute(
            """UPDATE gui_sessions SET last_seen_at = ?
               WHERE id = ? AND revoked_at IS NULL
                 AND (last_seen_at IS NULL OR last_seen_at < ?)""",
            (now, session_id, stale),
        )


def _gui_sessions_where(active_only: bool) -> tuple[str, tuple[Any, ...]]:
    if not active_only:
        return "", ()
    return "WHERE revoked_at IS NULL AND expires_at > ?", (_utc_now(),)


def list_gui_sessions(
    *, active_only: bool = True, limit: int = 100, offset: int = 0
) -> list[dict[str, Any]]:
    """Sessions, newest first (never their token hash)."""
    where, params = _gui_sessions_where(active_only)
    page, skip = _page(limit, offset)
    with connect() as conn:
        rows = conn.execute(
            f"""SELECT {_GUI_SESSION_PUBLIC_COLUMNS} FROM gui_sessions {where}
                ORDER BY id DESC LIMIT ? OFFSET ?""",
            (*params, page, skip),
        ).fetchall()
    return [view for row in rows if (view := _gui_session_view(row)) is not None]


def count_gui_sessions(*, active_only: bool = True) -> int:
    where, params = _gui_sessions_where(active_only)
    with connect() as conn:
        row = conn.execute(f"SELECT COUNT(*) FROM gui_sessions {where}", params)
        return int(row.fetchone()[0])


def revoke_gui_sessions(
    *,
    session_ids: Iterable[int] | None = None,
    token_hash: str | None = None,
    all_except: int | None = None,
    actor: str | None = None,
    reason: str = "revoked",
) -> list[int]:
    """Revoke active sessions: by id, by hash (logout), or all but one.

    Exactly one selector must be given (``all_except=0`` revokes every
    session). Returns the ids revoked; one event per call.
    """
    selectors = [
        session_ids is not None,
        token_hash is not None,
        all_except is not None,
    ]
    if sum(selectors) != 1:
        raise ValueError("give exactly one of session_ids, token_hash, all_except")
    now = _utc_now()
    if session_ids is not None:
        ids = sorted({int(item) for item in session_ids})
        if not ids:
            return []
        condition, params = f"id IN ({_marks(len(ids))})", tuple(ids)
    elif token_hash is not None:
        condition, params = "token_hash = ?", (token_hash,)
    else:
        condition, params = "id != ?", (int(all_except or 0),)
    with write() as conn:
        revoked = [
            int(row[0])
            for row in conn.execute(
                f"""UPDATE gui_sessions SET revoked_at = ?, revoked_by = ?
                    WHERE {condition} AND revoked_at IS NULL AND expires_at > ?
                    RETURNING id""",
                (now, actor, *params, now),
            ).fetchall()
        ]
        if revoked:
            event = (
                EventType.GUI_LOGOUT
                if reason == "logout"
                else EventType.GUI_SESSIONS_REVOKED
            )
            _append_event(
                conn,
                event,
                {"session_ids": sorted(revoked), "actor": actor, "reason": reason},
                now,
            )
    return sorted(revoked)


def prune_gui_sessions(*, keep_seconds: float = GUI_SESSION_KEEP_SECONDS) -> int:
    """Delete sessions that expired or were revoked more than ``keep_seconds`` ago."""
    cutoff = iso_from_ts(time.time() - max(0.0, keep_seconds))
    with write() as conn:
        return conn.execute(
            """DELETE FROM gui_sessions
               WHERE expires_at < ? OR (revoked_at IS NOT NULL AND revoked_at < ?)""",
            (cutoff, cutoff),
        ).rowcount


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------
def _prune_batches(select_sql: str, params: Sequence[Any], table: str) -> int:
    """Delete the rows ``select_sql`` returns, in short transactions."""
    total = 0
    while True:
        with write() as conn:
            ids = [row[0] for row in conn.execute(select_sql, (*params, _DELETE_BATCH))]
            if ids:
                total += conn.execute(
                    f"DELETE FROM {table} WHERE id IN ({_marks(len(ids))})", ids
                ).rowcount
        if len(ids) < _DELETE_BATCH:
            return total


def _cutoff(days: float) -> str:
    return iso_from_ts(time.time() - days * 86400)


def prune(
    *,
    scan_days: float,
    events_days: float,
    gone_offer_days: float,
) -> dict[str, int]:
    """Delete old history (0 days keeps that kind). Never touches what is
    active: queued/running scans, available offers, watches, recipients."""
    counts = {
        "scan_runs": 0,
        "events": 0,
        "notifications": 0,
        "offers": 0,
        "commands": 0,
    }
    if scan_days > 0:
        cutoff = _cutoff(scan_days)
        counts["scan_runs"] = _prune_batches(
            "SELECT id FROM scan_runs WHERE requested_at < ?"
            " AND status NOT IN ('queued', 'running') ORDER BY id LIMIT ?",
            (cutoff,),
            "scan_runs",
        )
        counts["commands"] = _prune_batches(
            "SELECT id FROM commands WHERE created_at < ?"
            " AND status NOT IN ('queued', 'running') ORDER BY id LIMIT ?",
            (cutoff,),
            "commands",
        )
    if events_days > 0:
        cutoff = _cutoff(events_days)
        counts["events"] = _prune_batches(
            "SELECT id FROM events WHERE created_at < ? ORDER BY id LIMIT ?",
            (cutoff,),
            "events",
        )
        counts["notifications"] = _prune_batches(
            "SELECT id FROM notifications WHERE created_at < ? ORDER BY id LIMIT ?",
            (cutoff,),
            "notifications",
        )
    if gone_offer_days > 0:
        cutoff = _cutoff(gone_offer_days)
        # Gone offers, and offers no watched product matches any more that
        # IKEA has not listed since the cutoff either.
        counts["offers"] = _prune_batches(
            "SELECT id FROM offers WHERE (gone_at IS NOT NULL AND gone_at < ?)"
            " OR (gone_at IS NULL AND last_seen_at < ? AND NOT EXISTS ("
            " SELECT 1 FROM watch_matches m WHERE m.offer_id = offers.id"
            " AND m.active = 1)) ORDER BY id LIMIT ?",
            (cutoff, cutoff),
            "offers",
        )
    counts["gui_sessions"] = prune_gui_sessions()
    if any(counts.values()):
        add_event(EventType.HISTORY_PRUNED, **counts)
    return counts


_INFO_TABLES = (
    "stores",
    "watches",
    "offers",
    "offer_prices",
    "watch_matches",
    "recipients",
    "notifications",
    "scan_runs",
    "scan_results",
    "commands",
    "events",
    "users",
    "gui_sessions",
)


def db_info() -> dict[str, Any]:
    """Path, size, schema version, journal mode and row counts."""
    path = db_path()
    size = 0
    if path != MEMORY_PATH:
        for suffix in ("", "-wal", "-journal"):
            try:
                size += os.path.getsize(path + suffix)
            except OSError:
                continue
    with read_snapshot() as conn:
        counts = {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in _INFO_TABLES
        }
        version = _user_version(conn)
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        legacy = _table_exists(conn, "legacy_scans")
    return {
        "path": path,
        "size_bytes": size,
        "schema_version": version,
        "code_schema_version": SCHEMA_VERSION,
        "journal_mode": mode,
        "journal_mode_setting": journal_mode_setting(),
        "legacy_table": legacy,
        "counts": counts,
    }


def ping() -> None:
    """A trivial query (readiness probes)."""
    with connect() as conn:
        conn.execute("SELECT 1").fetchone()
