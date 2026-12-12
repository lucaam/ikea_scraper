from __future__ import annotations

import sqlite3
import threading

import pytest

from src import config, db


def item(ikea_id, store="456", title="BILLY", price=10.0, **extra):
    return {
        "ikea_id": str(ikea_id),
        "store_id": store,
        "title": title,
        "price": price,
        **extra,
    }


@pytest.fixture
def store():
    db.refresh_store_catalogue(
        [{"id": "456", "name": "IKEA Torino"}, {"id": "233", "name": "IKEA Carugate"}]
    )
    db.set_store_enabled("456", True, actor="t")


# -- schema -----------------------------------------------------------------
def test_fresh_database_gets_the_current_schema(db_path):
    db.init_db()
    info = db.db_info()
    assert info["schema_version"] == db.SCHEMA_VERSION
    assert info["journal_mode"] == "wal"
    assert info["path"] == str(db_path)
    assert not info["legacy_table"]


def test_the_old_apps_table_is_kept_as_legacy_scans(db_path):
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE scans (id INTEGER PRIMARY KEY, date TEXT, product TEXT,"
        " product_id TEXT, status TEXT, notification TEXT, store TEXT)"
    )
    conn.execute(
        "INSERT INTO scans (date, product, status, notification)"
        " VALUES ('2024-01-01 10:00:00', 'VIMLE', 'Trovato', 'Inviata')"
    )
    conn.commit()
    conn.close()
    db.init_db()
    assert db.db_info()["legacy_table"]
    with db.connect() as c:
        assert c.execute("SELECT product FROM legacy_scans").fetchone()[0] == "VIMLE"


def test_newer_schema_is_tolerated(db_path, caplog):
    db.init_db()
    with db.connect() as conn:
        conn.execute("PRAGMA user_version = 99")
    db.init_db()
    assert "newer than this code" in caplog.text


def test_rollback_journal_for_network_filesystems(monkeypatch):
    db.init_db()  # created in WAL
    monkeypatch.setattr(config, "SQLITE_JOURNAL_MODE", "delete")
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL


def test_concurrent_first_connections_migrate_once(db_path):
    errors = []

    def worker():
        try:
            db.init_db()
            db.add_event("x")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert db.count_events(types=["x"]) == 8


def test_timestamps():
    assert db.canonical_iso("2024-01-01 10:00:00") == "2024-01-01T10:00:00.000000+00:00"
    assert (
        db.canonical_iso("2024-01-01T10:00:00Z") == "2024-01-01T10:00:00.000000+00:00"
    )
    assert db.ts_from_iso(db.iso_from_ts(1700000000.5)) == 1700000000.5
    assert len(db.now_iso()) == len("2024-01-01T10:00:00.000000+00:00")


# -- settings ---------------------------------------------------------------
def test_settings_defaults_overrides_and_reset(monkeypatch):
    monkeypatch.setattr(config, "SCAN_INTERVAL_SECONDS", 900)
    assert db.get_settings()["scan_interval_seconds"] == 900
    changed = db.update_settings(
        {"scan_interval_seconds": 300, "send_photos": False}, actor="admin"
    )
    assert changed == {"scan_interval_seconds": 300, "send_photos": False}
    detail = db.get_settings_detail()
    assert detail["scan_interval_seconds"]["source"] == "console"
    assert detail["scan_interval_seconds"]["default"] == 900
    assert detail["scan_interval_seconds"]["updated_by"] == "admin"
    assert db.update_settings({"scan_interval_seconds": 300}, actor="admin") == {}
    assert db.update_settings({"scan_interval_seconds": None}, actor="admin") == {
        "scan_interval_seconds": 900
    }
    assert db.get_settings_detail()["scan_interval_seconds"]["source"] == "default"


@pytest.mark.parametrize(
    "values",
    [
        {"scan_interval_seconds": 10},
        {"scan_interval_seconds": 10**9},
        {"scan_interval_seconds": "600"},
        {"scan_interval_seconds": 60.5},
        {"scans_paused": "yes"},
        {"unknown": 1},
    ],
)
def test_invalid_settings_store_nothing(values):
    with pytest.raises(ValueError):
        db.update_settings({"send_photos": False, **values}, actor="a")
    assert db.get_settings()["send_photos"] is True


