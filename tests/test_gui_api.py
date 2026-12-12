"""The admin API of the GUI (src.gui + src.gui_queries) against the contract."""

import csv
import io
import itertools
import json
import sqlite3
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from gui_testlib import (
    BEARER,
    SAME,
    FakeProvider,
    age_heartbeat,
    bearer_client,
    heartbeat,
    logged_in,
    make_app,
    oauth_app,
    oauth_login,
    offer_item,
    seed_offers,
    seed_stores,
    settings,
)

from src import db, gui, gui_queries


@pytest.fixture
def client():
    return bearer_client()


@pytest.fixture
def watch_id():
    seed_stores("456", "233")
    return db.create_watch("Billy", actor="test")


# Every admin route (method, path, JSON body) for the authorization matrix.
ADMIN_ROUTES = [
    ("GET", "/api/overview", None),
    ("GET", "/api/offers", None),
    ("GET", "/api/offers/1", None),
    ("GET", "/api/offers/export", None),
    ("GET", "/api/watches", None),
    ("POST", "/api/watches", {"query": "Billy"}),
    ("GET", "/api/watches/1", None),
    ("PATCH", "/api/watches/1", {"enabled": False}),
    ("DELETE", "/api/watches/1", None),
    ("GET", "/api/stores", None),
    ("PATCH", "/api/stores/456", {"enabled": True}),
    ("POST", "/api/stores/refresh", None),
    ("GET", "/api/scans", None),
    ("POST", "/api/scans", {}),
    ("GET", "/api/scans/1", None),
    ("POST", "/api/scans/1/cancel", None),
    ("GET", "/api/notifications", None),
    ("GET", "/api/recipients", None),
    ("POST", "/api/recipients", {"chat_id": "123"}),
    ("PATCH", "/api/recipients/1", {"label": "x"}),
    ("DELETE", "/api/recipients/1", None),
    ("POST", "/api/recipients/test", {"chat_id": "123"}),
    ("GET", "/api/commands", None),
    ("GET", "/api/commands/1", None),
    ("GET", "/api/settings", None),
    ("PUT", "/api/settings", {"send_photos": False}),
    ("GET", "/api/events", None),
    ("GET", "/api/system", None),
    ("GET", "/api/sessions", None),
    ("DELETE", "/api/sessions/1", None),
    ("POST", "/api/sessions/revoke-others", None),
    ("GET", "/api/users", None),
    ("POST", "/api/users", {"email": "a@example.com", "role": "user"}),
    ("PUT", "/api/users/1", {"role": "admin"}),
    ("DELETE", "/api/users/1", None),
]


def _call(client, method, path, body, headers=None):
    return client.request(method, path, json=body, headers=headers)


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_every_admin_route_needs_authentication(method, path, body):
    response = _call(TestClient(make_app()), method, path, body, headers=SAME)
    assert response.status_code == 401
    assert response.json() == {"detail": "Autenticazione richiesta"}


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_every_admin_route_needs_an_administrator(method, path, body):
    client, _ = oauth_login(oauth_app(FakeProvider({"sub": "u", "email": "u@x.it"})))
    response = _call(client, method, path, body, headers=SAME)
    assert response.status_code == 403
    assert response.json() == {"detail": "Privilegi di amministratore richiesti"}
    assert db.list_watches() == [] and db.list_recipients() == []


# ---------------------------------------------------------------------------
# Public routes
# ---------------------------------------------------------------------------
def test_health_reports_the_database_and_the_scanner():
    client = TestClient(make_app())
    assert client.get("/health").json() == {"ok": True, "db": "ok", "scanner": "never"}
    heartbeat()
    assert client.get("/health").json()["scanner"] == "online"
    age_heartbeat(60)
    assert client.get("/health").json()["scanner"] == "stale"
    age_heartbeat(600)
    assert client.get("/health").json()["scanner"] == "offline"


def test_health_debug_adds_details(monkeypatch):
    monkeypatch.setattr(gui.config, "HEALTH_DEBUG", True)
    body = TestClient(make_app()).get("/health").json()
    assert {"version", "scanner_age_seconds", "ws_clients", "tailer_running"} <= set(
        body
    )


def test_health_is_503_when_the_database_fails(monkeypatch):
    def broken():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(gui_queries, "ping", broken)
    response = TestClient(make_app()).get("/health")
    assert response.status_code == 503
    assert response.json() == {"ok": False, "db": "error"}


def test_database_errors_are_503(monkeypatch, client):
    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "list_watches", locked)
    response = client.get("/api/watches")
    assert response.status_code == 503
    assert response.json() == {"detail": "Database occupato: riprova tra poco"}
    assert response.headers["retry-after"] == "2"


def test_public_config_and_anonymous_me():
    client = TestClient(make_app())
    assert client.get("/config").json() == {
        "oauth_configured": False,
        "admin_token_set": True,
    }
    me = client.get("/api/me").json()
    assert me["authenticated"] is False and me["is_admin"] is False


