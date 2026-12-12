"""One-time import of the old Flask app's data.

The old app kept, next to its database ``data/ikea_tracker.db``:

* ``products.json``: the watched product names (matched by exact name);
* ``config.json``: ``telegram.token``, ``telegram.chat_id``, ``scan_interval``
  and ``stores`` (store *names*, mapped to ids by a hard-coded table, which
  had two errors: Cagliari was given Genova's id 232, and "Chieti" is the
  Pescara store 029);
* the table ``scans`` (renamed ``legacy_scans`` by the migration), with one
  row per product, store and scan; rows with ``notification = 'Inviata'``
  are offers already sent to Telegram.

:func:`import_legacy` turns them into watches, enabled stores, a recipient,
the scan interval setting and already-announced offers (so the first scan of
the new scanner does not send them again). It runs once, in one
transaction, and records itself in ``meta`` (key ``legacy_import``). Nothing
is deleted or modified: the files and the table stay as they were.

The Telegram token is never copied into the database: :func:`legacy_bot_token`
lets the scanner fall back to it (with a warning) while
``TELEGRAM_BOT_TOKEN`` is not set.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from typing import Any

from . import config, db

logger = logging.getLogger(__name__)

ACTOR = "legacy-import"
META_KEY = "legacy_import"

# Store names of the old app -> IKEA store ids (corrected).
LEGACY_STORE_IDS: dict[str, str] = {
    "IKEA Ancona": "457",
    "IKEA Bari": "356",
    "IKEA Bologna": "231",
    "IKEA Brescia Roncadelle": "354",
    "IKEA Cagliari": "704",
    "IKEA Catania": "098",
    "IKEA Chieti": "029",
    "IKEA Firenze": "352",
    "IKEA Genova": "232",
    "IKEA Milano Carugate": "233",
    "IKEA Milano Corsico": "455",
    "IKEA Milano San Giuliano": "295",
    "IKEA Napoli": "353",
    "IKEA Padova": "355",
    "IKEA Parma": "303",
    "IKEA Pisa": "314",
    "IKEA Porta di Roma": "427",
    "IKEA Rimini": "111",
    "IKEA Roma Anagnina": "234",
    "IKEA Roma Fiumicino": "682",
    "IKEA Salerno": "458",
    "IKEA Torino": "456",
    "IKEA Villesse": "116",
}


def data_dir() -> str:
    """Where the old app's JSON files are: the database's directory."""
    path = db.db_path()
    if path == db.MEMORY_PATH:
        return os.path.join(os.getcwd(), "data")
    return os.path.dirname(os.path.abspath(path))


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("Cannot read the legacy file %s: %s", path, exc)
        return None


def _store_names(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def _price(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return round(number, 2) if number >= 0 else None


def legacy_bot_token(directory: str | None = None) -> str | None:
    """``telegram.token`` of the old ``config.json``, if any."""
    cfg = _read_json(os.path.join(directory or data_dir(), "config.json"))
    if not isinstance(cfg, dict):
        return None
    telegram = cfg.get("telegram")
    token = telegram.get("token") if isinstance(telegram, dict) else None
    if not isinstance(token, str) or not token.strip() or token == "yourtoken":
        return None
    return token.strip()


def import_legacy(directory: str | None = None) -> dict[str, Any] | None:
    """Import the old app's data once; the counts, or None when already done."""
    if db.get_meta(META_KEY) is not None:
        return None
    folder = directory or data_dir()
    products = _read_json(os.path.join(folder, "products.json"))
    cfg = _read_json(os.path.join(folder, "config.json"))
    counts: dict[str, Any] = {
        "watches": 0,
        "stores": 0,
        "recipients": 0,
        "offers": 0,
        "scan_interval": None,
        "unknown_stores": [],
    }
    now = db.now_iso()
    with db.write() as conn:
        # Re-checked under the write lock: the GUI may start at the same time.
        if conn.execute("SELECT 1 FROM meta WHERE key = ?", (META_KEY,)).fetchone():
            return None
        legacy_table = db._table_exists(conn, "legacy_scans")
        found = bool(products) or isinstance(cfg, dict) or legacy_table
        if found:
            watch_ids = _import_watches(conn, products, now, counts)
            if isinstance(cfg, dict):
                _import_config(conn, cfg, now, counts)
            if legacy_table:
                _import_notified(conn, watch_ids, now, counts)
        db._set_meta(conn, META_KEY, {"found": found, "at": now, **counts})
        if found:
            db._append_event(conn, db.EventType.LEGACY_IMPORTED, counts, now)
    if found:
        logger.info("Imported the data of the old app: %s", counts)
    return counts


