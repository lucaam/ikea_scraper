"""Telegram Bot API client and the notification messages.

Messages use the HTML parse mode with every value escaped (the old app sent
unescaped Markdown, so an offer whose description contained ``_`` or ``*``
was refused by Telegram). A photo is sent with the text as its caption; when
Telegram cannot use the photo (it fetches the URL itself and may fail), the
text is sent alone.

Retries: HTTP 429 waits ``parameters.retry_after`` (at most
:data:`MAX_RETRY_AFTER_SECONDS`), network errors and 5xx back off
exponentially, up to :data:`config.TELEGRAM_MAX_RETRIES` times. The bot token
is part of every API URL: errors and logs never include a URL.
"""

from __future__ import annotations

import asyncio
import html
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Self

import httpx

from . import config

logger = logging.getLogger(__name__)

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
MAX_RETRY_AFTER_SECONDS = 120.0
MAX_BACKOFF_SECONDS = 30.0
# Telegram refuses the photo (not the chat): the text is sent alone.
_PHOTO_ERRORS = (
    "wrong file identifier",
    "failed to get http url content",
    "wrong type of the web page content",
    "photo_invalid_dimensions",
    "image_process_failed",
    "wrong remote file identifier",
)

CONDITIONS = {
    "NEW": "Nuovo",
    "AS_NEW": "Come nuovo",
    "VERY_GOOD": "Ottimo",
    "GOOD": "Buono",
    "WELL_USED": "Usato",
    "FAIR": "Discreto",
    "OK": "Discreto",
}


