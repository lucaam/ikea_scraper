"""Runtime configuration read from environment variables.

Every setting is parsed exactly once, at import time, with *tolerant* parsing:
an invalid value never crashes the process (e.g. Helm rendering an integer as
``6e+02``); it falls back to the default and the problem is recorded in
:data:`CONFIG_WARNINGS`, which the entrypoints log at startup.

Only deployment settings live here (where to reach IKEA and Telegram, the
database, timeouts, retention). What an administrator changes at runtime
(watched products, stores, recipients, scan interval) lives in the database
and is edited in the admin GUI; :data:`SCAN_INTERVAL_SECONDS` is only the
default of the console setting.

The admin GUI's own settings (``SECRET_KEY``, ``ADMIN_TOKEN``, ``SESSION_*``,
``OAUTH_*``, ``GUI_TRUSTED_ORIGINS``) are parsed by
:meth:`src.gui_auth.AuthSettings.from_env`.

This module has no side effects (it does not create directories or touch the
filesystem). Tests can override any setting with ``monkeypatch.setattr``.
"""

from __future__ import annotations

import logging
import math
import os
import re
from urllib.parse import urlsplit, urlunsplit

from . import __version__

logger = logging.getLogger(__name__)

# Problems found while parsing the environment. Logged by the entrypoints.
CONFIG_WARNINGS: list[str] = []

_TRUE = {"1", "true", "yes", "on", "y", "t"}
_FALSE = {"0", "false", "no", "off", "n", "f", ""}