def _import_watches(
    conn: sqlite3.Connection, products: Any, now: str, counts: dict[str, Any]
) -> dict[str, int]:
    """products.json -> exact-name watches; ``{casefolded name: watch id}``."""
    watch_ids: dict[str, int] = {}
    names = products if isinstance(products, list) else []
    for raw in names:
        if not isinstance(raw, str):
            continue
        query = " ".join(raw.split())[: db.MAX_QUERY_LENGTH]
        key = query.casefold()
        if len(query) < 2 or key in watch_ids:
            continue
        existing = conn.execute(
            "SELECT id FROM watches WHERE query = ? COLLATE NOCASE AND match_mode = 'exact'",
            (query,),
        ).fetchone()
        if existing is not None:
            watch_ids[key] = int(existing["id"])
            continue
        cur = conn.execute(
            "INSERT INTO watches (query, match_mode, enabled, note, created_at,"
            " created_by, updated_at, updated_by, criteria_changed_at)"
            " VALUES (?, 'exact', 1, ?, ?, ?, ?, ?, ?)",
            (query, "Importato dalla versione precedente", now, ACTOR, now, ACTOR, now),
        )
        watch_ids[key] = int(cur.lastrowid or 0)
        counts["watches"] += 1
    return watch_ids


def _import_config(
    conn: sqlite3.Connection, cfg: dict[str, Any], now: str, counts: dict[str, Any]
) -> None:
    for name in _store_names(cfg.get("stores")):
        store_id = LEGACY_STORE_IDS.get(name)
        if store_id is None:
            counts["unknown_stores"].append(name)
            continue
        db.ensure_store(conn, store_id, name, enabled=True)
        counts["stores"] += 1
    telegram = cfg.get("telegram")
    chat_id = telegram.get("chat_id") if isinstance(telegram, dict) else None
    if chat_id is not None and config.CHAT_ID_RE.match(str(chat_id).strip()):
        cur = conn.execute(
            "INSERT OR IGNORE INTO recipients (chat_id, label, enabled, created_at,"
            " created_by, updated_at) VALUES (?, ?, 1, ?, ?, ?)",
            (str(chat_id).strip(), "Importato", now, ACTOR, now),
        )
        counts["recipients"] += cur.rowcount
    interval = cfg.get("scan_interval")
    if isinstance(interval, int | float) and not isinstance(interval, bool):
        seconds = min(
            max(int(interval), config.MIN_SCAN_INTERVAL_SECONDS),
            config.MAX_SCAN_INTERVAL_SECONDS,
        )
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value, updated_at, updated_by)"
            " VALUES ('scan_interval_seconds', ?, ?, ?)",
            (json.dumps(seconds), now, ACTOR),
        )
        counts["scan_interval"] = seconds


def _import_notified(
    conn: sqlite3.Connection,
    watch_ids: dict[str, int],
    now: str,
    counts: dict[str, Any],
) -> None:
    """Offers the old app had sent: offers matched and announced already."""
    columns = db._table_columns(conn, "legacy_scans")
    needed = {"product", "product_id", "store", "notification", "date"}
    if not needed <= columns:
        return
    rows = conn.execute(
        "SELECT product, product_id, store, MIN(date) AS first_seen,"
        " MAX(date) AS last_seen, MAX(price) AS price, MAX(description) AS description,"
        " MAX(product_link) AS url, MAX(discount_reason) AS reason"
        " FROM legacy_scans WHERE notification = 'Inviata' AND product_id IS NOT NULL"
        " AND product_id != '' AND store IS NOT NULL GROUP BY product_id, store"
    ).fetchall()
    for row in rows:
        store_id = LEGACY_STORE_IDS.get(str(row["store"]))
        if store_id is None:
            continue
        try:
            first_seen = db.canonical_iso(row["first_seen"])
            last_seen = db.canonical_iso(row["last_seen"])
        except (TypeError, ValueError):
            first_seen = last_seen = now
        db.ensure_store(conn, store_id, str(row["store"]), enabled=False)
        url = (
            row["url"]
            if str(row["url"] or "").startswith("https://www.ikea.com/")
            else None
        )
        watch_id = watch_ids.get(str(row["product"] or "").casefold())
        # Without a watch nothing would ever re-check the offer: history only.
        gone_at = None if watch_id is not None else last_seen
        cur = conn.execute(
            "INSERT OR IGNORE INTO offers (ikea_id, store_id, title, description, price,"
            " reason, url, first_seen_at, last_seen_at, gone_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(row["product_id"]),
                store_id,
                str(row["product"] or "?")[:200],
                row["description"],
                _price(row["price"]),
                row["reason"],
                url,
                first_seen,
                last_seen,
                gone_at,
            ),
        )
        if not cur.rowcount:
            continue
        offer_id = int(cur.lastrowid or 0)
        counts["offers"] += 1
        if watch_id is not None:
            conn.execute(
                "INSERT OR IGNORE INTO watch_matches (watch_id, offer_id, active,"
                " first_matched_at, last_matched_at, notified_at, notified_price)"
                " VALUES (?, ?, 1, ?, ?, ?, ?)",
                (
                    watch_id,
                    offer_id,
                    first_seen,
                    last_seen,
                    last_seen,
                    _price(row["price"]),
                ),
            )
