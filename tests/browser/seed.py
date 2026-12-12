"""A realistic database for the browser tests (only ``src.db`` functions).

Stores of IKEA Italia, four watched products, two finished scans (the
second one with a price drop and an offer gone), a queued manual scan,
notifications sent and failed, recipients, a finished command, a changed
setting, a user and a scanner heartbeat (refreshed by the fixtures while a
test runs, so the scanner stays "online").
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

from src import config, db

IMAGE = "https://www.ikea.com/it/it/images/products/{slug}__{n}_pe{m}_s5.jpg"
# An image the test routes answer with 404: the placeholder must appear.
MISSING_IMAGE = (
    "https://www.ikea.com/it/it/images/products/missing__0000000_pe000000_s5.jpg"
)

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
    {"id": "455", "name": "IKEA Milano - Corsico", "city": "Corsico", "kind": "STORE"},
    {
        "id": "295",
        "name": "IKEA Milano - San Giuliano",
        "city": "San Giuliano",
        "kind": "STORE",
    },
    {"id": "1046", "name": "IKEA Milano - Albricci", "city": "Milano", "kind": "PAOP"},
    {"id": "234", "name": "IKEA Rome - Anagnina", "city": "Roma", "kind": "STORE"},
    {
        "id": "682",
        "name": "IKEA Rome - Fiumicino",
        "city": "Fiumicino (Roma)",
        "kind": "SMALL",
    },
    {"id": "353", "name": "IKEA Napoli", "city": "Afragola", "kind": "STORE"},
    {
        "id": "231",
        "name": "IKEA Bologna - Casalecchio",
        "city": "Casalecchio di Reno",
        "kind": "STORE",
    },
    {"id": "704", "name": "IKEA Cagliari - Elmas", "city": "Cagliari", "kind": "SMALL"},
]
ENABLED_STORES = ("456", "233", "455")


def _offer(
    ikea_id: str,
    store_id: str,
    title: str,
    description: str,
    price: float,
    original: float,
    *,
    slug: str,
    condition: str = "GOOD",
    reason_code: str = "EX_SHOW_ROOM",
    reason: str = "Esposizione",
    info: str | None = None,
    in_box: bool = False,
    image: str | None = None,
) -> dict[str, Any]:
    n = 600000 + int(ikea_id) % 99999
    return {
        "ikea_id": ikea_id,
        "store_id": store_id,
        "title": title,
        "description": description,
        "price": price,
        "original_price": original,
        "currency": "EUR",
        "condition": condition,
        "reason_code": reason_code,
        "reason": reason,
        "additional_info": info,
        "in_box": in_box,
        "image_url": image or IMAGE.format(slug=slug, n=f"0{n}", m=n + 1),
        "url": f"https://www.ikea.com/it/it/second-hand/buy-from-ikea/#/torino/{ikea_id}",
    }


@dataclass
class Seed:
    watches: dict[str, int] = field(default_factory=dict)
    offers: dict[str, int] = field(default_factory=dict)  # ikea_id -> offer id
    scans: list[int] = field(default_factory=list)
    queued_scan: int | None = None
    recipients: list[int] = field(default_factory=list)
    command: int | None = None


def _iso(days_ago: float) -> str:
    return db.iso_from_ts(time.time() - days_ago * 86400)


def heartbeat(**overrides: Any) -> None:
    """The scanner heartbeat of a healthy, idle scanner."""
    payload: dict[str, Any] = {
        "version": "1.2.3",
        "pid": 4242,
        "started_at": _iso(0.5),
        "activity": "idle",
        "current_run_id": None,
        "current_watch": None,
        "progress": None,
        "next_scan_at": db.iso_from_ts(time.time() + 540),
        "scans_paused": False,
        "scan_interval_seconds": 900,
        "last_scan": None,
        "telegram_configured": True,
        "env_recipients": ["@offerte_ikea_casa"],
        "stores_refreshed_at": _iso(0.2),
        "last_error": None,
        "warnings": [],
        "config": config.summary() | {"telegram_configured": True},
        "heartbeat_seconds": 5,
    }
    payload.update(overrides)
    db.set_scanner_status(payload)


def _scan(
    seed: Seed,
    watch_items: list[tuple[str, list[dict[str, Any]], list[tuple[str, str]]]],
    *,
    days_ago: float,
    status: str = "done",
    errors: int = 0,
) -> dict[int, db.WatchScanOutcome]:
    run = db.start_scan("schedule", version="1.2.3")
    outcomes: dict[int, db.WatchScanOutcome] = {}
    for name, items, matched in watch_items:
        watch = db.get_watch(seed.watches[name])
        assert watch is not None
        stores = watch["store_ids"] or list(ENABLED_STORES)
        outcomes[watch["id"]] = db.apply_watch_scan(
            run_id=run["id"],
            watch=watch,
            store_ids=stores,
            items=items,
            matched=matched,
            complete=True,
            result={
                "status": "ok",
                "pages": 1,
                "requests": 1,
                "total": len(items),
                "duration_ms": 840,
            },
            seen_at=_iso(days_ago),
        )
    if errors:
        watch = db.get_watch(seed.watches["LACK"])
        assert watch is not None
        db.record_failed_search(
            run_id=run["id"],
            watch=watch,
            store_ids=list(ENABLED_STORES),
            result={
                "status": "error",
                "http_status": 503,
                "requests": 4,
                "error": "IKEA ha risposto 503 Service Unavailable",
                "duration_ms": 12000,
            },
        )
    db.finish_scan(
        run["id"],
        status=status,
        counters={
            "watches": len(watch_items) + (1 if errors else 0),
            "requests": len(watch_items) + 4 * errors,
            "items": sum(len(items) for _, items, _ in watch_items),
            "matches": sum(len(matched) for _, _, matched in watch_items),
            "new_offers": sum(len(o.new_matches) for o in outcomes.values()),
            "price_drops": sum(len(o.price_changes) for o in outcomes.values()),
            "errors": errors,
        },
    )
    seed.scans.append(run["id"])
    return outcomes


def seed_database() -> Seed:
    """Fill the database of ``DB_PATH`` (already initialised)."""
    assert os.environ.get("DB_PATH"), "DB_PATH must point at a test database"
    seed = Seed()
    db.refresh_store_catalogue(STORES)
    for store_id in ENABLED_STORES:
        db.set_store_enabled(store_id, True, actor="gui:token")

    seed.watches["BILLY"] = db.create_watch(
        "BILLY", match_mode="exact", actor="gui:token"
    )
    seed.watches["KALLAX"] = db.create_watch(
        "KALLAX",
        match_mode="exact",
        max_price=40,
        actor="gui:token",
        note="Per lo studio",
    )
    seed.watches["divano letto"] = db.create_watch(
        "divano letto",
        match_mode="words",
        store_ids=["456"],
        actor="gui:oauth:anna@example.com",
    )
    seed.watches["LACK"] = db.create_watch(
        "LACK", match_mode="any", enabled=False, actor="gui:token"
    )

    billy = [
        _offer(
            "885521255",
            "456",
            "BILLY",
            "libreria, bianco, 80x28x202 cm",
            39.0,
            79.0,
            slug="billy-libreria-bianco",
            condition="AS_NEW",
            reason_code="CUSTOMER_RETURN",
            reason="Reso",
            in_box=True,
        ),
        _offer(
            "885521256",
            "233",
            "BILLY",
            "libreria, effetto rovere, 40x28x106 cm",
            19.0,
            35.0,
            slug="billy-libreria-effetto-rovere",
            info="graffio sul fianco sinistro",
        ),
        _offer(
            "885521257",
            "455",
            "BILLY",
            "anta, vetro, 40x192 cm",
            25.0,
            40.0,
            slug="billy-anta-vetro",
            condition="FAIR",
            image=MISSING_IMAGE,
        ),
    ]
    kallax = [
        _offer(
            "886000101",
            "456",
            "KALLAX",
            "scaffale, bianco, 77x147 cm",
            35.0,
            59.99,
            slug="kallax-scaffale-bianco",
        ),
        _offer(
            "886000102",
            "233",
            "KALLAX",
            "scaffale, nero-marrone, 147x147 cm",
            69.0,
            119.0,
            slug="kallax-scaffale-nero-marrone",
        ),
    ]
    sofa = [
        _offer(
            "887100001",
            "456",
            "FRIHETEN",
            "divano letto angolare con contenitore, Skiftebo grigio scuro",
            329.0,
            599.0,
            slug="friheten-divano-letto-angolare",
            condition="GOOD",
            info="fodera lavata, piccola macchia sul bracciolo",
        ),
        _offer(
            "887100002",
            "456",
            "HYLTARP",
            "divano letto a 2 posti, Gransel naturale",
            249.0,
            449.0,
            slug="hyltarp-divano-letto",
            condition="VERY_GOOD",
        ),
    ]
    first = _scan(
        seed,
        [
            ("BILLY", billy, [(o["store_id"], o["ikea_id"]) for o in billy]),
            ("KALLAX", kallax, [("456", "886000101")]),
            ("divano letto", sofa, [(o["store_id"], o["ikea_id"]) for o in sofa]),
        ],
        days_ago=6,
    )
    for outcome in first.values():
        for offer_id in outcome.new_matches:
            offer = db.get_offer(offer_id)
            assert offer is not None
            seed.offers[offer["ikea_id"]] = offer_id
            db.record_notification(
                chat_id="123456789",
                kind="new",
                status="sent",
                offer_id=offer_id,
                run_id=seed.scans[-1],
                title=offer["title"],
                price=offer["price"],
                telegram_message_id=1000 + offer_id,
            )
            db.mark_announced(offer_id, kind="new", price=offer["price"], ok=True)

    # the second scan: FRIHETEN cheaper, HYLTARP sold, one more BILLY
    sofa[0]["price"] = 279.0
    billy.append(
        _offer(
            "885521299",
            "233",
            "BILLY",
            "libreria con ante, bianco, 80x30x202 cm",
            59.0,
            129.0,
            slug="billy-libreria-con-ante",
            condition="GOOD",
        )
    )
    second = _scan(
        seed,
        [
            ("BILLY", billy, [(o["store_id"], o["ikea_id"]) for o in billy]),
            ("KALLAX", kallax, [("456", "886000101")]),
            ("divano letto", sofa[:1], [("456", "887100001")]),
        ],
        days_ago=0.4,
        status="partial",
        errors=1,
    )
    for outcome in second.values():
        for offer_id in outcome.new_matches:
            offer = db.get_offer(offer_id)
            assert offer is not None
            seed.offers[offer["ikea_id"]] = offer_id
            db.record_notification(
                chat_id="-1001234567890",
                kind="new",
                status="failed",
                offer_id=offer_id,
                title=offer["title"],
                price=offer["price"],
                error="Forbidden: bot was kicked from the supergroup chat",
            )
            db.record_notification(
                chat_id="123456789",
                kind="new",
                status="sent",
                offer_id=offer_id,
                title=offer["title"],
                price=offer["price"],
            )
            db.mark_announced(offer_id, kind="new", price=offer["price"], ok=True)
    # HYLTARP was sold (the watches were created "now", after the backdated
    # matches, so apply_watch_scan does not propose it as gone by itself)
    db.mark_gone([seed.offers["887100002"]], not_seen_since=db.now_iso())
    friheten = seed.offers["887100001"]
    db.record_notification(
        chat_id="123456789",
        kind="price_drop",
        status="sent",
        offer_id=friheten,
        title="FRIHETEN",
        price=279.0,
    )
    db.mark_announced(friheten, kind="price_drop", price=279.0, ok=True)

    seed.recipients.append(
        db.create_recipient("123456789", label="Telefono", actor="gui:token")
    )
    seed.recipients.append(
        db.create_recipient("-1001234567890", label="Gruppo casa", actor="gui:token")
    )
    db.update_recipient(seed.recipients[1], actor="gui:token", enabled=False)
    db.record_notification(
        chat_id="123456789", kind="test", status="sent", title="Messaggio di prova"
    )

    seed.command = db.queue_command("refresh_stores", actor="gui:token")
    claimed = db.claim_command()
    assert claimed is not None
    db.finish_command(
        claimed["id"],
        ok=True,
        result={"added": 0, "updated": 1, "missing": 0, "total": len(STORES)},
    )

    seed.queued_scan, _ = db.queue_scan(
        watch_ids=[seed.watches["KALLAX"]], actor="gui:token"
    )
    db.update_settings({"scan_interval_seconds": 900}, actor="gui:token")
    db.add_user(email="anna@example.com", role="admin", actor="gui:token")
    db.add_user(email="ospite@example.com", role="user", actor="gui:token")
    heartbeat()
    return seed