# -- stores -----------------------------------------------------------------
def test_store_catalogue_merge_keeps_missing_stores_and_flags():
    db.refresh_store_catalogue(
        [{"id": "456", "name": "IKEA Torino"}, {"id": "233", "name": "IKEA Carugate"}]
    )
    db.set_store_enabled("233", True, actor="a")
    result = db.refresh_store_catalogue(
        [
            {
                "id": "456",
                "name": "IKEA Torino - Collegno",
                "city": "Collegno",
                "kind": "STORE",
            }
        ]
    )
    assert result == {"added": 0, "updated": 1, "missing": 1, "total": 1}
    stores = {s["id"]: s for s in db.list_stores()}
    assert stores["456"]["name"] == "IKEA Torino - Collegno"
    assert stores["233"]["enabled"] and not stores["233"]["in_catalogue"]
    assert db.refresh_store_catalogue([])["total"] == 0  # an outage changes nothing
    assert db.get_meta("stores_refreshed_at")


def test_enable_store():
    db.refresh_store_catalogue([{"id": "456", "name": "IKEA Torino"}])
    assert db.set_store_enabled("456", True, actor="a")
    assert db.set_store_enabled("456", True, actor="a")  # no-op, still found
    assert not db.set_store_enabled("999", True, actor="a")
    assert db.enabled_store_ids() == ["456"]
    assert [e["type"] for e in db.list_events()].count("store_updated") == 1


# -- watches ----------------------------------------------------------------
def test_watch_crud_and_validation(store):
    watch_id = db.create_watch(
        "  Divano   letto ",
        match_mode="words",
        max_price=199.999,
        store_ids=["456"],
        note="  per lo studio ",
        actor="a",
    )
    watch = db.get_watch(watch_id)
    assert watch["query"] == "Divano letto" and watch["max_price"] == 200.0
    assert watch["store_ids"] == ["456"] and watch["note"] == "per lo studio"
    with pytest.raises(ValueError, match="already watched"):
        db.create_watch(
            "divano letto", match_mode="words", max_price=200, store_ids=["456"]
        )
    with pytest.raises(ValueError, match="unknown stores"):
        db.create_watch("lack", store_ids=["999"])
    with pytest.raises(ValueError, match="at least 2"):
        db.create_watch("x")
    with pytest.raises(ValueError, match="match mode"):
        db.create_watch("lack", match_mode="fuzzy")
    with pytest.raises(ValueError, match="above 0"):
        db.create_watch("lack", max_price=0)
    with pytest.raises(ValueError, match="at least one store"):
        db.create_watch("lack", store_ids=[])
    before = watch["criteria_changed_at"]
    assert db.update_watch(watch_id, note="altro", actor="b")
    assert db.get_watch(watch_id)["criteria_changed_at"] == before
    assert db.update_watch(watch_id, max_price=None, actor="b")
    updated = db.get_watch(watch_id)
    assert updated["max_price"] is None and updated["criteria_changed_at"] > before
    assert updated["updated_by"] == "b"
    assert not db.update_watch(999, note="x", actor="b")
    assert db.delete_watch(watch_id, actor="b")
    assert not db.delete_watch(watch_id, actor="b")
    types = [e["type"] for e in db.list_events(limit=20)]
    assert types[:3] == ["watch_deleted", "watch_updated", "watch_updated"]


# -- offers and matches -------------------------------------------------------
def test_apply_watch_scan_records_offers_matches_and_results(store):
    watch = db.get_watch(db.create_watch("billy", actor="a"))
    run = db.start_scan("schedule")
    outcome = db.apply_watch_scan(
        run_id=run["id"],
        watch=watch,
        store_ids=["456"],
        items=[item(1, original_price=20.0, title="BILLY"), item(2, title="LACK")],
        matched=[("456", "1")],
        complete=True,
        result={"status": "ok", "pages": 1, "requests": 1, "total": 2},
    )
    assert (
        outcome.created == [1] and outcome.new_matches == [1] and outcome.matches == 1
    )
    assert db.count_offers(db.OfferFilters(status="all")) == 1  # LACK not stored
    offer = db.list_offers()[0]
    assert offer["discount_percent"] == 50 and offer["store_name"] == "IKEA Torino"
    assert offer["watches"] == [{"id": watch["id"], "query": "billy", "active": True}]
    assert offer["available"]
    result = db.get_scan(run["id"])["results"][0]
    assert (
        result["items"] == 2 and result["matches"] == 1 and result["new_matches"] == 1
    )
    assert db.get_watch(watch["id"])["last_match_at"]