def test_the_shell_is_served_with_the_asset_version():
    app = make_app()
    page = TestClient(app).get("/")
    assert page.status_code == 200
    version = app.state.gui.asset_version
    assert f'data-asset-version="{version}"' in page.text
    assert 'data-views="offers,overview"' in page.text
    assert "__ASSET_VERSION__" not in page.text


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------
def test_overview_counts_series_and_warnings(client, watch_id):
    seed_offers(watch_id, [offer_item("1"), offer_item("2", "233", price=5.0)])
    db.create_recipient("123456", label="Telefono", actor="test")
    db.record_notification(chat_id="123456", kind="new", status="sent", offer_id=1)
    db.record_notification(chat_id="123456", kind="new", status="failed", offer_id=2)
    heartbeat(env_recipients=["123456", "-1009"], telegram_configured=True)
    body = client.get("/api/overview", params={"tz": "Europe/Rome"}).json()
    assert body["counts"] == {
        "watches": 1,
        "watches_enabled": 1,
        "stores": 3,
        "stores_enabled": 2,
        "offers_available": 2,
        "offers_new_24h": 2,
        "offers_gone_7d": 0,
        "notifications_sent_24h": 1,
        "notifications_failed_24h": 1,
        "recipients": 2,  # the console chat and the env chats, deduplicated
    }
    series = body["series"]
    assert len(series["days"]) == 30
    assert (
        series["days"][-1]
        == datetime.now(UTC)
        .astimezone(gui_queries.time_zone("Europe/Rome"))
        .date()
        .isoformat()
    )
    assert series["new_offers"][-1] == 2 and sum(series["new_offers"]) == 2
    assert series["notifications"][-1] == 1
    assert series["time_zone"] == "Europe/Rome"
    assert body["warnings"] == []
    assert body["scanner"]["state"] == "online"
    assert [offer["ikea_id"] for offer in body["recent_offers"]] == ["2", "1"]
    assert body["recent_offers"][0]["thumbnail_url"].endswith("billy-2_s3.jpg")
    assert body["last_scan"] is None and body["active_scans"] == []


def test_overview_warnings_on_an_empty_database(client):
    body = client.get("/api/overview", params={"tz": "Not/AZone"}).json()
    codes = [warning["code"] for warning in body["warnings"]]
    assert codes == [
        "scanner_never",
        "no_stores_enabled",
        "no_watches",
        "no_recipients",
    ]
    assert all(warning["text"] for warning in body["warnings"])
    assert body["series"]["time_zone"] == "UTC"
    db.update_settings({"scans_paused": True}, actor="t")
    heartbeat(telegram_configured=False)
    age_heartbeat(1000)
    codes = [w["code"] for w in client.get("/api/overview").json()["warnings"]]
    assert codes[0] == "scanner_offline"
    assert "telegram_not_configured" in codes and codes[-1] == "scans_paused"


def test_overview_series_buckets_by_local_day():
    zone = gui_queries.time_zone("Europe/Rome")
    now = datetime(2026, 3, 30, 12, 0, tzinfo=UTC)
    boundaries = gui_queries.day_boundaries(3, zone, now)
    # 29 March 2026 is 23 hours long in Rome (summer time starts)
    lengths = [
        (b - a).total_seconds() / 3600 for a, b in itertools.pairwise(boundaries)
    ]
    assert lengths == [24.0, 23.0, 24.0]
    stamps = ["2026-03-29T22:30:00+00:00", "2026-03-27T23:30:00+00:00", "garbage"]
    assert gui_queries._bucket_counts(stamps, boundaries) == [1, 0, 1]