def _raw(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return None
    return value.strip()


def env_str(name: str, default: str | None = None) -> str | None:
    """Return the stripped value of ``name``; empty strings become ``default``."""
    value = _raw(name)
    if value is None or value == "":
        return default
    return value


def env_bool(name: str, default: bool) -> bool:
    value = _raw(name)
    if value is None or value == "":
        return default
    low = value.lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    CONFIG_WARNINGS.append(f"{name}={value!r} is not a boolean; using {default}")
    return default


def env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Parse an integer, accepting float notation such as ``6e+02``."""
    value = _raw(name)
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except ValueError:
        try:
            as_float = float(value)
        except ValueError:
            CONFIG_WARNINGS.append(f"{name}={value!r} is not a number; using {default}")
            return default
        if not math.isfinite(as_float):
            CONFIG_WARNINGS.append(f"{name}={value!r} is not finite; using {default}")
            return default
        parsed = int(as_float)
    if minimum is not None and parsed < minimum:
        CONFIG_WARNINGS.append(f"{name}={parsed} is below {minimum}; using {minimum}")
        parsed = minimum
    if maximum is not None and parsed > maximum:
        CONFIG_WARNINGS.append(f"{name}={parsed} is above {maximum}; using {maximum}")
        parsed = maximum
    return parsed


def env_float(
    name: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    value = _raw(name)
    if value is None or value == "":
        return default
    try:
        parsed = float(value)
    except ValueError:
        CONFIG_WARNINGS.append(f"{name}={value!r} is not a number; using {default}")
        return default
    if not math.isfinite(parsed):
        CONFIG_WARNINGS.append(f"{name}={value!r} is not finite; using {default}")
        return default
    if minimum is not None and parsed < minimum:
        CONFIG_WARNINGS.append(f"{name}={parsed} is below {minimum}; using {minimum}")
        parsed = minimum
    if maximum is not None and parsed > maximum:
        CONFIG_WARNINGS.append(f"{name}={parsed} is above {maximum}; using {maximum}")
        parsed = maximum
    return parsed


def env_list(name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Comma-separated list; blanks are dropped, order and case preserved."""
    value = _raw(name)
    if value is None or value == "":
        return default
    return tuple(part.strip() for part in value.split(",") if part.strip())


def env_choice(name: str, default: str, choices: tuple[str, ...]) -> str:
    """A lower-cased value that must be one of ``choices``."""
    value = (env_str(name, default) or default).lower()
    if value not in choices:
        CONFIG_WARNINGS.append(
            f"{name}={value!r} is not one of {', '.join(choices)}; using {default!r}"
        )
        return default
    return value


_LOCALE_PART_RE = re.compile(r"^[a-z]{2}$")


def _locale_part(name: str, default: str) -> str:
    value = (env_str(name, default) or default).lower()
    if not _LOCALE_PART_RE.match(value):
        CONFIG_WARNINGS.append(
            f"{name}={value!r} is not a two-letter code; using {default!r}"
        )
        return default
    return value


# A Telegram chat: a numeric id (negative for groups and channels) or the
# @username of a public channel.
CHAT_ID_RE = re.compile(r"^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,31})$")


def _chat_ids(name: str) -> tuple[str, ...]:
    ids: list[str] = []
    for item in env_list(name):
        if CHAT_ID_RE.match(item):
            if item not in ids:
                ids.append(item)
        else:
            CONFIG_WARNINGS.append(
                f"{name} entry {item!r} is not a chat id or @channel; ignoring it"
            )
    return tuple(ids)


# ---------------------------------------------------------------------------
# IKEA
# ---------------------------------------------------------------------------
# Country and language of the IKEA site (the second-hand "Circular" offers
# and the store list are per country): ``it``/``it`` is ikea.com/it/it.
IKEA_COUNTRY: str = _locale_part("IKEA_COUNTRY", "it")
IKEA_LANGUAGE: str = _locale_part("IKEA_LANGUAGE", "it")
# Endpoints (overridable for tests or if IKEA moves them). ``{country}`` and
# ``{language}`` are replaced.
IKEA_OFFERS_URL: str = (
    env_str("IKEA_OFFERS_URL")
    or "https://web-api.ikea.com/circular/circular-asis/offers/public/{country}/{language}"
)
IKEA_STORES_URL: str = (
    env_str("IKEA_STORES_URL")
    or "https://www.ikea.com/{country}/{language}/meta-data/informera/stores-suggested-detailed.json"
)
IKEA_USER_AGENT: str = env_str("IKEA_USER_AGENT") or (
    f"Mozilla/5.0 (compatible; ikea-scraper/{__version__};"
    " +https://github.com/lucaam/ikea_scraper)"
)
IKEA_TIMEOUT_SECONDS: float = env_float(
    "IKEA_TIMEOUT_SECONDS", 20.0, minimum=1.0, maximum=300.0
)
# Retries of a request that failed with a network error, HTTP 429 or 5xx
# (exponential backoff, honouring Retry-After).
IKEA_MAX_RETRIES: int = env_int("IKEA_MAX_RETRIES", 3, minimum=0, maximum=10)
# Pause between two requests to IKEA (be gentle: the API is public).
IKEA_REQUEST_DELAY_SECONDS: float = env_float(
    "IKEA_REQUEST_DELAY_SECONDS", 1.0, minimum=0.0, maximum=60.0
)
# Results per page (the API refuses more than 64) and pages per search: a
# search with more results is "truncated" (offers beyond the last page are
# not seen, and nothing is marked as gone).
IKEA_PAGE_SIZE: int = env_int("IKEA_PAGE_SIZE", 64, minimum=1, maximum=64)
IKEA_MAX_PAGES: int = env_int("IKEA_MAX_PAGES", 10, minimum=1, maximum=100)
# Optional HTTP(S) proxy for the requests to IKEA (e.g. http://proxy:3128).
IKEA_PROXY: str | None = env_str("IKEA_PROXY")


def redact_url(url: str) -> str:
    """``url`` without its password (``http://user:***@host:3128``)."""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    netloc = parts.netloc.replace(f":{parts.password}@", ":***@", 1)
    return urlunsplit(parts._replace(netloc=netloc))


def proxy_password() -> str | None:
    """The password of IKEA_PROXY (to redact it from logs)."""
    return urlsplit(IKEA_PROXY).password if IKEA_PROXY else None


if IKEA_PROXY and urlsplit(IKEA_PROXY).scheme.lower() not in ("http", "https"):
    CONFIG_WARNINGS.append(
        f"IKEA_PROXY={redact_url(IKEA_PROXY)!r} is not an http(s):// URL;"
        " ignoring it (requests to IKEA go direct)"
    )
    IKEA_PROXY = None


def offers_url() -> str:
    return IKEA_OFFERS_URL.format(country=IKEA_COUNTRY, language=IKEA_LANGUAGE)


def stores_url() -> str:
    return IKEA_STORES_URL.format(country=IKEA_COUNTRY, language=IKEA_LANGUAGE)


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------
MIN_SCAN_INTERVAL_SECONDS = 60
MAX_SCAN_INTERVAL_SECONDS = 86400
# Default of the "scan interval" console setting (an administrator can
# change it in the GUI; this value applies while the setting is unset).
SCAN_INTERVAL_SECONDS: int = env_int(
    "SCAN_INTERVAL_SECONDS",
    600,
    minimum=MIN_SCAN_INTERVAL_SECONDS,
    maximum=MAX_SCAN_INTERVAL_SECONDS,
)
# Run a scan as soon as the scanner starts (otherwise after one interval).
SCAN_ON_START: bool = env_bool("SCAN_ON_START", True)
# How often the scanner looks for work queued from the GUI (scan now, test
# message, store list refresh).
SCANNER_POLL_SECONDS: float = env_float(
    "SCANNER_POLL_SECONDS", 2.0, minimum=0.2, maximum=60.0
)
# How often the scanner publishes its heartbeat for the GUI and /health.
SCANNER_HEARTBEAT_SECONDS: float = env_float(
    "SCANNER_HEARTBEAT_SECONDS", 5.0, minimum=1.0, maximum=60.0
)
# Refresh the IKEA store list this often (0 = only when asked from the GUI;
# it is always downloaded once when the database has no store).
STORES_REFRESH_HOURS: float = env_float(
    "STORES_REFRESH_HOURS", 24.0, minimum=0.0, maximum=24.0 * 30
)
# Seconds a scan in progress may take to stop on SIGTERM before it is cut.
SCANNER_SHUTDOWN_TIMEOUT_SECONDS: int = env_int(
    "SCANNER_SHUTDOWN_TIMEOUT_SECONDS", 20, minimum=0, maximum=600
)

# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------
# Token of the bot that sends the notifications (from @BotFather). Without it
# the scanner still scans and records offers, but sends nothing.
TELEGRAM_BOT_TOKEN: str | None = env_str("TELEGRAM_BOT_TOKEN")
# Recipients managed by the deployment (read-only in the GUI), in addition to
# the ones an administrator adds in the console.
TELEGRAM_CHAT_IDS: tuple[str, ...] = _chat_ids("TELEGRAM_CHAT_IDS")
TELEGRAM_API_BASE: str = (
    env_str("TELEGRAM_API_BASE", "https://api.telegram.org") or ""
).rstrip("/")
TELEGRAM_TIMEOUT_SECONDS: float = env_float(
    "TELEGRAM_TIMEOUT_SECONDS", 20.0, minimum=1.0, maximum=300.0
)
TELEGRAM_MAX_RETRIES: int = env_int("TELEGRAM_MAX_RETRIES", 3, minimum=0, maximum=10)

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
# The SQLite file shared by the scanner and the GUI (read again by
# src.db on every connection, so tests may change the environment). The
# default is the file of the old Flask app: it is migrated in place.
DEFAULT_DB_PATH = os.path.join("data", "ikea_tracker.db")
DB_PATH: str = env_str("DB_PATH", DEFAULT_DB_PATH) or DEFAULT_DB_PATH
# Journal mode: "wal" (default) needs a local filesystem; "delete" or
# "truncate" (rollback journal, synchronous=FULL) for a database on NFS/SMB.
SQLITE_JOURNAL_MODES: tuple[str, ...] = ("wal", "delete", "truncate")
SQLITE_JOURNAL_MODE: str = env_choice(
    "SQLITE_JOURNAL_MODE", "wal", SQLITE_JOURNAL_MODES
)

# ---------------------------------------------------------------------------
# Retention (the scanner prunes once an hour; 0 keeps everything)
# ---------------------------------------------------------------------------
# Scan runs and their per-product results.
SCAN_RETENTION_DAYS: int = env_int("SCAN_RETENTION_DAYS", 30, minimum=0)
# Activity log (events) and the notification log.
EVENTS_RETENTION_DAYS: int = env_int("EVENTS_RETENTION_DAYS", 90, minimum=0)
# Offers that are no longer available, with their price history.
GONE_OFFERS_RETENTION_DAYS: int = env_int("GONE_OFFERS_RETENTION_DAYS", 365, minimum=0)

# ---------------------------------------------------------------------------
# Logging / health / HTTP
# ---------------------------------------------------------------------------
LOG_LEVEL: str = (env_str("LOG_LEVEL", "INFO") or "INFO").upper()
if LOG_LEVEL not in logging.getLevelNamesMapping():
    CONFIG_WARNINGS.append(
        f"LOG_LEVEL={LOG_LEVEL!r} is not a log level "
        "(DEBUG, INFO, WARNING, ERROR, CRITICAL); using INFO"
    )
    LOG_LEVEL = "INFO"
# Expose diagnostic details on /health (keep false in production).
HEALTH_DEBUG: bool = env_bool("HEALTH_DEBUG", False)
# Address and port of the scanner's /health and /metrics.
HOST: str = env_str("HOST", "0.0.0.0") or "0.0.0.0"
PORT: int = env_int("PORT", 8080, minimum=1, maximum=65535)

# ---------------------------------------------------------------------------
# Admin GUI
# ---------------------------------------------------------------------------
# How often the GUI reads new events from the database for the live view.
GUI_DB_POLL_SECONDS: float = env_float(
    "GUI_DB_POLL_SECONDS", 1.0, minimum=0.2, maximum=60.0
)


def validate() -> list[str]:
    """Human-readable problems with the effective configuration."""
    problems = list(CONFIG_WARNINGS)
    if not TELEGRAM_BOT_TOKEN:
        problems.append(
            "TELEGRAM_BOT_TOKEN is not set: offers are recorded but no notification"
            " is sent"
        )
    return problems


def summary() -> dict:
    """Non-secret settings, for startup logs, the heartbeat and the GUI."""
    return {
        "ikea_country": IKEA_COUNTRY,
        "ikea_language": IKEA_LANGUAGE,
        "ikea_timeout_seconds": IKEA_TIMEOUT_SECONDS,
        "ikea_max_retries": IKEA_MAX_RETRIES,
        "ikea_request_delay_seconds": IKEA_REQUEST_DELAY_SECONDS,
        "ikea_page_size": IKEA_PAGE_SIZE,
        "ikea_max_pages": IKEA_MAX_PAGES,
        "ikea_proxy_configured": bool(IKEA_PROXY),
        "scan_interval_default_seconds": SCAN_INTERVAL_SECONDS,
        "scan_on_start": SCAN_ON_START,
        "stores_refresh_hours": STORES_REFRESH_HOURS,
        "telegram_configured": bool(TELEGRAM_BOT_TOKEN),
        "telegram_env_recipients": len(TELEGRAM_CHAT_IDS),
        "local_bot_api": TELEGRAM_API_BASE != "https://api.telegram.org",
        "sqlite_journal_mode": SQLITE_JOURNAL_MODE,
        "scan_retention_days": SCAN_RETENTION_DAYS,
        "events_retention_days": EVENTS_RETENTION_DAYS,
        "gone_offers_retention_days": GONE_OFFERS_RETENTION_DAYS,
    }
