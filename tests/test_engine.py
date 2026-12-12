"""Whole scans with the real IKEA and Telegram clients over fake transports."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from src import db, engine
from tests.helpers import FakeIkea, FakeTelegram, raw_offer


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def stores():
    db.refresh_store_catalogue(
        [
            {"id": "456", "name": "IKEA Torino"},
            {"id": "233", "name": "IKEA Carugate"},
            {"id": "704", "name": "IKEA Cagliari"},
        ]
    )
    db.set_store_enabled("456", True, actor="t")
    db.set_store_enabled("233", True, actor="t")


async def scan(fake_ikea, fake_bot=None, chats=("42",), *, watch_ids=None, env=()):
    for chat in chats:
        if not any(r["chat_id"] == chat for r in db.list_recipients()):
            db.create_recipient(chat, actor="t")
    bot = fake_bot.client() if fake_bot else None
    async with fake_ikea.client() as ikea:
        notifier = engine.Notifier(bot, env, pause=0)
        scanner = engine.ScanEngine(ikea, notifier)
        if watch_ids is None:
            run_row = db.start_scan("schedule", version="test")
        else:
            db.queue_scan(watch_ids=watch_ids, actor="t")
            run_row = db.claim_queued_scan(version="test")
        result = await scanner.run(run_row)
    if bot:
        await bot.aclose()
    return result


def test_new_offers_are_announced_once(stores):
    db.create_watch("billy", actor="t")
    fake = FakeIkea(
        [
            raw_offer(1, "456", "BILLY", description="libreria"),
            raw_offer(2, "233", "BILLY", description="libreria"),
            raw_offer(3, "704", "BILLY"),
        ]
    )  # store not enabled
    bot = FakeTelegram()
    result = run(scan(fake, bot))
    assert result["status"] == "done"
    assert result["new_offers"] == 2 and result["notifications_sent"] == 2
    photos = bot.sent("sendPhoto")
    assert [p["chat_id"] for p in photos] == ["42", "42"]
    assert "BILLY" in photos[0]["caption"]
    # a second scan finds the same offers: nothing new, nothing sent
    again = run(scan(fake, bot))
    assert again["new_offers"] == 0 and again["notifications_sent"] == 0
    assert len(bot.sent("sendPhoto")) == 2
    events = [e["type"] for e in db.list_events(limit=100)]
    assert events.count("offer_new") == 2


def test_only_enabled_stores_of_the_watch_are_searched(stores):
    db.create_watch("billy", store_ids=["456", "704"], actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY"), raw_offer(2, "233", "BILLY")])
    run(scan(fake))
    assert "stores=456&" in str(fake.requests[0].url)
    assert [o["store_id"] for o in db.list_offers()] == ["456"]


def test_watch_without_enabled_store_is_skipped(stores):
    watch = db.create_watch("billy", store_ids=["704"], actor="t")
    fake = FakeIkea([raw_offer(1, "704", "BILLY")])
    result = run(scan(fake))
    assert result["status"] == "done" and fake.requests == []
    results = db.get_scan(result["run_id"])["results"]
    assert results[0]["status"] == "skipped" and results[0]["watch_id"] == watch


def test_criteria_filter_the_search_results(stores):
    db.create_watch("billy", match_mode="exact", max_price=15, actor="t")
    fake = FakeIkea(
        [
            raw_offer(1, "456", "BILLY", price=12),
            raw_offer(2, "456", "BILLY", price=30),
            raw_offer(3, "456", "BILLY / OXBERG", price=10),
        ]
    )
    result = run(scan(fake))
    assert result["items"] == 3 and result["matches"] == 1
    assert [o["ikea_id"] for o in db.list_offers()] == ["1"]


def test_price_drop_is_announced_and_offer_gone_is_marked(stores):
    db.create_watch("billy", actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY", price=30)])
    bot = FakeTelegram()
    run(scan(fake, bot))
    fake.offers[0]["price"] = 25
    result = run(scan(fake, bot))
    assert result["price_drops"] == 1 and result["notifications_sent"] == 1
    assert "Prezzo ribassato" in bot.sent("sendPhoto")[-1]["caption"]
    # a price increase is recorded but not announced
    fake.offers[0]["price"] = 28
    result = run(scan(fake, bot))
    assert result["price_drops"] == 0 and result["notifications_sent"] == 0
    offer = db.list_offers()[0]
    assert [p["price"] for p in db.get_offer(offer["id"])["prices"]] == [30, 25, 28]
    # sold: the next complete search does not list it
    fake.offers = []
    result = run(scan(fake, bot))
    assert result["gone_offers"] == 1
    assert db.count_offers() == 0
    gone = db.list_offers(db.OfferFilters(status="gone"))[0]
    assert gone["gone_at"] and not gone["watches"][0]["active"]
    # listed again: back, not announced again
    fake.offers = [raw_offer(1, "456", "BILLY", price=28)]
    result = run(scan(fake, bot))
    assert result["new_offers"] == 0 and result["notifications_sent"] == 0
    assert db.count_offers() == 1
    assert "offer_back" in [e["type"] for e in db.list_events(limit=50)]


def test_truncated_search_never_marks_offers_gone(stores):
    db.create_watch("billy", match_mode="any", actor="t")
    fake = FakeIkea([raw_offer(i, "456", "BILLY") for i in range(1, 6)], page_size=2)

    async def go(max_pages):
        async with fake.client(page_size=2, max_pages=max_pages) as ikea:
            notifier = engine.Notifier(None, pause=0)
            return await engine.ScanEngine(ikea, notifier).run(
                db.start_scan("schedule")
            )

    run(go(5))
    assert db.count_offers() == 5
    fake.offers = fake.offers[:1] + [
        raw_offer(i, "456", "BILLY") for i in range(10, 20)
    ]
    result = run(go(1))
    assert result["gone_offers"] == 0
    scan_row = db.get_scan(result["run_id"])
    assert scan_row["results"][0]["status"] == "truncated"
    assert db.count_offers() >= 5


def test_a_changed_query_ends_matches_without_marking_gone(stores):
    watch = db.create_watch("billy", actor="t")
    fake = FakeIkea(
        [
            raw_offer(1, "456", "BILLY", description="libreria"),
            raw_offer(2, "456", "LACK", description="tavolino"),
        ]
    )
    run(scan(fake))
    db.update_watch(watch, query="lack", actor="t")
    result = run(scan(fake))
    assert result["gone_offers"] == 0
    offers = {o["title"]: o for o in db.list_offers(db.OfferFilters(status="all"))}
    # not sold (the new search simply does not cover it), but no longer watched
    assert offers["BILLY"]["gone_at"] is None and not offers["BILLY"]["available"]
    assert not offers["BILLY"]["watches"][0]["active"]
    assert offers["LACK"]["available"]
    assert [o["title"] for o in db.list_offers()] == ["LACK"]


def test_failed_search_is_partial_and_retried_messages(stores):
    db.create_watch("billy", actor="t")
    db.create_watch("lack", actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY"), raw_offer(2, "456", "LACK")])
    fake.search_errors["lack"] = 503
    bot = FakeTelegram()
    bot.failures["42"] = (500, "Internal Server Error")
    result = run(scan(fake, bot))
    assert result["status"] == "partial" and result["errors"] == 1
    assert result["notifications_failed"] == 1 and result["notifications_sent"] == 0
    assert "lack" in result["error"]
    # IKEA and Telegram work again: the failed announcement is retried
    fake.search_errors.clear()
    bot.failures.clear()
    result = run(scan(fake, bot))
    assert result["notifications_sent"] == 2  # BILLY retried + LACK now found
    log = db.list_notifications()
    assert [n["status"] for n in log] == ["sent", "sent", "failed"]


def test_every_search_failing_fails_the_scan(stores):
    db.create_watch("billy", actor="t")
    fake = FakeIkea()
    fake.search_errors["billy"] = 404
    result = run(scan(fake))
    assert result["status"] == "failed" and "HTTP 404" in result["error"]


def test_announcements_are_given_up_after_max_attempts(stores):
    db.create_watch("billy", actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY")])
    bot = FakeTelegram()
    bot.failures["42"] = (400, "Bad Request: chat not found")
    for _ in range(db.MAX_NOTIFY_ATTEMPTS + 2):
        run(scan(fake, bot))
    assert len(bot.sent()) == db.MAX_NOTIFY_ATTEMPTS
    assert db.pending_new_offers() == []


def test_partial_delivery_is_not_resent_to_chats_that_got_it(stores):
    db.create_watch("billy", actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY")])
    bot = FakeTelegram()
    result = run(scan(fake, bot, chats=("42", "43")))
    assert result["notifications_sent"] == 2
    assert {p["chat_id"] for p in bot.sent()} == {"42", "43"}


def test_env_recipients_are_added_and_deduplicated(stores):
    db.create_watch("billy", actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY")])
    bot = FakeTelegram()
    run(scan(fake, bot, chats=("42",), env=("42", "@canale_offerte")))
    assert [p["chat_id"] for p in bot.sent()] == ["42", "@canale_offerte"]


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("disabled", "disabled"),
        ("no_bot", "no_bot_token"),
        ("no_chat", "no_recipients"),
    ],
)
def test_skipped_announcements_are_never_sent_later(stores, setup, reason):
    db.create_watch("billy", actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY")])
    bot = FakeTelegram()
    if setup == "disabled":
        db.update_settings({"notify_new_offers": False}, actor="t")
        run(scan(fake, bot))
    elif setup == "no_bot":
        run(scan(fake, None))
    else:
        run(scan(fake, bot, chats=()))
    skipped = [
        e for e in db.list_events(limit=50) if e["type"] == "notifications_skipped"
    ]
    assert skipped and skipped[0]["payload"]["reason"] == reason
    db.update_settings({"notify_new_offers": True}, actor="t")
    run(scan(fake, bot))
    assert bot.sent() == []


def test_budget_beyond_ten_offers_goes_into_one_summary(stores):
    db.create_watch("billy", match_mode="any", actor="t")
    fake = FakeIkea([raw_offer(i, "456", f"BILLY{i}") for i in range(1, 16)])
    fake.search_filter = lambda q, o: True
    bot = FakeTelegram()
    result = run(scan(fake, bot))
    assert len(bot.sent("sendPhoto")) == engine.MAX_OFFER_MESSAGES_PER_SCAN
    summary = bot.sent("sendMessage")
    assert len(summary) == 1 and "Altre 5 nuove offerte" in summary[0]["text"]
    assert result["notifications_sent"] == 11
    assert db.pending_new_offers() == []


def test_photos_can_be_disabled(stores):
    db.create_watch("billy", actor="t")
    db.update_settings({"send_photos": False}, actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY")])
    bot = FakeTelegram()
    run(scan(fake, bot))
    assert bot.sent("sendPhoto") == [] and len(bot.sent("sendMessage")) == 1


def test_manual_scan_of_selected_products(stores):
    db.create_watch("billy", actor="t")
    second = db.create_watch("lack", enabled=False, actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY"), raw_offer(2, "456", "LACK")])
    result = run(scan(fake, watch_ids=[second]))
    assert result["watches"] == 1
    assert [o["title"] for o in db.list_offers()] == ["LACK"]


def test_stop_interrupts_between_products(stores):
    db.create_watch("billy", actor="t")
    db.create_watch("lack", actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY")])
    stop = asyncio.Event()

    async def go():
        async with fake.client() as ikea:

            def progress(done, total, watch):
                if done == 0:  # called before the first search
                    stop.set()

            scanner = engine.ScanEngine(
                ikea, engine.Notifier(None), on_progress=progress
            )
            return await scanner.run(db.start_scan("schedule"), stop=stop)

    result = run(go())
    assert result["status"] == "failed" and "interrupted" in result["error"]
    assert len(fake.requests) == 1


def test_test_message(stores):
    bot = FakeTelegram()

    async def go():
        client = bot.client()
        try:
            return await engine.Notifier(client).send_test("42")
        finally:
            await client.aclose()

    assert run(go()) == {"message_id": 101}
    assert db.list_notifications()[0]["kind"] == "test"

    async def no_bot():
        return await engine.Notifier(None).send_test("42")

    with pytest.raises(RuntimeError):
        run(no_bot())


def test_finish_is_retried_when_the_database_is_busy(stores, monkeypatch):
    calls = {"n": 0}
    original = db.finish_scan

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise sqlite3.OperationalError("database is locked")
        return original(*args, **kwargs)

    monkeypatch.setattr(db, "finish_scan", flaky)
    monkeypatch.setattr(engine, "FINISH_RETRY_SECONDS", 0.0)
    result = run(scan(FakeIkea()))
    assert calls["n"] == 3 and db.get_scan(result["run_id"])["status"] == "done"


def test_sending_counts_as_activity(stores):
    db.create_watch("billy", actor="t")
    fake = FakeIkea([raw_offer(1, "456", "BILLY"), raw_offer(2, "456", "BILLY")])
    bot = FakeTelegram()
    beats = []

    async def go():
        client = bot.client()
        async with fake.client() as ikea:
            db.create_recipient("42", actor="t")
            notifier = engine.Notifier(
                client, pause=0, on_activity=lambda: beats.append(1)
            )
            await engine.ScanEngine(ikea, notifier).run(db.start_scan("schedule"))
        await client.aclose()

    run(go())
    assert len(beats) == 2