# ---------------------------------------------------------------------------
# Offers
# ---------------------------------------------------------------------------
def test_offers_list_filters_sort_and_page(client, watch_id):
    other = db.create_watch("Lack", actor="test")
    seed_offers(watch_id, [offer_item("1", price=30.0), offer_item("2", "233")])
    seed_offers(
        other, [offer_item("3", title="LACK", description="tavolino", price=5.0)]
    )
    outcome = db.apply_watch_scan(
        run_id=None,
        watch=db.get_watch(other),
        store_ids=["456"],
        items=[],
        matched=[],
        complete=True,
        result={"status": "ok"},
    )
    db.mark_gone(outcome.gone_candidates, not_seen_since=db.now_iso())
    body = client.get("/api/offers").json()
    assert body["total"] == 2 and body["limit"] == 50 and body["offset"] == 0
    assert {item["ikea_id"] for item in body["items"]} == {"1", "2"}
    item = body["items"][0]
    assert item["thumbnail_url"].endswith("_s3.jpg")
    assert item["store_name"] and item["watches"][0]["query"] == "Billy"
    gone = client.get("/api/offers", params={"status": "gone"}).json()
    assert [i["ikea_id"] for i in gone["items"]] == ["3"]
    assert gone["items"][0]["available"] is False
    every = client.get(
        "/api/offers", params={"status": "all", "sort": "price", "order": "asc"}
    ).json()
    assert [i["ikea_id"] for i in every["items"]] == ["3", "2", "1"]
    by_store = client.get("/api/offers", params={"store": "233,704"}).json()
    assert [i["ikea_id"] for i in by_store["items"]] == ["2"]
    by_watch = client.get("/api/offers", params={"watch": other, "status": "all"})
    assert [i["ikea_id"] for i in by_watch.json()["items"]] == ["3"]
    by_text = client.get("/api/offers", params={"q": "tavol", "status": "all"})
    assert [i["ikea_id"] for i in by_text.json()["items"]] == ["3"]
    page = client.get("/api/offers", params={"limit": 1, "offset": 1}).json()
    assert len(page["items"]) == 1 and page["total"] == 2
    future = client.get("/api/offers", params={"since": "2999-01-01T00:00:00Z"})
    assert future.json()["total"] == 0


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"store": "45 6"}, 400),
        ({"store": ",".join(str(i) for i in range(60))}, 400),
        ({"since": "yesterday"}, 400),
        ({"limit": 201}, 422),
        ({"limit": 0}, 422),
        ({"offset": -1}, 422),
        ({"sort": "random"}, 422),
        ({"order": "up"}, 422),
        ({"status": "sold"}, 422),
        ({"watch": 0}, 422),
        ({"watch": 2**64}, 422),
    ],
)
def test_offers_list_validation(client, params, status):
    assert client.get("/api/offers", params=params).status_code == status


def test_offer_detail(client, watch_id):
    seed_offers(watch_id, [offer_item("1")])
    seed_offers(watch_id, [offer_item("1", price=15.0)])
    offer_id = db.list_offers()[0]["id"]
    db.record_notification(chat_id="1", kind="new", status="sent", offer_id=offer_id)
    body = client.get(f"/api/offers/{offer_id}").json()
    assert [p["price"] for p in body["prices"]] == [20.0, 15.0]
    assert body["notifications"][0]["kind"] == "new"
    assert body["matches"][0]["query"] == "Billy"
    assert body["thumbnail_url"].endswith("billy-1_s3.jpg")
    assert client.get("/api/offers/999").status_code == 404
    assert client.get("/api/offers/999").json() == {"detail": "Offerta non trovata"}


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://www.ikea.com/it/it/images/products/a__0756690_pe749044_s5.jpg",
            "https://www.ikea.com/it/it/images/products/a__0756690_pe749044_s3.jpg",
        ),
        (
            "https://www.ikea.com/it/it/images/a.png",
            "https://www.ikea.com/it/it/images/a.png",
        ),
        ("http://www.ikea.com/a_s5.jpg", None),
        ("https://evil.example.com/a_s5.jpg", None),
        ("https://user:pw@www.ikea.com/a_s5.jpg", None),
        ("https://www.ikea.com:8443/a_s5.jpg", None),
        ("javascript:alert(1)", None),
        (None, None),
        (42, None),
    ],
)
def test_thumbnail_url(url, expected):
    assert gui_queries.thumbnail_url(url) == expected