class TelegramError(Exception):
    """A Bot API call failed (``retryable``: worth trying again later)."""

    def __init__(
        self,
        description: str,
        *,
        status: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(description)
        self.description = description
        self.status = status
        self.retryable = retryable


Sleep = Callable[[float], Awaitable[None]]


class TelegramClient:
    """``async with TelegramClient(token) as bot: await bot.send_message(...)``."""

    def __init__(
        self,
        token: str,
        *,
        api_base: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if not token:
            raise ValueError("a bot token is required")
        self._token = token
        self._base = (api_base or config.TELEGRAM_API_BASE).rstrip("/")
        self.max_retries = (
            config.TELEGRAM_MAX_RETRIES if max_retries is None else max(0, max_retries)
        )
        self._sleep = sleep
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(timeout or config.TELEGRAM_TIMEOUT_SECONDS),
            trust_env=False,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    def redact(self, text: str) -> str:
        return text.replace(self._token, "<token>")

    async def call(
        self,
        method: str,
        payload: Mapping[str, Any],
        *,
        max_retries: int | None = None,
    ) -> Any:
        """POST a Bot API method; its ``result`` or :class:`TelegramError`."""
        url = f"{self._base}/bot{self._token}/{method}"
        retries = self.max_retries if max_retries is None else max(0, max_retries)
        attempt = 0
        while True:
            try:
                response = await self._client.post(url, json=dict(payload))
            except httpx.TransportError as exc:
                reason = type(exc).__name__
                if attempt >= retries:
                    raise TelegramError(
                        f"Telegram is unreachable ({reason})", retryable=True
                    ) from None
                delay = min(MAX_BACKOFF_SECONDS, 2.0**attempt)
                logger.info(
                    "Telegram %s failed (%s): retry in %.0f s", method, reason, delay
                )
                attempt += 1
                await self._sleep(delay)
                continue
            except httpx.HTTPError as exc:  # redirect loop, bad encoding, ...
                raise TelegramError(
                    f"request to Telegram failed ({type(exc).__name__})"
                ) from None
            try:
                body = response.json()
            except ValueError:
                body = None
            if not isinstance(body, Mapping):
                body = {}
            if response.status_code == 200 and body.get("ok") is True:
                return body.get("result")
            description = self.redact(
                str(body.get("description") or f"HTTP {response.status_code}")
            )
            status = response.status_code
            parameters = body.get("parameters")
            retry_after = (
                parameters.get("retry_after")
                if isinstance(parameters, Mapping)
                else None
            )
            if status == 429 or status >= 500:
                if attempt >= retries:
                    raise TelegramError(description, status=status, retryable=True)
                if isinstance(retry_after, int | float) and math.isfinite(retry_after):
                    delay = min(MAX_RETRY_AFTER_SECONDS, max(0.0, float(retry_after)))
                else:
                    delay = min(MAX_BACKOFF_SECONDS, 2.0 ** (attempt + 1))
                logger.info(
                    "Telegram %s answered %d (%s): retry in %.0f s",
                    method,
                    status,
                    description,
                    delay,
                )
                attempt += 1
                await self._sleep(delay)
                continue
            raise TelegramError(description, status=status)

    async def get_me(self, *, max_retries: int | None = None) -> dict[str, Any]:
        result = await self.call("getMe", {}, max_retries=max_retries)
        return dict(result) if isinstance(result, Mapping) else {}

    async def send_message(self, chat_id: str, text: str) -> int | None:
        result = await self.call(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": _fit(text, MESSAGE_LIMIT),
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
            },
        )
        return _message_id(result)

    async def send_photo(
        self, chat_id: str, photo_url: str, caption: str
    ) -> int | None:
        result = await self.call(
            "sendPhoto",
            {
                "chat_id": chat_id,
                "photo": photo_url,
                "caption": _fit(caption, CAPTION_LIMIT),
                "parse_mode": "HTML",
            },
        )
        return _message_id(result)

    async def send_offer(
        self, chat_id: str, text: str, *, photo_url: str | None
    ) -> int | None:
        """The photo with ``text`` as caption, or the text alone."""
        if photo_url and len(text) <= CAPTION_LIMIT:
            try:
                return await self.send_photo(chat_id, photo_url, text)
            except TelegramError as exc:
                if not any(
                    marker in exc.description.lower() for marker in _PHOTO_ERRORS
                ):
                    raise
                logger.info("Telegram refused the photo (%s): sending text only", exc)
        return await self.send_message(chat_id, text)


def _fit(text: str, limit: int) -> str:
    """``text`` when it fits; HTML is never cut (Telegram would refuse it)."""
    if len(text) > limit:
        raise TelegramError(f"message longer than {limit} characters")
    return text


def _message_id(result: Any) -> int | None:
    if isinstance(result, Mapping) and isinstance(result.get("message_id"), int):
        return int(result["message_id"])
    return None


# ---------------------------------------------------------------------------
# Messages (Italian, HTML)
# ---------------------------------------------------------------------------
def _e(value: Any) -> str:
    return html.escape(str(value), quote=False)


def format_price(value: Any, currency: str | None = "EUR") -> str:
    """``1234.5`` -> ``1.234,50 €`` (Italian format)."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return "—"
    text = f"{float(value):,.2f}".replace(",", "\x00").replace(".", ",")
    text = text.replace("\x00", ".")
    symbol = "€" if (currency or "EUR").upper() == "EUR" else (currency or "")
    return f"{text} {symbol}".strip()


def _shorten(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def offer_message(
    offer: Mapping[str, Any],
    *,
    kind: str = "new",
    old_price: float | None = None,
) -> str:
    """The text of a "new offer" or "price drop" message (fits a caption).

    Every field is shortened before it is escaped, and optional lines are
    dropped whole until the message fits: the HTML is never cut.
    """
    currency = offer.get("currency")
    price = offer.get("price")
    original = offer.get("original_price")
    header = (
        "📉 <b>Prezzo ribassato</b>"
        if kind == "price_drop"
        else "🎉 <b>Nuova offerta</b>"
    )
    title = f"<b>{_e(_shorten(str(offer.get('title') or '?'), 120))}</b>"
    description = _shorten(offer.get("description"), 160)
    name_line = f"{title} — {_e(description)}" if description else title
    price_line = f"💶 <b>{_e(format_price(price, currency))}</b>"
    if kind == "price_drop" and old_price is not None:
        price_line += f" (prima {_e(format_price(old_price, currency))})"
    if (
        isinstance(original, int | float)
        and isinstance(price, int | float)
        and original > price > 0
    ):
        percent = round((1 - price / original) * 100)
        price_line += f" · <s>{_e(format_price(original, currency))}</s> −{percent}%"
    store = _shorten(str(offer.get("store_name") or offer.get("store_id") or ""), 80)
    details = [
        _shorten(offer.get("reason"), 80),
        CONDITIONS.get(str(offer.get("condition") or "")),
        "In scatola" if offer.get("in_box") else None,
    ]
    details_text = " · ".join(str(item) for item in details if item)
    info = _shorten(offer.get("additional_info"), 200)
    watches = offer.get("watches") or []
    queries = sorted({str(w.get("query")) for w in watches if w.get("query")})
    url = offer.get("url")
    link = (
        f'<a href="{html.escape(str(url), quote=True)}">Apri l\'offerta su IKEA</a>'
        if url and len(str(url)) <= 512
        else None
    )
    # (line, optional): the optional ones go first when the text is too long.
    lines: list[tuple[str | None, int]] = [
        (header, 0),
        (name_line, 0),
        (price_line, 0),
        (f"🏪 {_e(store)}" if store else None, 0),
        (f"🏷️ {_e(details_text)}" if details_text else None, 2),
        (f"ℹ️ {_e(info)}" if info else None, 3),
        (f"🔎 {_e(_shorten(', '.join(queries), 120))}" if queries else None, 4),
        (link, 1),
    ]
    present = [(line, rank) for line, rank in lines if line]
    for drop in (None, 4, 3, 2, 1):
        if drop is not None:
            present = [(line, rank) for line, rank in present if rank != drop]
        text = "\n".join(line for line, _rank in present)
        if len(text) <= CAPTION_LIMIT:
            return text
    return header  # unreachable with the limits above


def summary_message(offers: Sequence[Mapping[str, Any]], *, total: int) -> str:
    """One message for the offers beyond the per-scan message budget."""
    lines = [f"🛒 <b>Altre {total} nuove offerte</b>"]
    for offer in offers:
        price = _e(format_price(offer.get("price"), offer.get("currency")))
        store = offer.get("store_name") or offer.get("store_id") or ""
        title = _e(_shorten(str(offer.get("title") or "?"), 60))
        url = offer.get("url")
        label = f"{title} — {price} — {_e(store)}"
        if url:
            label = f'<a href="{html.escape(str(url), quote=True)}">{label}</a>'
        candidate = "\n".join([*lines, f"• {label}"])
        if len(candidate) > MESSAGE_LIMIT - 80:
            lines.append("…")
            break
        lines.append(f"• {label}")
    lines.append("Le trovi tutte nella console, sezione Offerte.")
    return "\n".join(lines)


def test_message(version: str) -> str:
    return (
        "✅ <b>Messaggio di prova</b>\n"
        f"IKEA Scraper {_e(version)} può scrivere in questa chat: qui arriveranno"
        " le nuove offerte dei prodotti monitorati."
    )
