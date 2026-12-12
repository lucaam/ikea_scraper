"""One scan: search every watched product, record what changed, notify.

A scan (a ``scan_runs`` row, already ``running``) goes through the watched
products one at a time:

1. the stores of the product (its own list, or every enabled store; only
   enabled stores are searched);
2. one paginated IKEA search covering all those stores (src.ikea);
3. the results checked against the product's criteria (src.matching) and
   recorded in one transaction (``db.apply_watch_scan``): offers, price
   history, matches, the per-product result row.

Then the offers that disappeared are marked gone (``db.mark_gone``: only
those no search of this scan listed) and the pending announcements are sent
(:class:`Notifier`). Announcements are state-based (``db.pending_*``): an
offer whose message failed is retried by the next scans, an offer already
delivered to a chat is never sent there again.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import __version__, db, matching, metrics, telegram
from .ikea import IkeaClient, IkeaError
from .telegram import TelegramClient, TelegramError

logger = logging.getLogger(__name__)

# Messages with one offer each per scan and recipient; the other new offers
# of the scan go into one summary message.
MAX_OFFER_MESSAGES_PER_SCAN = 10
MAX_SUMMARY_OFFERS = 40
MAX_PRICE_DROP_MESSAGES_PER_SCAN = 10
# Pause between two messages (Telegram allows about one message per second
# and chat, twenty a minute in groups).
MESSAGE_PAUSE_SECONDS = 1.0

ProgressCallback = Callable[[int, int, Mapping[str, Any] | None], None]
# Retries of the write that closes a scan ("database is locked" on NFS).
FINISH_ATTEMPTS = 5
FINISH_RETRY_SECONDS = 2.0


async def retry_db(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """``await db.aio(fn, ...)``, retried on ``sqlite3.OperationalError``.

    For the writes that close a scan or a command: without them the row
    stays ``running`` until the next restart.
    """
    for attempt in range(1, FINISH_ATTEMPTS + 1):
        try:
            return await db.aio(fn, *args, **kwargs)
        except sqlite3.OperationalError as exc:
            if attempt == FINISH_ATTEMPTS:
                raise
            logger.warning(
                "%s failed (%s): retry %d/%d",
                getattr(fn, "__name__", "db call"),
                exc,
                attempt,
                FINISH_ATTEMPTS - 1,
            )
            await asyncio.sleep(FINISH_RETRY_SECONDS * attempt)
    return None


class Notifier:
    """Delivers the pending announcements to every recipient."""

    def __init__(
        self,
        bot: TelegramClient | None,
        env_chat_ids: Sequence[str] = (),
        *,
        pause: float = MESSAGE_PAUSE_SECONDS,
        sleep: Callable[[float], Any] = asyncio.sleep,
        on_activity: Callable[[], None] | None = None,
    ) -> None:
        self.bot = bot
        self.env_chat_ids = tuple(env_chat_ids)
        self.pause = pause
        self._sleep = sleep
        # Called before every message: sending can take minutes, and the
        # scanner's liveness check must see it as progress.
        self.on_activity = on_activity

    async def recipients(self) -> list[str]:
        """Enabled console recipients, then the environment ones (no duplicates)."""
        chats = await db.aio(db.enabled_chat_ids)
        for chat in self.env_chat_ids:
            if chat not in chats:
                chats.append(chat)
        return chats

    def _skip_reason(self, enabled: bool, recipients: Sequence[str]) -> str | None:
        if not enabled:
            return "disabled"
        if self.bot is None:
            return "no_bot_token"
        if not recipients:
            return "no_recipients"
        return None

    async def announce(
        self, settings: Mapping[str, Any], *, run_id: int | None
    ) -> tuple[int, int]:
        """Send what is pending; ``(messages sent, messages failed)``."""
        recipients = await self.recipients()
        sent = failed = 0
        pending = await db.aio(db.pending_new_offers, 500)
        if pending:
            reason = self._skip_reason(
                bool(settings.get("notify_new_offers")), recipients
            )
            if reason:
                await db.aio(
                    db.skip_announcements, [o["id"] for o in pending], reason=reason
                )
                logger.info("%d new offers not announced (%s)", len(pending), reason)
            else:
                single = pending[:MAX_OFFER_MESSAGES_PER_SCAN]
                rest = pending[MAX_OFFER_MESSAGES_PER_SCAN:]
                for offer in single:
                    ok, bad = await self._deliver(
                        offer, db.NotificationKind.NEW, recipients, settings, run_id
                    )
                    sent, failed = sent + ok, failed + bad
                if rest:
                    ok, bad = await self._deliver_summary(rest, recipients, run_id)
                    sent, failed = sent + ok, failed + bad
        drops = await db.aio(db.pending_price_drops, 500)
        if drops:
            reason = self._skip_reason(
                bool(settings.get("notify_price_drops")), recipients
            )
            if reason:
                await db.aio(db.skip_price_drops, [o["id"] for o in drops])
            else:
                for offer in drops[:MAX_PRICE_DROP_MESSAGES_PER_SCAN]:
                    ok, bad = await self._deliver(
                        offer,
                        db.NotificationKind.PRICE_DROP,
                        recipients,
                        settings,
                        run_id,
                    )
                    sent, failed = sent + ok, failed + bad
                # Beyond the budget: accepted silently (they would pile up).
                await db.aio(
                    db.skip_price_drops,
                    [o["id"] for o in drops[MAX_PRICE_DROP_MESSAGES_PER_SCAN:]],
                )
        return sent, failed

    async def _send(
        self,
        chat_id: str,
        text: str,
        *,
        kind: str,
        photo_url: str | None,
        offer: Mapping[str, Any] | None,
        run_id: int | None,
    ) -> bool:
        assert self.bot is not None
        if self.on_activity is not None:
            self.on_activity()
        try:
            message_id = await self.bot.send_offer(chat_id, text, photo_url=photo_url)
        except TelegramError as exc:
            logger.warning("Telegram message to %s failed: %s", chat_id, exc)
            metrics.NOTIFICATIONS.labels(kind=kind, status="failed").inc()
            await db.aio(
                db.record_notification,
                chat_id=chat_id,
                kind=kind,
                status=db.NotificationStatus.FAILED,
                offer_id=offer.get("id") if offer else None,
                run_id=run_id,
                title=offer.get("title") if offer else None,
                price=offer.get("price") if offer else None,
                error=exc.description,
            )
            return False
        metrics.NOTIFICATIONS.labels(kind=kind, status="sent").inc()
        await db.aio(
            db.record_notification,
            chat_id=chat_id,
            kind=kind,
            status=db.NotificationStatus.SENT,
            offer_id=offer.get("id") if offer else None,
            run_id=run_id,
            title=offer.get("title") if offer else None,
            price=offer.get("price") if offer else None,
            telegram_message_id=message_id,
        )
        if self.pause > 0:
            await self._sleep(self.pause)
        return True

    async def _deliver(
        self,
        offer: Mapping[str, Any],
        kind: str,
        recipients: Sequence[str],
        settings: Mapping[str, Any],
        run_id: int | None,
    ) -> tuple[int, int]:
        price = offer.get("price")
        already = await db.aio(
            db.sent_chat_ids,
            offer["id"],
            kind,
            price=price if kind == db.NotificationKind.PRICE_DROP else None,
        )
        targets = [chat for chat in recipients if chat not in already]
        text = telegram.offer_message(
            offer, kind=kind, old_price=offer.get("notified_price")
        )
        photo = offer.get("image_url") if settings.get("send_photos", True) else None
        sent = failed = 0
        for chat in targets:
            if await self._send(
                chat, text, kind=kind, photo_url=photo, offer=offer, run_id=run_id
            ):
                sent += 1
            else:
                failed += 1
        delivered = sent > 0 or not targets or len(already) > 0
        await db.aio(
            db.mark_announced, offer["id"], kind=kind, price=price, ok=delivered
        )
        return sent, failed

    async def _deliver_summary(
        self,
        offers: Sequence[Mapping[str, Any]],
        recipients: Sequence[str],
        run_id: int | None,
    ) -> tuple[int, int]:
        text = telegram.summary_message(offers[:MAX_SUMMARY_OFFERS], total=len(offers))
        sent = failed = 0
        for chat in recipients:
            if await self._send(
                chat,
                text,
                kind=db.NotificationKind.NEW,
                photo_url=None,
                offer=None,
                run_id=run_id,
            ):
                sent += 1
            else:
                failed += 1
        for offer in offers:
            await db.aio(
                db.mark_announced,
                offer["id"],
                kind=db.NotificationKind.NEW,
                price=offer.get("price"),
                ok=sent > 0,
            )
        return sent, failed

    async def send_test(self, chat_id: str) -> dict[str, Any]:
        """The "test message" of the GUI; raises TelegramError / RuntimeError."""
        if self.bot is None:
            raise RuntimeError("TELEGRAM_BOT_TOKEN non è impostato sullo scanner")
        try:
            message_id = await self.bot.send_message(
                chat_id, telegram.test_message(__version__)
            )
        except TelegramError as exc:
            metrics.NOTIFICATIONS.labels(kind="test", status="failed").inc()
            await db.aio(
                db.record_notification,
                chat_id=chat_id,
                kind=db.NotificationKind.TEST,
                status=db.NotificationStatus.FAILED,
                error=exc.description,
            )
            raise
        metrics.NOTIFICATIONS.labels(kind="test", status="sent").inc()
        await db.aio(
            db.record_notification,
            chat_id=chat_id,
            kind=db.NotificationKind.TEST,
            status=db.NotificationStatus.SENT,
            telegram_message_id=message_id,
        )
        return {"message_id": message_id}


class ScanEngine:
    """Runs scans; ``on_progress(done, total, watch)`` reports each product."""

    def __init__(
        self,
        ikea: IkeaClient,
        notifier: Notifier,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        self.ikea = ikea
        self.notifier = notifier
        self.on_progress = on_progress

    def _progress(self, done: int, total: int, watch: Mapping[str, Any] | None) -> None:
        if self.on_progress is not None:
            self.on_progress(done, total, watch)

    async def run(
        self, run: Mapping[str, Any], *, stop: asyncio.Event | None = None
    ) -> dict[str, Any]:
        """Run the scan ``run`` to its end; the finished status and counters.

        The scan always ends with :func:`db.finish_scan`, also when it is
        cancelled (shutdown) or fails unexpectedly.
        """
        run_id = int(run["id"])
        started_at = str(run.get("started_at") or db.now_iso())
        started = time.monotonic()
        counters: dict[str, int] = dict.fromkeys(db.SCAN_COUNTERS, 0)
        status = db.ScanStatus.FAILED
        error: str | None = None
        try:
            status, error = await self._scan(run, started_at, counters, stop)
        except asyncio.CancelledError:
            error = "interrupted (the scanner stopped)"
            db.finish_scan(run_id, status=status, counters=counters, error=error)
            metrics.observe_scan(str(run.get("trigger")), status, None)
            raise
        except Exception as exc:
            logger.exception("Scan %d failed", run_id)
            error = f"unexpected error: {type(exc).__name__}: {exc}"
        await retry_db(
            db.finish_scan, run_id, status=status, counters=counters, error=error
        )
        duration = time.monotonic() - started
        metrics.observe_scan(str(run.get("trigger")), status, duration)
        logger.info(
            "Scan %d %s in %.1f s: %d products, %d requests, %d matches, %d new,"
            " %d price drops, %d gone, %d messages sent, %d failed, %d errors",
            run_id,
            status,
            duration,
            counters["watches"],
            counters["requests"],
            counters["matches"],
            counters["new_offers"],
            counters["price_drops"],
            counters["gone_offers"],
            counters["notifications_sent"],
            counters["notifications_failed"],
            counters["errors"],
        )
        await self._refresh_gauges()
        return {"run_id": run_id, "status": status, "error": error, **counters}

    async def _scan(
        self,
        run: Mapping[str, Any],
        started_at: str,
        counters: dict[str, int],
        stop: asyncio.Event | None,
    ) -> tuple[str, str | None]:
        run_id = int(run["id"])
        settings = await db.aio(db.get_settings)
        watches = await db.aio(db.list_watches)
        wanted = run.get("watch_ids")
        if wanted:
            selected = set(wanted)
            watches = [watch for watch in watches if watch["id"] in selected]
        else:
            watches = [watch for watch in watches if watch["enabled"]]
        enabled = await db.aio(db.enabled_store_ids)
        enabled_set = set(enabled)
        counters["watches"] = len(watches)
        new_offers: set[int] = set()
        gone_candidates: set[int] = set()
        searched = failed = 0
        last_error: str | None = None
        for index, watch in enumerate(watches):
            if stop is not None and stop.is_set():
                return db.ScanStatus.FAILED, "interrupted (the scanner is stopping)"
            self._progress(index, len(watches), watch)
            wanted_stores = watch["store_ids"] or enabled
            stores = sorted(store for store in wanted_stores if store in enabled_set)
            if not stores:
                await db.aio(
                    db.record_failed_search,
                    run_id=run_id,
                    watch=watch,
                    store_ids=[],
                    result={
                        "status": db.ResultStatus.SKIPPED,
                        "error": "no enabled store for this product",
                    },
                )
                continue
            began = time.perf_counter()
            try:
                result = await self.ikea.search(watch["query"], stores)
            except IkeaError as exc:
                failed += 1
                counters["errors"] += 1
                last_error = f"{watch['query']}: {exc}"
                logger.warning("Search %r failed: %s", watch["query"], exc)
                await db.aio(
                    db.record_failed_search,
                    run_id=run_id,
                    watch=watch,
                    store_ids=stores,
                    result={
                        "status": db.ResultStatus.ERROR,
                        "http_status": exc.status,
                        "error": str(exc),
                        "duration_ms": int((time.perf_counter() - began) * 1000),
                    },
                )
                continue
            searched += 1
            counters["requests"] += result.requests
            counters["items"] += len(result.items)
            matched = [
                (offer["store_id"], offer["ikea_id"])
                for offer in result.items
                if matching.matches(watch, offer)
            ]
            outcome = await db.aio(
                db.apply_watch_scan,
                run_id=run_id,
                watch=watch,
                store_ids=stores,
                items=result.items,
                matched=matched,
                complete=not result.truncated,
                result={
                    "status": (
                        db.ResultStatus.TRUNCATED
                        if result.truncated
                        else db.ResultStatus.OK
                    ),
                    "http_status": result.http_status,
                    "pages": result.pages,
                    "requests": result.requests,
                    "total": result.total,
                    "duration_ms": int((time.perf_counter() - began) * 1000),
                },
            )
            counters["matches"] += outcome.matches
            new_offers.update(set(outcome.created) & set(outcome.new_matches))
            counters["price_drops"] += sum(
                1
                for _offer, old, new in outcome.price_changes
                if old is not None and new is not None and new < old - db.PRICE_EPSILON
            )
            gone_candidates.update(outcome.gone_candidates)
        self._progress(len(watches), len(watches), None)
        counters["new_offers"] = len(new_offers)
        gone = await db.aio(db.mark_gone, gone_candidates, not_seen_since=started_at)
        counters["gone_offers"] = len(gone)
        metrics.OFFERS_NEW.inc(len(new_offers))
        metrics.OFFERS_GONE.inc(len(gone))
        metrics.PRICE_DROPS.inc(counters["price_drops"])
        sent, failed_messages = await self.notifier.announce(settings, run_id=run_id)
        counters["notifications_sent"] = sent
        counters["notifications_failed"] = failed_messages
        if failed and not searched:
            return db.ScanStatus.FAILED, last_error
        if failed:
            return db.ScanStatus.PARTIAL, last_error
        return db.ScanStatus.DONE, None

    async def _refresh_gauges(self) -> None:
        try:
            available = await db.aio(
                db.count_offers, db.OfferFilters(status=db.OfferStatus.AVAILABLE)
            )
            watches = len(await db.aio(db.list_watches, enabled_only=True))
            stores = len(await db.aio(db.enabled_store_ids))
        except Exception:
            logger.warning("Cannot refresh the gauges", exc_info=True)
            return
        metrics.refresh_gauges(
            offers_available=available, watches=watches, stores=stores
        )
