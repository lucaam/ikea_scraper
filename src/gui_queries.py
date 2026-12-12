"""Read models of the admin GUI: aggregates and views built from the database.

Everything here is synchronous and opens its own connections through
:mod:`src.db` (FastAPI runs the handlers that call it in its threadpool).
The functions shape rows for the browser; the business rules (what a match
is, when an offer is gone) stay in :mod:`src.db` and the scanner.
"""

from __future__ import annotations

import bisect
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, db

# The scanner is "online" when its heartbeat is at most this many heartbeat
# intervals old (and at least ONLINE_MIN_SECONDS), "stale" up to
# STALE_SECONDS, "offline" after that.
ONLINE_HEARTBEATS = 3
ONLINE_MIN_SECONDS = 15.0
STALE_SECONDS = 120.0
SERIES_DAYS = 30
RECENT_OFFERS = 8
WATCH_RESULTS = 20
WATCH_OFFERS = 100
MAX_EVENT_TEXT = 2000
_TIME_ZONE_RE = re.compile(r"^[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*$")
IKEA_IMAGE_HOST = "www.ikea.com"

# Keys of the scanner heartbeat payload (see src/scanner.py); the view always
# has all of them, so the browser can rely on their presence.
SCANNER_KEYS: tuple[str, ...] = (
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
)