def test_offer_filters_and_sorting(store):
    watch = db.get_watch(db.create_watch("billy", actor="a"))
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[
            item(1, price=30, title="BILLY", description="bianca"),
            item(2, price=10, title="BILLY", description="nera"),
            item(3, store="233", price=20, title="BILLY 100%_x"),
        ],
        matched=[("456", "1"), ("456", "2"), ("233", "3")],
        complete=False,
        result={},
    )
    by_price = db.list_offers(sort="price", order="asc")
    assert [o["price"] for o in by_price] == [10, 20, 30]
    assert db.count_offers(db.OfferFilters(store_ids=["233"])) == 1
    assert db.count_offers(db.OfferFilters(q="nera")) == 1
    assert db.count_offers(db.OfferFilters(q="100%_")) == 1  # LIKE wildcards escaped
    assert db.count_offers(db.OfferFilters(q="%")) == 1  # literal %
    assert db.count_offers(db.OfferFilters(q="a%")) == 0
    assert db.count_offers(db.OfferFilters(watch_id=watch["id"])) == 3
    assert db.count_offers(db.OfferFilters(max_price=20)) == 2
    assert db.list_offers(sort="bogus", order="bogus")  # falls back safely
    detail = db.get_offer(by_price[0]["id"])
    assert detail["prices"][0]["price"] == 10 and detail["matches"][0]["active"]
    assert db.get_offer(999) is None


def test_gone_requires_not_being_seen_since_the_scan_started(store):
    watch = db.get_watch(db.create_watch("billy", actor="a"))
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1)],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    start = db.now_iso()
    outcome = db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[],
        matched=[],
        complete=True,
        result={},
    )
    assert outcome.ended == 1 and outcome.gone_candidates == [1]
    # another search of the same scan lists it: not gone
    other = db.get_watch(db.create_watch("billy", match_mode="any", actor="a"))
    db.apply_watch_scan(
        run_id=None,
        watch=other,
        store_ids=["456"],
        items=[item(1)],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    assert db.mark_gone([1], not_seen_since=start) == []
    assert db.mark_gone([1], not_seen_since=db.now_iso()) == [1]
    assert db.list_offers(db.OfferFilters(status="gone"))[0]["id"] == 1


def test_incomplete_search_ends_nothing(store):
    watch = db.get_watch(db.create_watch("billy", actor="a"))
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1)],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    outcome = db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[],
        matched=[],
        complete=False,
        result={},
    )
    assert outcome.ended == 0 and db.count_offers() == 1


def test_known_offer_above_a_new_maximum_price_is_refreshed_not_gone(store):
    watch_id = db.create_watch("billy", actor="a")
    watch = db.get_watch(watch_id)
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1, price=50)],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    db.update_watch(watch_id, max_price=20, actor="a")
    watch = db.get_watch(watch_id)
    outcome = db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1, price=45)],
        matched=[],
        complete=True,
        result={},
    )
    assert outcome.ended == 1 and outcome.gone_candidates == []
    offer = db.list_offers(db.OfferFilters(status="all"))[0]
    assert offer["price"] == 45 and offer["gone_at"] is None and not offer["available"]
    assert outcome.price_changes == [(1, 50.0, 45.0)]


# -- notifications ------------------------------------------------------------
def test_pending_announcements_lifecycle(store):
    watch = db.get_watch(db.create_watch("billy", actor="a"))
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1, price=30), item(2, price=40)],
        matched=[("456", "1"), ("456", "2")],
        complete=True,
        result={},
    )
    pending = db.pending_new_offers()
    assert [o["id"] for o in pending] == [1, 2]
    assert pending[0]["watches"][0]["query"] == "billy"
    db.mark_announced(1, kind="new", price=30, ok=True)
    for _ in range(db.MAX_NOTIFY_ATTEMPTS):
        db.mark_announced(2, kind="new", price=40, ok=False)
    assert db.pending_new_offers() == []
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1, price=25), item(2, price=35)],
        matched=[("456", "1"), ("456", "2")],
        complete=True,
        result={},
    )
    drops = db.pending_price_drops()
    assert [(o["id"], o["price"], o["notified_price"]) for o in drops] == [
        (1, 25.0, 30.0)
    ]
    db.mark_announced(1, kind="price_drop", price=25, ok=True)
    assert db.pending_price_drops() == []


def test_skips_and_notification_log(store):
    watch = db.get_watch(db.create_watch("billy", actor="a"))
    db.create_recipient("42", label="Casa", actor="a")
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1)],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    assert db.skip_announcements([1], reason="no_recipients") == 1
    assert db.pending_new_offers() == []
    db.record_notification(
        chat_id="42", kind="new", status="sent", offer_id=1, title="BILLY", price=10
    )
    db.record_notification(
        chat_id="42", kind="new", status="failed", offer_id=1, error="Forbidden"
    )
    assert db.sent_chat_ids(1, "new") == {"42"}
    log = db.list_notifications()
    assert log[0]["status"] == "failed" and log[0]["recipient_label"] == "Casa"
    assert log[1]["store_name"] == "IKEA Torino"
    assert db.count_notifications(status="sent") == 1
    recipient = db.list_recipients()[0]
    assert recipient["last_sent_at"] and recipient["last_error"] == "Forbidden"
    with pytest.raises(ValueError):
        db.record_notification(chat_id="42", kind="spam", status="sent")


