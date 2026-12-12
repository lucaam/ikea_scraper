"""Import of the old Flask app's data (database table and JSON files)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from src import db, legacy


@pytest.fixture
def old_app(db_path):
    """The data directory of the old app, as it left it."""
    folder = db_path.parent
    folder.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.execute("""CREATE TABLE scans (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT,
        product TEXT, product_id TEXT, status TEXT, notification TEXT, price TEXT,
        description TEXT, product_link TEXT, discount_reason TEXT, store TEXT)""")
    rows = [
        # notified, with the details row written next to it
        (
            "2024-03-01 10:00:00",
            "VIMLE",
            "111",
            "Trovato",
            "Inviata",
            None,
            None,
            None,
            None,
            "IKEA Torino",
        ),
        (
            "2024-03-01 10:00:00",
            "VIMLE",
            "111",
            "Trovato",
            "Inviata",
            "299.0",
            "divano 3 posti",
            "https://www.ikea.com/it/it/circular/second-hand/#/Torino/111",
            "Esposizione",
            "IKEA Torino",
        ),
        (
            "2024-03-02 10:00:00",
            "VIMLE",
            "111",
            "Trovato",
            "Non inviata",
            "299.0",
            None,
            None,
            None,
            "IKEA Torino",
        ),
        # notified for a product nobody watches any more
        (
            "2024-02-01 10:00:00",
            "POÄNG",
            "222",
            "Trovato",
            "Inviata",
            "49",
            None,
            "https://evil.example/x",
            None,
            "IKEA Cagliari",
        ),
        # not found / errors: ignored
        (
            "2024-03-03 10:00:00",
            "VIMLE",
            None,
            "Non trovato",
            "Non inviata",
            None,
            None,
            None,
            None,
            None,
        ),
    ]
    conn.executemany(
        "INSERT INTO scans (date, product, product_id, status, notification, price,"
        " description, product_link, discount_reason, store)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()
    (folder / "products.json").write_text(
        json.dumps(["VIMLE", "vimle", " BILLY ", "x", 3])
    )
    (folder / "config.json").write_text(
        json.dumps(
            {
                "telegram": {"token": "999:legacy-token-value", "chat_id": "-100123"},
                "scan_interval": 30,
                "stores": ["IKEA Torino", "IKEA Cagliari", "IKEA Atlantide"],
            }
        )
    )
    return folder


def test_import_everything_once(old_app):
    counts = legacy.import_legacy()
    assert counts == {
        "watches": 2,
        "stores": 2,
        "recipients": 1,
        "offers": 2,
        "scan_interval": 60,
        "unknown_stores": ["IKEA Atlantide"],
    }
    watches = {w["query"]: w for w in db.list_watches()}
    assert set(watches) == {"VIMLE", "BILLY"}
    assert watches["VIMLE"]["match_mode"] == "exact"
    stores = {s["id"]: s for s in db.list_stores()}
    assert stores["456"]["enabled"] and stores["704"]["enabled"]  # Cagliari fixed
    assert db.enabled_chat_ids() == ["-100123"]
    assert db.get_settings()["scan_interval_seconds"] == 60
    offers = {o["ikea_id"]: o for o in db.list_offers(db.OfferFilters(status="all"))}
    vimle = offers["111"]
    assert vimle["price"] == 299.0 and vimle["reason"] == "Esposizione"
    assert vimle["first_seen_at"].startswith("2024-03-01T10:00:00")
    assert vimle["available"] and vimle["watches"][0]["query"] == "VIMLE"
    assert offers["222"]["gone_at"] and offers["222"]["url"] is None
    # already announced: the first scan must not send it again
    assert db.pending_new_offers() == []
    assert legacy.import_legacy() is None
    assert db.get_meta("legacy_import")["found"] is True
    assert [e["type"] for e in db.list_events()].count("legacy_imported") == 1


def test_nothing_to_import(db_path):
    assert legacy.import_legacy() == {
        "watches": 0,
        "stores": 0,
        "recipients": 0,
        "offers": 0,
        "scan_interval": None,
        "unknown_stores": [],
    }
    assert db.get_meta("legacy_import")["found"] is False
    assert db.list_events() == []


def test_existing_console_data_wins(old_app):
    db.init_db()
    db.update_settings({"scan_interval_seconds": 900}, actor="admin")
    db.create_recipient("-100123", label="Mio", actor="admin")
    counts = legacy.import_legacy()
    assert counts["recipients"] == 0
    assert db.get_settings()["scan_interval_seconds"] == 900
    assert db.list_recipients()[0]["label"] == "Mio"


def test_corrupt_files_are_skipped(db_path, caplog):
    db_path.parent.mkdir(parents=True)
    (db_path.parent / "products.json").write_text("{not json")
    (db_path.parent / "config.json").write_text(json.dumps({"stores": "IKEA Torino"}))
    counts = legacy.import_legacy()
    assert counts["stores"] == 1 and counts["watches"] == 0
    assert "Cannot read the legacy file" in caplog.text


def test_legacy_bot_token(old_app, tmp_path):
    assert legacy.legacy_bot_token() == "999:legacy-token-value"
    (tmp_path / "config.json").write_text(
        json.dumps({"telegram": {"token": "yourtoken"}})
    )
    assert legacy.legacy_bot_token(str(tmp_path)) is None
    assert legacy.legacy_bot_token(str(tmp_path / "missing")) is None
