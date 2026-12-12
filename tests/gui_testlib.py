"""Helpers shared by the admin GUI tests (tests/test_gui_*.py).

The apps are built on a small static directory of their own (an
``index.html`` with the placeholders and two view modules), so the API tests
do not depend on the console's real front end.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from starlette.responses import RedirectResponse

from src import db, gui
from src.gui_auth import AuthSettings

TOKEN = "admin-token-0123456789abcdef"
SAME = {"Origin": "http://testserver"}
BEARER = {"Authorization": f"Bearer {TOKEN}"}

INDEX_HTML = """<!doctype html>
<html lang="it" data-asset-version="__ASSET_VERSION__" data-views="__VIEW_MODULES__">
<head><link rel="stylesheet" href="static/app.css?v=__ASSET_VERSION__"></head>
<body><noscript><a href="login?method=token">token</a></noscript></body>
</html>
"""


def make_static(root: Path) -> Path:
    """A minimal console: index.html, app.css and two views."""
    (root / "views").mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (root / "app.css").write_text("body { margin: 0 }\n", encoding="utf-8")
    (root / "views" / "overview.js").write_text("export default {}\n")
    (root / "views" / "offers.js").write_text("export default {}\n")
    return root


STATIC_DIR = make_static(Path(tempfile.mkdtemp(prefix="iks-gui-static-")))
atexit.register(shutil.rmtree, STATIC_DIR, ignore_errors=True)


def settings(**overrides: Any) -> AuthSettings:
    values: dict[str, Any] = {"secret_key": "k" * 40, "admin_token": TOKEN}
    values.update(overrides)
    return AuthSettings(**values)


def make_app(config: AuthSettings | None = None, **kwargs: Any) -> gui.GuiApp:
    kwargs.setdefault("static_dir", STATIC_DIR)
    return gui.create_app(config or settings(), **kwargs)


class FakeProvider:
    """Stand-in for an authlib client (authorize_redirect / token / userinfo)."""

    def __init__(self, claims=None, *, userinfo=None, token=None, error=None):
        self.claims = claims or {}
        self.userinfo_claims = userinfo
        self.token = token
        self.error = error
        self.redirect_uri = None
        self.userinfo_calls = 0

    async def authorize_redirect(self, request, redirect_uri):
        self.redirect_uri = str(redirect_uri)
        request.session["_state_provider_abc"] = {"data": {}, "exp": time.time() + 60}
        return RedirectResponse("https://idp.example.com/authorize?state=abc", 302)

    async def authorize_access_token(self, request):
        if self.error is not None:
            raise self.error
        if self.token is not None:
            return self.token
        return {"access_token": "at", "userinfo": dict(self.claims)}

    async def userinfo(self, token):
        self.userinfo_calls += 1
        if isinstance(self.userinfo_claims, BaseException):
            raise self.userinfo_claims
        return dict(self.userinfo_claims or {})


def oauth_app(provider: Any, **overrides: Any) -> gui.GuiApp:
    registry = SimpleNamespace(provider=provider)
    return make_app(settings(**overrides), oauth_registry=registry)


def oauth_login(app: Any, client: TestClient | None = None):
    client = client or TestClient(app)
    assert client.get("/login", follow_redirects=False).status_code == 302
    response = client.get("/auth", follow_redirects=False)
    return client, response


def logged_in(app: Any = None) -> TestClient:
    """A client with an admin-token cookie session."""
    client = TestClient(app or make_app())
    assert client.post("/login", json={"token": TOKEN}, headers=SAME).status_code == 200
    return client


def bearer_client(app: Any = None) -> TestClient:
    client = TestClient(app or make_app())
    client.headers.update(BEARER)
    return client


# ---------------------------------------------------------------------------
# Seed data
# ---------------------------------------------------------------------------
STORES = [
    {
        "id": "456",
        "name": "IKEA Torino - Collegno",
        "city": "Collegno",
        "kind": "STORE",
    },
    {
        "id": "233",
        "name": "IKEA Milano - Carugate",
        "city": "Carugate",
        "kind": "STORE",
    },
    {"id": "704", "name": "IKEA Cagliari - Elmas", "city": "Cagliari", "kind": "SMALL"},
]


def seed_stores(*enabled: str) -> None:
    db.refresh_store_catalogue(STORES)
    for store_id in enabled:
        db.set_store_enabled(store_id, True, actor="test")


def offer_item(ikea_id: str, store_id: str = "456", **fields: Any) -> dict[str, Any]:
    item = {
        "ikea_id": ikea_id,
        "store_id": store_id,
        "title": "BILLY",
        "description": "libreria, bianco",
        "price": 20.0,
        "original_price": 49.0,
        "currency": "EUR",
        "condition": "GOOD",
        "reason_code": "EX_SHOW_ROOM",
        "reason": "Esposizione",
        "additional_info": None,
        "in_box": False,
        "image_url": f"https://www.ikea.com/it/it/images/products/billy-{ikea_id}_s5.jpg",
        "url": f"https://www.ikea.com/it/it/second-hand/buy-from-ikea/#/torino/{ikea_id}",
    }
    item.update(fields)
    return item


def seed_offers(
    watch_id: int,
    items: list[dict[str, Any]],
    *,
    store_ids: list[str] | None = None,
    run_id: int | None = None,
) -> db.WatchScanOutcome:
    """Record ``items`` as matched by the watch (as a scan would)."""
    watch = db.get_watch(watch_id)
    assert watch is not None
    stores = store_ids or sorted({item["store_id"] for item in items}) or ["456"]
    return db.apply_watch_scan(
        run_id=run_id,
        watch=watch,
        store_ids=stores,
        items=items,
        matched=[(item["store_id"], item["ikea_id"]) for item in items],
        complete=True,
        result={"status": "ok", "pages": 1, "requests": 1, "total": len(items)},
    )


def heartbeat(**payload: Any) -> None:
    """Write a scanner heartbeat (now) with sensible defaults."""
    values: dict[str, Any] = {
        "version": "1.2.3",
        "pid": 42,
        "started_at": db.now_iso(),
        "activity": "idle",
        "current_run_id": None,
        "current_watch": None,
        "progress": None,
        "next_scan_at": None,
        "scans_paused": False,
        "scan_interval_seconds": 600,
        "last_scan": None,
        "telegram_configured": True,
        "env_recipients": [],
        "stores_refreshed_at": None,
        "last_error": None,
        "warnings": [],
        "config": {"ikea_country": "it"},
        "heartbeat_seconds": 5.0,
    }
    values.update(payload)
    db.set_scanner_status(values)


def age_heartbeat(seconds: float) -> None:
    with db.write() as conn:
        conn.execute(
            "UPDATE scanner_status SET heartbeat_at = ?",
            (db.iso_from_ts(time.time() - seconds),),
        )