WARNING_TEXTS: dict[str, str] = {
    "no_stores_enabled": (
        "Nessun negozio abilitato: scegli almeno un negozio nella sezione Negozi."
    ),
    "no_watches": (
        "Nessun prodotto monitorato: aggiungine uno nella sezione Prodotti."
    ),
    "no_recipients": (
        "Nessun destinatario Telegram: le offerte vengono registrate ma non"
        " notificate."
    ),
    "telegram_not_configured": (
        "Il bot Telegram non è configurato (TELEGRAM_BOT_TOKEN): nessuna notifica"
        " viene inviata."
    ),
    "scanner_offline": (
        "Lo scanner non risponde: controlla che il processo sia in esecuzione."
    ),
    "scanner_never": (
        "Lo scanner non si è mai collegato al database: avvialo con lo stesso"
        " DB_PATH della console."
    ),
    "scans_paused": (
        "Le scansioni programmate sono in pausa (le scansioni manuali funzionano)."
    ),
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def iso(value: Any) -> str | None:
    """Canonical UTC ISO 8601 string for a timestamp (ISO or epoch seconds).

    Unparseable strings are returned unchanged; anything else gives None.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        if not math.isfinite(value):
            return None
        try:
            return db.iso_from_ts(float(value))
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return db.canonical_iso(value)
    except (ValueError, OverflowError):
        return value


def _clip(value: Any, limit: int) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[: limit - 1] + "…"
    return value


def time_zone(name: str | None) -> ZoneInfo | None:
    """The IANA zone ``name`` ("Europe/Rome"), or None (unknown or invalid:
    the day buckets stay in UTC)."""
    text = (name or "").strip()
    if not text or len(text) > 64 or not _TIME_ZONE_RE.match(text):
        return None
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _local_midnight(day: date, zone: Any) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=zone)


def day_boundaries(days: int, zone: Any, now: datetime) -> list[datetime]:
    """``days + 1`` local midnights (as UTC instants): the last ``days`` days,
    today included, in ``zone`` (23 or 25 hours on the days the clocks
    change)."""
    today = now.astimezone(zone).date()
    first = today - timedelta(days=days - 1)
    return [
        _local_midnight(first + timedelta(days=offset), zone).astimezone(UTC)
        for offset in range(days + 1)
    ]


def _bucket_counts(stamps: Iterable[str], boundaries: Sequence[datetime]) -> list[int]:
    edges = [edge.timestamp() for edge in boundaries]
    counts = [0] * (len(edges) - 1)
    for stamp in stamps:
        try:
            moment = db.ts_from_iso(stamp)
        except (TypeError, ValueError):
            continue
        index = bisect.bisect_right(edges, moment) - 1
        if 0 <= index < len(counts):
            counts[index] += 1
    return counts


def thumbnail_url(image_url: Any) -> str | None:
    """The small IKEA image (``_s3``) of an offer photo; only for
    ``https://www.ikea.com/`` URLs (the only image host the CSP allows)."""
    if not isinstance(image_url, str) or len(image_url) > 2048:
        return None
    try:
        parts = urlsplit(image_url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname != IKEA_IMAGE_HOST:
        return None
    if parts.username or parts.password or parts.port not in (None, 443):
        return None
    return re.sub(r"_s5\.(jpe?g|png|webp)$", r"_s3.\1", image_url)


def offer_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """An offer (``db.list_offers`` / ``db.get_offer``) for the browser."""
    view = dict(row)
    view["thumbnail_url"] = thumbnail_url(view.get("image_url"))
    return view


def event_view(event: Mapping[str, Any]) -> dict[str, Any]:
    """An event-log item (``db.list_events_after``) for the browser."""
    payload = event.get("payload")
    if isinstance(payload, Mapping):
        payload = {key: _clip(value, MAX_EVENT_TEXT) for key, value in payload.items()}
    return {
        "id": event.get("id"),
        "type": event.get("type"),
        "payload": payload if isinstance(payload, dict) else {},
        "created_at": iso(event.get("created_at")),
    }


def ping() -> None:
    db.ping()


# ---------------------------------------------------------------------------
# Scanner status
# ---------------------------------------------------------------------------
def heartbeat_seconds(status: Mapping[str, Any] | None) -> float:
    value = (status or {}).get("heartbeat_seconds")
    if (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    ):
        return float(value)
    return float(config.SCANNER_HEARTBEAT_SECONDS)


def scanner_state(status: Mapping[str, Any] | None) -> str:
    """``online`` / ``stale`` / ``offline`` from the heartbeat age; ``never``
    without a heartbeat row."""
    if status is None:
        return "never"
    age = status.get("age_seconds")
    if not isinstance(age, int | float) or not math.isfinite(age):
        return "offline"
    if age <= max(ONLINE_MIN_SECONDS, ONLINE_HEARTBEATS * heartbeat_seconds(status)):
        return "online"
    if age <= STALE_SECONDS:
        return "stale"
    return "offline"


def scanner_view(status: Mapping[str, Any] | None) -> dict[str, Any]:
    """The scanner status the API returns (every heartbeat key present)."""
    raw = dict(status or {})
    view: dict[str, Any] = {key: raw.get(key) for key in SCANNER_KEYS}
    for key, value in raw.items():
        view.setdefault(key, value)
    if not isinstance(view.get("env_recipients"), list):
        view["env_recipients"] = []
    if not isinstance(view.get("warnings"), list):
        view["warnings"] = []
    if not isinstance(view.get("config"), dict):
        view["config"] = {}
    view["heartbeat_at"] = iso(raw.get("heartbeat_at"))
    age = raw.get("age_seconds")
    view["age_seconds"] = (
        round(float(age), 1)
        if isinstance(age, int | float) and math.isfinite(age)
        else None
    )
    view["state"] = scanner_state(status)
    return view


def load_scanner() -> dict[str, Any]:
    return scanner_view(db.get_scanner_status())


def env_recipients(scanner: Mapping[str, Any]) -> list[str]:
    """Chat ids the scanner reports from TELEGRAM_CHAT_IDS."""
    items = scanner.get("env_recipients") or []
    return [str(item) for item in items if isinstance(item, str | int)]


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------
def _count(conn: Any, sql: str, params: Sequence[Any] = ()) -> int:
    return int(conn.execute(sql, params).fetchone()[0])


def overview(tz: str | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """Everything the overview page shows, from one snapshot."""
    moment = now or datetime.now(UTC)
    day_ago = db.iso_from_ts(moment.timestamp() - 86400)
    week_ago = db.iso_from_ts(moment.timestamp() - 7 * 86400)
    zone = time_zone(tz) or UTC
    boundaries = day_boundaries(SERIES_DAYS, zone, moment)
    since = db.iso_from_ts(boundaries[0].timestamp())
    with db.read_snapshot() as conn:
        counts = {
            "watches": _count(conn, "SELECT COUNT(*) FROM watches"),
            "watches_enabled": _count(
                conn, "SELECT COUNT(*) FROM watches WHERE enabled = 1"
            ),
            "stores": _count(conn, "SELECT COUNT(*) FROM stores"),
            "stores_enabled": _count(
                conn, "SELECT COUNT(*) FROM stores WHERE enabled = 1"
            ),
            "offers_available": _count(
                conn, "SELECT COUNT(*) FROM offers WHERE gone_at IS NULL"
            ),
            "offers_new_24h": _count(
                conn, "SELECT COUNT(*) FROM offers WHERE first_seen_at >= ?", (day_ago,)
            ),
            "offers_gone_7d": _count(
                conn, "SELECT COUNT(*) FROM offers WHERE gone_at >= ?", (week_ago,)
            ),
            "notifications_sent_24h": _count(
                conn,
                "SELECT COUNT(*) FROM notifications WHERE status = 'sent'"
                " AND created_at >= ?",
                (day_ago,),
            ),
            "notifications_failed_24h": _count(
                conn,
                "SELECT COUNT(*) FROM notifications WHERE status = 'failed'"
                " AND created_at >= ?",
                (day_ago,),
            ),
        }
        db_chats = [
            str(row[0])
            for row in conn.execute("SELECT chat_id FROM recipients WHERE enabled = 1")
        ]
        new_stamps = [
            row[0]
            for row in conn.execute(
                "SELECT first_seen_at FROM offers WHERE first_seen_at >= ?", (since,)
            )
        ]
        gone_stamps = [
            row[0]
            for row in conn.execute(
                "SELECT gone_at FROM offers WHERE gone_at >= ?", (since,)
            )
        ]
        sent_stamps = [
            row[0]
            for row in conn.execute(
                "SELECT created_at FROM notifications WHERE status = 'sent'"
                " AND created_at >= ?",
                (since,),
            )
        ]
    scanner = load_scanner()
    counts["recipients"] = len(set(db_chats) | set(env_recipients(scanner)))
    settings = db.get_settings()
    recent = db.list_offers(
        db.OfferFilters(status=db.OfferStatus.AVAILABLE),
        sort="first_seen",
        order="desc",
        limit=RECENT_OFFERS,
    )
    return {
        "scanner": scanner,
        "counts": counts,
        "last_scan": db.last_finished_scan(),
        "active_scans": db.active_scans(),
        "recent_offers": [offer_view(row) for row in recent],
        "series": {
            "days": [
                edge.astimezone(zone).date().isoformat() for edge in boundaries[:-1]
            ],
            "new_offers": _bucket_counts(new_stamps, boundaries),
            "gone_offers": _bucket_counts(gone_stamps, boundaries),
            "notifications": _bucket_counts(sent_stamps, boundaries),
            "time_zone": getattr(zone, "key", "UTC"),
        },
        "warnings": warnings(counts, scanner, scans_paused=settings["scans_paused"]),
    }


def warnings(
    counts: Mapping[str, int], scanner: Mapping[str, Any], *, scans_paused: bool
) -> list[dict[str, str]]:
    """What stops the tracker from doing its job, most important first."""
    codes: list[str] = []
    state = scanner.get("state")
    if state == "never":
        codes.append("scanner_never")
    elif state == "offline":
        codes.append("scanner_offline")
    if not counts.get("stores_enabled"):
        codes.append("no_stores_enabled")
    if not counts.get("watches_enabled"):
        codes.append("no_watches")
    if state != "never" and scanner.get("telegram_configured") is False:
        codes.append("telegram_not_configured")
    if not counts.get("recipients"):
        codes.append("no_recipients")
    if scans_paused:
        codes.append("scans_paused")
    return [{"code": code, "text": WARNING_TEXTS[code]} for code in codes]


# ---------------------------------------------------------------------------
# Watches
# ---------------------------------------------------------------------------
_RESULT_COLUMNS = (
    "id, run_id, watch_id, query, match_mode, store_ids, status, http_status,"
    " pages, requests, items, total, matches, new_matches, duration_ms, error,"
    " created_at"
)


def _result_view(row: Mapping[str, Any]) -> dict[str, Any]:
    item = dict(row)
    stores = db._loads(item.get("store_ids"), [])
    item["store_ids"] = [str(s) for s in stores] if isinstance(stores, list) else []
    return item


def _watch_stats(conn: Any, watch_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT"
        " (SELECT COUNT(*) FROM watch_matches m WHERE m.watch_id = ? AND m.active = 1),"
        " (SELECT COUNT(*) FROM watch_matches m JOIN offers o ON o.id = m.offer_id"
        "  WHERE m.watch_id = ? AND o.gone_at IS NULL),"
        " (SELECT COUNT(*) FROM watch_matches m WHERE m.watch_id = ?)",
        (watch_id, watch_id, watch_id),
    ).fetchone()
    last = conn.execute(
        f"SELECT {_RESULT_COLUMNS} FROM scan_results WHERE watch_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (watch_id,),
    ).fetchone()
    return {
        "matches_active": int(row[0]),
        "offers_available": int(row[1]),
        "matches_total": int(row[2]),
        "last_result": None if last is None else _result_view(dict(last)),
    }


def watch_with_stats(watch: Mapping[str, Any]) -> dict[str, Any]:
    with db.read_snapshot() as conn:
        stats = _watch_stats(conn, int(watch["id"]))
    return {**watch, "stats": stats}


def watches_with_stats() -> list[dict[str, Any]]:
    watches = db.list_watches()
    with db.read_snapshot() as conn:
        return [
            {**watch, "stats": _watch_stats(conn, int(watch["id"]))}
            for watch in watches
        ]


def watch_detail(watch_id: int) -> dict[str, Any] | None:
    """A watch with its offers (available first, at most WATCH_OFFERS) and
    its latest results."""
    watch = db.get_watch(watch_id)
    if watch is None:
        return None
    available = db.list_offers(
        db.OfferFilters(status=db.OfferStatus.AVAILABLE, watch_id=watch_id),
        limit=WATCH_OFFERS,
    )
    gone: list[dict[str, Any]] = []
    if len(available) < WATCH_OFFERS:
        gone = db.list_offers(
            db.OfferFilters(status=db.OfferStatus.GONE, watch_id=watch_id),
            sort="last_seen",
            limit=WATCH_OFFERS - len(available),
        )
    with db.read_snapshot() as conn:
        results = [
            _result_view(dict(row))
            for row in conn.execute(
                f"SELECT {_RESULT_COLUMNS} FROM scan_results WHERE watch_id = ?"
                " ORDER BY id DESC LIMIT ?",
                (watch_id, WATCH_RESULTS),
            )
        ]
        stats = _watch_stats(conn, watch_id)
    return {
        "watch": {**watch, "stats": stats},
        "offers": [offer_view(row) for row in [*available, *gone]],
        "results": results,
    }


def existing_watch_ids(ids: Iterable[int]) -> set[int]:
    wanted = sorted({int(i) for i in ids})
    if not wanted:
        return set()
    found: set[int] = set()
    with db.connect() as conn:
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            found.update(
                int(row[0])
                for row in conn.execute(
                    f"SELECT id FROM watches WHERE id IN ({_marks(len(chunk))})", chunk
                )
            )
    return found


def _marks(count: int) -> str:
    return ", ".join("?" * count)


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------
_STORE_STATS_SQL = (
    "SELECT s.id,"
    " (SELECT COUNT(*) FROM offers o WHERE o.store_id = s.id AND o.gone_at IS NULL)"
    " AS offers_available,"
    " CASE WHEN s.enabled = 1 THEN"
    "  (SELECT COUNT(*) FROM watches w WHERE w.enabled = 1 AND (w.store_ids IS NULL"
    "   OR EXISTS (SELECT 1 FROM json_each(w.store_ids) j WHERE j.value = s.id)))"
    " ELSE 0 END AS watches"
    " FROM stores s"
)


def _store_stats(conn: Any, store_id: str | None = None) -> dict[str, dict[str, int]]:
    sql = _STORE_STATS_SQL + (" WHERE s.id = ?" if store_id is not None else "")
    params = (store_id,) if store_id is not None else ()
    return {
        str(row["id"]): {
            "offers_available": int(row["offers_available"]),
            "watches": int(row["watches"]),
        }
        for row in conn.execute(sql, params)
    }


def stores_with_stats() -> dict[str, Any]:
    stores = db.list_stores()
    with db.read_snapshot() as conn:
        stats = _store_stats(conn)
    empty = {"offers_available": 0, "watches": 0}
    return {
        "items": [{**store, **stats.get(store["id"], empty)} for store in stores],
        "refreshed_at": iso(db.get_meta("stores_refreshed_at")),
    }


def store_with_stats(store_id: str) -> dict[str, Any] | None:
    store = db.get_store(store_id)
    if store is None:
        return None
    with db.read_snapshot() as conn:
        stats = _store_stats(conn, store_id)
    return {**store, **stats.get(store_id, {"offers_available": 0, "watches": 0})}


# ---------------------------------------------------------------------------
# Offers export
# ---------------------------------------------------------------------------
EXPORT_COLUMNS: tuple[str, ...] = (
    "id",
    "ikea_id",
    "store_id",
    "store_name",
    "title",
    "description",
    "price",
    "original_price",
    "discount_percent",
    "currency",
    "condition",
    "reason",
    "additional_info",
    "in_box",
    "available",
    "url",
    "first_seen_at",
    "last_seen_at",
    "gone_at",
    "watches",
)


def export_row(row: Mapping[str, Any]) -> dict[str, Any]:
    item = {column: row.get(column) for column in EXPORT_COLUMNS}
    item["watches"] = ", ".join(
        str(watch.get("query")) for watch in row.get("watches") or ()
    )
    return item


def export_rows(
    filters: db.OfferFilters, *, sort: str, order: str, limit: int
) -> list[dict[str, Any]]:
    """Up to ``limit`` offers for an export, in pages of db.MAX_PAGE_SIZE."""
    rows: list[dict[str, Any]] = []
    while len(rows) < limit:
        page = db.list_offers(
            filters,
            sort=sort,
            order=order,
            limit=min(db.MAX_PAGE_SIZE, limit - len(rows)),
            offset=len(rows),
        )
        rows.extend(export_row(row) for row in page)
        if len(page) < db.MAX_PAGE_SIZE:
            break
    return rows


# ---------------------------------------------------------------------------
# Access: users and sessions
# ---------------------------------------------------------------------------
def user_view(
    row: Mapping[str, Any], *, self_email: str | None = None
) -> dict[str, Any]:
    """A ``users`` row; ``self_email`` (the caller's trusted e-mail) sets
    ``is_self``."""
    email = row.get("email")
    return {
        "id": row.get("id"),
        "username": row.get("username"),
        "email": email,
        "role": row.get("role"),
        "created_at": iso(row.get("created_at")),
        "created_by": row.get("created_by"),
        "is_self": bool(
            self_email
            and isinstance(email, str)
            and email.casefold() == self_email.casefold()
        ),
    }


def session_view(
    row: Mapping[str, Any],
    *,
    current_id: int | None = None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """An admin GUI session (``db.list_gui_sessions`` row) for the browser."""
    who = row.get("email") or row.get("username") or row.get("subject")
    if row.get("auth") == "token":
        who = "Token amministratore"
    return {
        "id": row.get("id"),
        "auth": row.get("auth"),
        "who": who,
        "name": row.get("name"),
        "groups": list(row.get("groups") or ()),
        "client": row.get("client"),
        "user_agent": row.get("user_agent"),
        "created_at": iso(row.get("created_at")),
        "last_seen_at": iso(row.get("last_seen_at")),
        "expires_at": iso(row.get("expires_at")),
        "current": current_id is not None and row.get("id") == current_id,
        "revoked_at": iso(row.get("revoked_at")),
        "revoked_by": row.get("revoked_by"),
        "ended": _session_ended(row, now_iso or db.now_iso()),
    }


def _session_ended(row: Mapping[str, Any], now_iso: str) -> bool:
    if row.get("revoked_at"):
        return True
    expires = iso(row.get("expires_at"))
    return bool(expires) and expires <= now_iso


def _users_where(q: str | None) -> tuple[str, list[Any]]:
    if not q:
        return "", []
    pattern = "%" + db._escape_like(q.casefold()) + "%"
    return (
        " WHERE (email_norm LIKE ? ESCAPE '\\' OR LOWER(username) LIKE ? ESCAPE '\\')",
        [pattern, pattern],
    )


def count_users(q: str | None = None) -> int:
    where, params = _users_where(q)
    with db.connect() as conn:
        return _count(conn, f"SELECT COUNT(*) FROM users{where}", params)


def list_users(
    *, q: str | None = None, limit: int = 100, offset: int = 0
) -> list[dict[str, Any]]:
    """``users`` rows (newest first, as ``db.list_users``), optionally
    searched by e-mail or username (case-insensitive substring)."""
    if not q:
        return db.list_users(limit=limit, offset=offset)
    where, params = _users_where(q)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, username, email, role, created_at, created_by FROM users"
            f"{where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [dict(row) for row in rows]


def count_admins() -> int:
    with db.connect() as conn:
        return _count(conn, "SELECT COUNT(*) FROM users WHERE role = 'admin'")


def get_user(user_id: int) -> dict[str, Any] | None:
    row = db.get_user(user_id)
    return None if row is None else user_view(row)


def session_identity(session_id: int | None) -> tuple[str | None, bool | None]:
    """``(email, email_verified)`` stored with an admin GUI session."""
    if session_id is None:
        return None, None
    with db.connect() as conn:
        row = conn.execute(
            "SELECT email, email_verified FROM gui_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
    if row is None:
        return None, None
    verified = row["email_verified"]
    return row["email"], None if verified is None else bool(verified)


class LastAdminError(Exception):
    """The change would leave no DB user with role admin."""


def write_user_keeping_an_admin(
    user_id: int, role: str | None, *, actor: str | None
) -> bool:
    """Set the user's ``role`` (None = delete), never removing the last admin.

    False when there is no such user; :class:`LastAdminError` when the user
    is the only admin. The check and the change run in one ``BEGIN
    IMMEDIATE`` transaction, so two concurrent demotions cannot both pass the
    check (``db.set_user_role`` / ``db.delete_user`` have no guarded form).
    """
    with db.write() as conn:
        row = conn.execute(
            "SELECT role, email FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return False
        if row["role"] == "admin" and role != "admin":
            others = _count(
                conn,
                "SELECT COUNT(*) FROM users WHERE role = 'admin' AND id <> ?",
                (user_id,),
            )
            if not others:
                raise LastAdminError
        if role is None:
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            db._append_event(
                conn,
                db.EventType.USER_DELETED,
                {"user_id": user_id, "email": row["email"], "actor": actor},
            )
        else:
            conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
            db._append_event(
                conn,
                db.EventType.USER_UPDATED,
                {"user_id": user_id, "role": role, "actor": actor},
            )
    return True