# -- recipients ---------------------------------------------------------------
def test_recipients():
    rid = db.create_recipient("-1001234567890", label="Gruppo", actor="a")
    db.create_recipient("@offerte_ikea", actor="a")
    with pytest.raises(ValueError, match="already"):
        db.create_recipient("-1001234567890")
    for bad in ("abc", "@ab", "12 34", ""):
        with pytest.raises(ValueError, match="invalid chat id"):
            db.create_recipient(bad)
    assert db.update_recipient(rid, enabled=False, actor="a")
    assert db.update_recipient(rid, label=None, actor="a")
    assert db.get_recipient(rid)["label"] is None
    assert db.enabled_chat_ids() == ["@offerte_ikea"]
    assert not db.update_recipient(999, enabled=True, actor="a")
    assert db.delete_recipient(rid, actor="a") and not db.delete_recipient(
        rid, actor="a"
    )


# -- scans and commands -------------------------------------------------------
def test_scan_queue_reuses_identical_requests_and_cancels():
    first, created = db.queue_scan(actor="a")
    again, created_again = db.queue_scan(actor="b")
    assert created and not created_again and first == again
    other, _ = db.queue_scan(watch_ids=[3, 1, 3], actor="a")
    assert other != first
    claimed = db.claim_queued_scan(version="1.0.0")
    assert claimed["id"] == first and claimed["status"] == "running"
    assert db.cancel_scan(other, actor="a") and not db.cancel_scan(first, actor="a")
    assert db.claim_queued_scan() is None
    with pytest.raises(ValueError):
        db.queue_scan(watch_ids=[])
    db.finish_scan(first, status="done", counters={"watches": 2, "bogus": 1})
    row = db.get_scan(first)
    assert (
        row["status"] == "done" and row["watches"] == 2 and row["duration_seconds"] >= 0
    )
    assert db.last_finished_scan()["id"] == first
    assert db.get_scan(other)["watch_ids"] == [1, 3]
    assert db.count_scans(status="cancelled") == 1


def test_recover_interrupted_work():
    run = db.start_scan("startup")
    command = db.queue_command("refresh_stores", actor="a")
    assert db.claim_command()["id"] == command
    assert db.recover_interrupted() == {"scans": 1, "commands": 1}
    assert db.get_scan(run["id"])["status"] == "failed"
    assert db.get_command(command)["status"] == "failed"


def test_commands():
    cid = db.queue_command("test_notification", {"chat_id": "42"}, actor="a")
    claimed = db.claim_command()
    assert claimed["payload"] == {"chat_id": "42"} and claimed["status"] == "running"
    db.finish_command(cid, ok=True, result={"message_id": 7})
    assert db.get_command(cid)["result"] == {"message_id": 7}
    with pytest.raises(ValueError):
        db.queue_command("format_disk")
    for _ in range(db.MAX_QUEUED_COMMANDS):
        db.queue_command("refresh_stores")
    with pytest.raises(ValueError, match="too many"):
        db.queue_command("refresh_stores")


# -- heartbeat, events, maintenance ------------------------------------------------
def test_scanner_status_roundtrip():
    assert db.get_scanner_status() is None
    db.set_scanner_status({"activity": "idle", "version": "1"})
    status = db.get_scanner_status()
    assert status["activity"] == "idle" and status["age_seconds"] < 5


def test_event_tail():
    first = db.add_event("a", x=1)
    db.add_event("b")
    assert [e["type"] for e in db.list_events_after(first)] == ["b"]
    assert db.latest_event_id() == first + 1
    assert db.list_events(types=["a"])[0]["payload"] == {"x": 1}
    assert db.list_events(before_id=first + 1)[0]["id"] == first


def test_prune_keeps_active_things(store, monkeypatch):
    watch = db.get_watch(db.create_watch("billy", actor="a"))
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1), item(2)],
        matched=[("456", "1"), ("456", "2")],
        complete=True,
        result={},
    )
    db.mark_gone([2], not_seen_since=db.now_iso())
    db.queue_scan(actor="a")
    old = db.start_scan("schedule")
    db.finish_scan(old["id"], status="done", counters={})
    monkeypatch.setattr(db.time, "time", lambda: 4_000_000_000.0)
    counts = db.prune(scan_days=30, events_days=30, gone_offer_days=30)
    assert counts["scan_runs"] == 1 and counts["offers"] == 1 and counts["events"] > 0
    assert db.count_scans(status="queued") == 1
    assert db.count_offers() == 1