def test_offers_export_csv_and_json(client, watch_id):
    seed_offers(
        watch_id,
        [
            offer_item("1", title="=HYPERLINK(1)", description="+danger"),
            offer_item("2", "233"),
        ],
    )
    response = client.get("/api/offers/export", params={"format": "csv"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["x-export-rows"] == "2"
    assert response.headers["x-export-truncated"] == "false"
    assert response.headers["content-disposition"].startswith(
        'attachment; filename="offerte-'
    )
    text = response.content.decode("utf-8")
    assert text.startswith("\ufeff")
    rows = list(csv.DictReader(io.StringIO(text[1:])))
    assert list(rows[0]) == list(gui_queries.EXPORT_COLUMNS)
    dangerous = next(row for row in rows if row["ikea_id"] == "1")
    assert dangerous["title"] == "'=HYPERLINK(1)"
    assert dangerous["description"] == "'+danger"
    assert dangerous["watches"] == "Billy"
    assert dangerous["available"] == "true"
    data = client.get(
        "/api/offers/export", params={"format": "json", "store": "233"}
    ).json()
    assert data["count"] == 1 and data["truncated"] is False
    assert data["filters"]["store"] == ["233"]
    assert data["items"][0]["ikea_id"] == "2"
    (event,) = [e for e in db.list_events_after(0) if e["type"] == gui.EXPORT_EVENT][
        -1:
    ]
    assert event["payload"]["format"] == "json" and event["payload"]["rows"] == 1
    assert client.get("/api/offers/export", params={"format": "xml"}).status_code == 422


def test_offers_export_refuses_cross_site_requests(client):
    response = client.get(
        "/api/offers/export", headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert response.status_code == 403


def test_offers_export_of_an_empty_list_is_the_header_only(client):
    text = client.get("/api/offers/export").content.decode("utf-8")
    assert text == "\ufeff" + ",".join(gui_queries.EXPORT_COLUMNS) + "\r\n"
    data = client.get("/api/offers/export", params={"format": "json"}).json()
    assert data["items"] == [] and data["count"] == 0


# ---------------------------------------------------------------------------
# Watches
# ---------------------------------------------------------------------------
def test_watch_crud(client):
    seed_stores("456")
    created = client.post(
        "/api/watches",
        json={
            "query": "  Billy   libreria ",
            "match_mode": "exact",
            "max_price": 30,
            "store_ids": ["456"],
            "note": "studio",
        },
    )
    assert created.status_code == 201
    watch = created.json()["watch"]
    assert watch["query"] == "Billy libreria"
    assert watch["match_mode"] == "exact" and watch["max_price"] == 30.0
    assert watch["store_ids"] == ["456"] and watch["enabled"] is True
    assert watch["created_by"] == "gui:bearer"
    assert watch["stats"] == {
        "matches_active": 0,
        "offers_available": 0,
        "matches_total": 0,
        "last_result": None,
    }
    watch_id = watch["id"]
    listing = client.get("/api/watches").json()["items"]
    assert [item["id"] for item in listing] == [watch_id]
    patched = client.patch(
        f"/api/watches/{watch_id}", json={"max_price": None, "store_ids": None}
    )
    assert patched.status_code == 200
    assert patched.json()["watch"]["max_price"] is None
    assert patched.json()["watch"]["store_ids"] is None
    assert patched.json()["watch"]["match_mode"] == "exact"  # untouched
    disabled = client.patch(f"/api/watches/{watch_id}", json={"enabled": False})
    assert disabled.json()["watch"]["enabled"] is False
    cleared = client.patch(f"/api/watches/{watch_id}", json={"note": None})
    assert cleared.json()["watch"]["note"] is None
    assert client.delete(f"/api/watches/{watch_id}").json() == {"ok": True}
    assert client.get(f"/api/watches/{watch_id}").status_code == 404
    assert client.delete(f"/api/watches/{watch_id}").status_code == 404
    assert (
        client.patch(f"/api/watches/{watch_id}", json={"note": "x"}).status_code == 404
    )
    types = [e["type"] for e in db.list_events_after(0)]
    assert types.count("watch_updated") == 3 and "watch_deleted" in types


@pytest.mark.parametrize(
    ("body", "status", "detail"),
    [
        ({"query": "a"}, 400, "Il nome del prodotto deve avere almeno 2 caratteri"),
        ({"query": "x" * 150}, 400, "Il nome del prodotto supera i 100 caratteri"),
        (
            {"query": "Billy", "max_price": 0},
            400,
            "Il prezzo massimo deve essere un numero maggiore di 0",
        ),
        (
            {"query": "Billy", "store_ids": []},
            400,
            "Scegli almeno un negozio, oppure tutti i negozi",
        ),
        ({"query": "Billy", "store_ids": ["999"]}, 400, "Negozi sconosciuti: 999"),
        ({"query": "Billy", "match_mode": "fuzzy"}, 422, None),
        ({"query": "Billy", "store_ids": ["../x"]}, 422, None),
        ({"query": "Billy", "colour": "red"}, 422, None),
        ({}, 422, None),
    ],
)
def test_watch_validation(client, body, status, detail):
    seed_stores()
    response = client.post("/api/watches", json=body)
    assert response.status_code == status
    if detail is not None:
        assert response.json() == {"detail": detail}
    assert db.list_watches() == []


def test_duplicate_watch_is_a_conflict(client):
    assert client.post("/api/watches", json={"query": "Billy"}).status_code == 201
    again = client.post("/api/watches", json={"query": "billy"})
    assert again.status_code == 409
    assert (
        again.json()["detail"]
        == "Questo prodotto è già monitorato con gli stessi criteri"
    )


def test_watch_patch_refuses_null_for_required_fields(client, watch_id):
    for field in ("query", "match_mode", "enabled"):
        response = client.patch(f"/api/watches/{watch_id}", json={field: None})
        assert response.status_code == 400
    assert client.patch(f"/api/watches/{watch_id}", json={}).status_code == 200


def test_watch_detail_lists_offers_available_first_and_results(client, watch_id):
    run = db.start_scan("manual")
    seed_offers(watch_id, [offer_item("1"), offer_item("2")], run_id=run["id"])
    outcome = db.apply_watch_scan(
        run_id=run["id"],
        watch=db.get_watch(watch_id),
        store_ids=["456"],
        items=[offer_item("2")],
        matched=[("456", "2")],
        complete=True,
        result={"status": "ok", "pages": 1},
    )
    db.mark_gone(outcome.gone_candidates, not_seen_since=db.now_iso())
    body = client.get(f"/api/watches/{watch_id}").json()
    assert [o["ikea_id"] for o in body["offers"]] == ["2", "1"]
    assert [o["available"] for o in body["offers"]] == [True, False]
    assert len(body["results"]) == 2 and body["results"][0]["store_ids"] == ["456"]
    stats = body["watch"]["stats"]
    assert stats["matches_active"] == 1 and stats["offers_available"] == 1
    assert stats["matches_total"] == 2
    assert stats["last_result"]["id"] == body["results"][0]["id"]
    listed = client.get("/api/watches").json()["items"][0]
    assert listed["stats"] == stats


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------
def test_stores_list_toggle_and_refresh(client, watch_id):
    other = db.create_watch("Lack", store_ids=["233"], actor="test")
    db.update_watch(other, enabled=True, actor="test")
    seed_offers(watch_id, [offer_item("1")])
    body = client.get("/api/stores").json()
    assert body["refreshed_at"] is not None
    stores = {store["id"]: store for store in body["items"]}
    assert stores["456"]["enabled"] is True and stores["456"]["offers_available"] == 1
    assert stores["456"]["watches"] == 1  # Billy (all stores)
    assert stores["233"]["watches"] == 2  # Billy and Lack
    assert stores["704"]["watches"] == 0  # disabled: never scanned
    toggled = client.patch("/api/stores/704", json={"enabled": True}).json()["store"]
    assert toggled["enabled"] is True and toggled["watches"] == 1
    assert client.patch("/api/stores/999", json={"enabled": True}).status_code == 404
    assert client.patch("/api/stores/4 5", json={"enabled": True}).status_code in (
        404,
        422,
    )
    assert client.patch("/api/stores/704", json={"enabled": "maybe"}).status_code == 422
    refresh = client.post("/api/stores/refresh")
    assert refresh.status_code == 202
    command = db.get_command(refresh.json()["command_id"])
    assert command["kind"] == "refresh_stores" and command["status"] == "queued"
    assert command["requested_by"] == "gui:bearer"


def test_a_full_command_queue_is_a_conflict(client, monkeypatch):
    monkeypatch.setattr(db, "MAX_QUEUED_COMMANDS", 1)
    assert client.post("/api/stores/refresh").status_code == 202
    full = client.post("/api/stores/refresh")
    assert full.status_code == 409
    assert "Troppe richieste" in full.json()["detail"]


# ---------------------------------------------------------------------------
# Scans
# ---------------------------------------------------------------------------
def test_scan_queue_list_detail_and_cancel(client, watch_id):
    first = client.post("/api/scans", json={})
    assert first.status_code == 202
    assert first.json()["created"] is True
    run_id = first.json()["run_id"]
    again = client.post("/api/scans")  # no body: every product too
    assert again.json() == {"run_id": run_id, "created": False}
    some = client.post("/api/scans", json={"watch_ids": [watch_id]}).json()
    assert some["created"] is True and some["run_id"] != run_id
    listing = client.get("/api/scans").json()
    assert listing["total"] == 2
    assert [item["id"] for item in listing["items"]] == [some["run_id"], run_id]
    queued = client.get("/api/scans", params={"status": "queued", "trigger": "manual"})
    assert queued.json()["total"] == 2
    detail = client.get(f"/api/scans/{some['run_id']}").json()
    assert detail["watch_ids"] == [watch_id] and detail["results"] == []
    assert client.post(f"/api/scans/{run_id}/cancel").json() == {"ok": True}
    assert client.post(f"/api/scans/{run_id}/cancel").json() == {"ok": False}
    assert client.post("/api/scans/999/cancel").status_code == 404
    assert client.get("/api/scans/999").status_code == 404
    assert client.get("/api/scans", params={"status": "nope"}).status_code == 422


def test_scan_of_unknown_or_no_products_is_refused(client, watch_id):
    unknown = client.post("/api/scans", json={"watch_ids": [watch_id, 77]})
    assert unknown.status_code == 400
    assert unknown.json() == {"detail": "Prodotti sconosciuti: 77"}
    empty = client.post("/api/scans", json={"watch_ids": []})
    assert empty.status_code == 400
    assert empty.json() == {"detail": "Scegli almeno un prodotto"}
    assert client.post("/api/scans", json={"watch_ids": [0]}).status_code == 422
    assert db.count_scans() == 0


# ---------------------------------------------------------------------------
# Notifications, recipients, commands
# ---------------------------------------------------------------------------
def test_notifications_list_and_filters(client, watch_id):
    seed_offers(watch_id, [offer_item("1")])
    db.create_recipient("123", label="Casa", actor="t")
    db.record_notification(chat_id="123", kind="new", status="sent", offer_id=1)
    db.record_notification(
        chat_id="123", kind="price_drop", status="failed", offer_id=1, error="Forbidden"
    )
    db.record_notification(chat_id="9", kind="test", status="sent")
    body = client.get("/api/notifications").json()
    assert body["total"] == 3
    assert [n["kind"] for n in body["items"]] == ["test", "price_drop", "new"]
    assert body["items"][2]["recipient_label"] == "Casa"
    assert body["items"][2]["store_name"] == "IKEA Torino - Collegno"
    failed = client.get("/api/notifications", params={"status": "failed"}).json()
    assert failed["total"] == 1 and failed["items"][0]["error"] == "Forbidden"
    tests = client.get("/api/notifications", params={"kind": "test"}).json()
    assert tests["total"] == 1
    assert client.get("/api/notifications", params={"kind": "spam"}).status_code == 422


def test_recipient_crud_and_test_message(client):
    heartbeat(env_recipients=["-100123"], telegram_configured=True)
    created = client.post(
        "/api/recipients", json={"chat_id": " 42 ", "label": "Telefono"}
    )
    assert created.status_code == 201
    recipient = created.json()["recipient"]
    assert recipient["chat_id"] == "42" and recipient["source"] == "console"
    assert recipient["enabled"] is True
    listing = client.get("/api/recipients").json()
    assert [item["chat_id"] for item in listing["items"]] == ["42"]
    assert listing["env"] == [{"chat_id": "-100123", "source": "environment"}]
    assert listing["telegram_configured"] is True
    rid = recipient["id"]
    patched = client.patch(f"/api/recipients/{rid}", json={"enabled": False})
    assert patched.json()["recipient"]["enabled"] is False
    relabelled = client.patch(f"/api/recipients/{rid}", json={"label": None})
    assert relabelled.json()["recipient"]["label"] is None
    assert (
        client.patch(f"/api/recipients/{rid}", json={"enabled": None}).status_code
        == 400
    )
    duplicate = client.post("/api/recipients", json={"chat_id": "42"})
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "Questa chat è già tra i destinatari"}
    invalid = client.post("/api/recipients", json={"chat_id": "not a chat"})
    assert invalid.status_code == 400
    assert invalid.json()["detail"].startswith("ID chat non valido")
    test = client.post("/api/recipients/test", json={"chat_id": "@my_channel"})
    assert test.status_code == 202
    command = client.get(f"/api/commands/{test.json()['command_id']}").json()
    assert command["kind"] == "test_notification"
    assert command["payload"] == {"chat_id": "@my_channel"}
    assert client.get("/api/commands").json()["items"][0]["id"] == command["id"]
    assert client.get("/api/commands/999").status_code == 404
    bad_test = client.post("/api/recipients/test", json={"chat_id": "x y"})
    assert bad_test.status_code == 400
    assert client.delete(f"/api/recipients/{rid}").json() == {"ok": True}
    assert client.delete(f"/api/recipients/{rid}").status_code == 404
    assert (
        client.patch(f"/api/recipients/{rid}", json={"label": "x"}).status_code == 404
    )


def test_recipients_without_a_scanner_heartbeat(client):
    listing = client.get("/api/recipients").json()
    assert listing == {"items": [], "env": [], "telegram_configured": False}


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def test_settings_read_update_and_reset(client):
    detail = client.get("/api/settings").json()["settings"]
    interval = detail["scan_interval_seconds"]
    assert interval["source"] == "default" and interval["minimum"] == 60
    assert set(detail) == set(db.SETTINGS)
    changed = client.put(
        "/api/settings", json={"scan_interval_seconds": 900, "send_photos": False}
    ).json()
    assert changed["changed"] == {"scan_interval_seconds": 900, "send_photos": False}
    assert changed["settings"]["scan_interval_seconds"]["source"] == "console"
    assert changed["settings"]["scan_interval_seconds"]["updated_by"] == "gui:bearer"
    reset = client.put("/api/settings", json={"scan_interval_seconds": None}).json()
    assert reset["settings"]["scan_interval_seconds"]["source"] == "default"
    unchanged = client.put("/api/settings", json={"send_photos": False}).json()
    assert unchanged["changed"] == {}


@pytest.mark.parametrize(
    ("body", "status", "detail"),
    [
        (
            {"scan_interval_seconds": 30},
            400,
            "Intervallo di scansione: il valore minimo è 60",
        ),
        (
            {"scan_interval_seconds": 10**6},
            400,
            "Intervallo di scansione: il valore massimo è 86400",
        ),
        (
            {"scan_interval_seconds": 61.5},
            400,
            "Intervallo di scansione: il valore deve essere un numero intero",
        ),
        (
            {"send_photos": 1},
            400,
            "Invio delle foto: il valore deve essere vero o falso",
        ),
        ({"colour": True}, 400, "Impostazione sconosciuta: colour"),
        ({"send_photos": "yes"}, 422, None),
    ],
)
def test_settings_validation(client, body, status, detail):
    response = client.put("/api/settings", json=body)
    assert response.status_code == status
    if detail is not None:
        assert response.json() == {"detail": detail}
    assert db.get_settings_detail()["send_photos"]["source"] == "default"


# ---------------------------------------------------------------------------
# Activity, system
# ---------------------------------------------------------------------------
def test_events_newest_first_with_filters(client, watch_id):
    db.add_event("scan_started", run_id=1)
    db.add_event("scan_finished", run_id=1, status="done")
    body = client.get("/api/events").json()
    assert [e["type"] for e in body["items"]][:2] == ["scan_finished", "scan_started"]
    assert body["total"] == len(db.list_events_after(0))
    assert body["items"][0]["payload"] == {"run_id": 1, "status": "done"}
    only = client.get("/api/events", params={"type": "scan_started,watch_created"})
    assert {e["type"] for e in only.json()["items"]} == {
        "scan_started",
        "watch_created",
    }
    before = client.get("/api/events", params={"before_id": body["items"][0]["id"]})
    assert before.json()["items"][0]["type"] == "scan_started"
    assert client.get("/api/events", params={"type": "DROP TABLE"}).status_code == 400
    too_many = ",".join(f"t_{chr(97 + i)}" for i in range(20))
    assert client.get("/api/events", params={"type": too_many}).status_code == 400


def test_system_page(client):
    heartbeat(version="9.9.9")
    body = client.get("/api/system").json()
    assert body["version"] == gui.__version__
    assert body["gui"]["token_login"] is True and body["gui"]["oauth"] is False
    assert body["gui"]["cookie_secure"] == "auto"
    assert body["scanner"]["version"] == "9.9.9"
    assert body["db"]["schema_version"] == db.SCHEMA_VERSION
    assert body["commands"] == []
    assert isinstance(body["config_warnings"], list)


def test_scanner_view_has_every_key():
    view = gui_queries.scanner_view(None)
    assert view["state"] == "never"
    assert set(gui_queries.SCANNER_KEYS) <= set(view)
    assert view["env_recipients"] == [] and view["warnings"] == []
    heartbeat(heartbeat_seconds=30.0)
    age_heartbeat(80)  # 3 heartbeats of 30 s: still online
    assert gui_queries.load_scanner()["state"] == "online"
    status = {"age_seconds": float("nan")}
    assert gui_queries.scanner_state(status) == "offline"


# ---------------------------------------------------------------------------
# Sessions and users
# ---------------------------------------------------------------------------
def test_sessions_can_be_listed_and_revoked():
    app = make_app()
    admin, other = logged_in(app), logged_in(app)
    listing = admin.get("/api/sessions").json()
    assert listing["total"] == 2 and len(listing["items"]) == 2
    current = [item for item in listing["items"] if item["current"]]
    assert [item["id"] for item in current] == [listing["current_session_id"]]
    other_id = next(item["id"] for item in listing["items"] if not item["current"])
    assert listing["items"][0]["who"] == "Token amministratore"
    revoked = admin.delete(f"/api/sessions/{other_id}", headers=SAME)
    assert revoked.json() == {"ok": True, "revoked": [other_id], "current": False}
    assert other.get("/api/watches").status_code == 401
    assert admin.delete(f"/api/sessions/{other_id}", headers=SAME).status_code == 404
    everything = admin.get("/api/sessions", params={"all": 1}).json()
    assert everything["total"] == 2
    ended = next(item for item in everything["items"] if item["id"] == other_id)
    assert ended["ended"] is True and ended["revoked_by"] == "gui:token"
    third = logged_in(app)
    others = admin.post("/api/sessions/revoke-others", headers=SAME).json()
    assert len(others["revoked"]) == 1
    assert third.get("/api/watches").status_code == 401
    assert admin.get("/api/watches").status_code == 200
    # a bearer client (no session) ends every session
    bearer = admin.post("/api/sessions/revoke-others", headers=BEARER).json()
    assert len(bearer["revoked"]) == 1
    assert admin.get("/api/watches").status_code == 401


def test_user_crud(client):
    created = client.post(
        "/api/users",
        json={"email": " Ada@Example.com ", "role": "ADMIN", "username": "ada"},
    )
    assert created.status_code == 201
    user = created.json()
    assert user["email"] == "Ada@Example.com" and user["role"] == "admin"
    assert user["created_by"] == "gui:bearer" and user["is_self"] is False
    duplicate = client.post("/api/users", json={"email": "ada@example.com"})
    assert duplicate.status_code == 409
    assert client.post("/api/users", json={"email": "nope"}).status_code == 400
    assert (
        client.post(
            "/api/users", json={"email": "b@example.com", "role": "root"}
        ).status_code
        == 400
    )
    listing = client.get("/api/users").json()
    assert listing["total"] == 1 and listing["admins"] == 1
    found = client.get("/api/users", params={"q": "ADA"}).json()
    assert [u["id"] for u in found["items"]] == [user["id"]]
    assert client.get("/api/users", params={"q": "zzz"}).json()["total"] == 0
    demoted = client.put(f"/api/users/{user['id']}", json={"role": "user"})
    assert demoted.json()["role"] == "user"
    assert client.put("/api/users/999", json={"role": "user"}).status_code == 404
    assert client.delete(f"/api/users/{user['id']}").json() == {
        "ok": True,
        "id": user["id"],
    }
    assert client.delete(f"/api/users/{user['id']}").status_code == 404
    types = [e["type"] for e in db.list_events_after(0)]
    assert types == ["user_created", "user_updated", "user_deleted"]


def test_the_last_db_admin_is_kept_without_other_admin_paths():
    db.add_user(email="boss@example.com", role="admin")
    provider = FakeProvider(
        {"sub": "b", "email": "boss@example.com", "email_verified": True}
    )
    app = oauth_app(provider, admin_token=None)
    client, _ = oauth_login(app)
    (boss,) = client.get("/api/users").json()["items"]
    assert boss["is_self"] is True
    refused = client.put(
        f"/api/users/{boss['id']}", json={"role": "user"}, headers=SAME
    )
    assert refused.status_code == 409
    assert "ultimo amministratore" in refused.json()["detail"]
    assert client.delete(f"/api/users/{boss['id']}", headers=SAME).status_code == 409
    second = client.post(
        "/api/users", json={"email": "two@example.com", "role": "admin"}, headers=SAME
    ).json()
    removed = client.delete(f"/api/users/{second['id']}", headers=SAME)
    assert removed.status_code == 200
    assert [e["type"] for e in db.list_events_after(0)][-1] == "user_deleted"


# ---------------------------------------------------------------------------
# Italian validation messages
# ---------------------------------------------------------------------------
def _db_error(call):
    with pytest.raises(ValueError) as caught:
        call()
    return caught.value


def test_every_db_validation_message_has_an_italian_text():
    seed_stores()
    db.create_watch("Billy", actor="t")
    db.create_recipient("1", actor="t")
    db.add_user(email="a@example.com")
    errors = [
        lambda: db.create_watch("a"),
        lambda: db.create_watch("x" * 150),
        lambda: db.create_watch("Lack", match_mode="fuzzy"),
        lambda: db.create_watch("Lack", max_price=-1),
        lambda: db.create_watch("Lack", max_price="abc"),
        lambda: db.create_watch("Lack", store_ids=[]),
        lambda: db.create_watch("Lack", store_ids="456"),
        lambda: db.create_watch("Lack", store_ids=["x" * 20]),
        lambda: db.create_watch("Lack", store_ids=["999"]),
        lambda: db.create_watch("billy"),
        lambda: db.create_recipient("not valid"),
        lambda: db.create_recipient("1"),
        lambda: db.update_settings({"nope": 1}, actor=None),
        lambda: db.update_settings({"send_photos": 1}, actor=None),
        lambda: db.update_settings({"scan_interval_seconds": "x"}, actor=None),
        lambda: db.update_settings({"scan_interval_seconds": 1.5}, actor=None),
        lambda: db.update_settings({"scan_interval_seconds": 1}, actor=None),
        lambda: db.update_settings({"scan_interval_seconds": 10**9}, actor=None),
        lambda: db.queue_scan(watch_ids=[]),
        lambda: db.add_user(email="A@example.com"),
        lambda: db.add_user(email="b@example.com", role="root"),
    ]
    for call in errors:
        exc = _db_error(call)
        status, detail = gui.italian_error(exc)
        assert detail != "Dati non validi", str(exc)
        assert status in (400, 409)
    assert gui.italian_error(ValueError("something new")) == (400, "Dati non validi")


def test_watch_limit_message(monkeypatch):
    monkeypatch.setattr(db, "MAX_WATCHES", 1)
    db.create_watch("Billy")
    exc = _db_error(lambda: db.create_watch("Lack"))
    assert gui.italian_error(exc) == (
        409,
        "Hai raggiunto il numero massimo di prodotti monitorati (1)",
    )


def test_recipient_limit_message(monkeypatch):
    monkeypatch.setattr(db, "MAX_RECIPIENTS", 1)
    db.create_recipient("1")
    exc = _db_error(lambda: db.create_recipient("2"))
    assert gui.italian_error(exc) == (
        409,
        "Hai raggiunto il numero massimo di destinatari (1)",
    )


def test_settings_body_size_is_bounded(client):
    body = {f"key_{i}": True for i in range(40)}
    response = client.put("/api/settings", json=body)
    assert response.status_code == 400
    assert response.json() == {"detail": "Troppe impostazioni in una richiesta"}


def test_unknown_routes_are_404(client):
    response = client.get("/api/nothing-here")
    assert response.status_code == 404


def test_cookie_session_works_on_the_api():
    client = logged_in(make_app(settings()))
    assert client.get("/api/overview").status_code == 200
    created = client.post("/api/watches", json={"query": "Billy"}, headers=SAME)
    assert created.status_code == 201
    assert created.json()["watch"]["created_by"] == "gui:token"


def test_large_bodies_are_refused(client):
    huge = {"query": "Billy", "note": "x" * 70000}
    response = client.post(
        "/api/watches",
        content=json.dumps(huge),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert db.list_watches() == []


def test_handlers_are_quick_enough(client, watch_id):
    items = [offer_item(str(i), title=f"BILLY {i}") for i in range(200)]
    seed_offers(watch_id, items)
    start = time.monotonic()
    assert client.get("/api/offers", params={"limit": 200}).json()["total"] == 200
    assert client.get("/api/overview").status_code == 200
    assert time.monotonic() - start < 5