def test_users_and_sessions():
    uid = db.add_user(email=" Mario@Example.com ", role="admin", actor="a")
    assert db.get_user_by_email("mario@example.COM")["id"] == uid
    with pytest.raises(ValueError):
        db.add_user(email="mario@example.com")
    with pytest.raises(ValueError):
        db.add_user(email="x@example.com", role="root")
    assert db.set_user_role(uid, "user", actor="a")
    assert db.count_users(role="admin") == 0
    sid = db.create_gui_session(
        "hash",
        auth="oauth",
        expires_at=db.iso_from_ts(4e9),
        email="mario@example.com",
        groups=["admins"],
    )
    assert db.get_gui_session("hash")["groups"] == ["admins"]
    assert db.revoke_gui_sessions(token_hash="hash", actor="a", reason="logout") == [
        sid
    ]
    assert db.get_gui_session("hash") is None
    assert db.delete_user(uid, actor="a")


# -- regressions found in review -------------------------------------------------
def test_watch_deleted_during_a_scan_is_recorded_not_fatal(store):
    snapshot = db.get_watch(db.create_watch("billy", actor="a"))
    run = db.start_scan("schedule")
    db.delete_watch(snapshot["id"], actor="a")
    outcome = db.apply_watch_scan(
        run_id=run["id"],
        watch=snapshot,
        store_ids=["456"],
        items=[item(1)],
        matched=[("456", "1")],
        complete=True,
        result={"status": "ok"},
    )
    assert outcome.stale and outcome.new_matches == []
    db.record_failed_search(
        run_id=run["id"],
        watch=snapshot,
        store_ids=["456"],
        result={"status": "error", "error": "x"},
    )
    results = db.get_scan(run["id"])["results"]
    assert [(r["watch_id"], r["status"]) for r in results] == [
        (None, "skipped"),
        (None, "error"),
    ]
    assert db.count_offers(db.OfferFilters(status="all")) == 0


def test_criteria_edited_during_a_scan_do_not_record_old_matches(store):
    watch_id = db.create_watch("divano", actor="a")
    snapshot = db.get_watch(watch_id)
    db.apply_watch_scan(
        run_id=None,
        watch=snapshot,
        store_ids=["456"],
        items=[item(1, title="DIVANO")],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    db.update_watch(watch_id, query="divano letto", actor="a")  # mid-scan edit
    outcome = db.apply_watch_scan(
        run_id=None,
        watch=snapshot,
        store_ids=["456"],
        items=[item(1, title="DIVANO")],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    assert outcome.stale
    # the next scan (new criteria) does not list it: ended, but not sold
    fresh = db.get_watch(watch_id)
    outcome = db.apply_watch_scan(
        run_id=None,
        watch=fresh,
        store_ids=["456"],
        items=[],
        matched=[],
        complete=True,
        result={},
    )
    assert outcome.ended == 1 and outcome.gone_candidates == []


def test_matches_in_stores_no_longer_searched_end_without_being_gone(store):
    db.set_store_enabled("233", True, actor="a")
    watch_id = db.create_watch("billy", store_ids=["456", "233"], actor="a")
    watch = db.get_watch(watch_id)
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456", "233"],
        items=[item(1), item(2, store="233")],
        matched=[("456", "1"), ("233", "2")],
        complete=True,
        result={},
    )
    db.set_store_enabled("233", False, actor="a")
    outcome = db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1)],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    assert outcome.ended == 1 and outcome.gone_candidates == []
    assert [o["store_id"] for o in db.list_offers()] == ["456"]


def test_disabled_or_storeless_watches_stop_listing_their_offers(store):
    watch_id = db.create_watch("billy", actor="a")
    watch = db.get_watch(watch_id)
    db.apply_watch_scan(
        run_id=None,
        watch=watch,
        store_ids=["456"],
        items=[item(1)],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    assert db.update_watch(watch_id, enabled=False, actor="a")
    assert db.count_offers() == 0
    assert db.update_watch(watch_id, enabled=True, actor="a")
    db.apply_watch_scan(
        run_id=None,
        watch=db.get_watch(watch_id),
        store_ids=["456"],
        items=[item(1)],
        matched=[("456", "1")],
        complete=True,
        result={},
    )
    assert db.count_offers() == 1 and db.pending_new_offers()  # never announced yet
    db.record_failed_search(
        run_id=None,
        watch=db.get_watch(watch_id),
        store_ids=[],
        result={"status": "skipped"},
    )
    assert db.count_offers() == 0
