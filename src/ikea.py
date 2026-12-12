"""Client of IKEA's public second-hand ("Circular" / "As-is") offers API.

Two endpoints, both public and unauthenticated:

* offers: ``GET {offers_url}?size=64&stores=456,233&search=billy&page=0``,
  paginated (Spring ``content`` / ``totalPages``), at most 64 per page; one
  request covers several stores (each offer has its ``unitId``);
* stores: the store list of the IKEA site (``stores-suggested-detailed.json``).

Requests are paced (:data:`config.IKEA_REQUEST_DELAY_SECONDS` between two
requests) and retried on network errors, HTTP 429 and 5xx with an
exponential backoff that honours ``Retry-After``. Every other failure raises
:class:`IkeaError`. Responses are parsed defensively: a field with an
unexpected type becomes ``None``, an offer without an id is skipped, and only
``https://www.ikea.com/`` links and images are kept.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any, Self

import httpx

from . import config, metrics

logger = logging.getLogger(__name__)

IKEA_ORIGIN = "https://www.ikea.com/"
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_BACKOFF_SECONDS = 60.0
MAX_RETRY_AFTER_SECONDS = 120.0
# Stores per request (a country has a few dozen; longer lists are split).
MAX_STORES_PER_SEARCH = 50
MAX_RESPONSE_BYTES = 10 * 1024 * 1024


class IkeaError(Exception):
    """A request to IKEA failed (after the retries)."""

    def __init__(
        self, message: str, *, status: int | None = None, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable


@dataclass
class SearchResult:
    """Every offer of one search (all its pages, up to the page cap)."""

    items: list[dict[str, Any]] = field(default_factory=list)
    total: int | None = None  # what IKEA says the search has
    pages: int = 0
    requests: int = 0  # HTTP requests, retries included
    truncated: bool = False  # more pages than IKEA_MAX_PAGES
    http_status: int | None = None


def _text(value: Any) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return value.strip() or None
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float) and math.isfinite(value):
        return float(value)
    if isinstance(value, str):
        try:
            number = float(value.replace(",", "."))
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def ikea_url(value: Any) -> str | None:
    """``value`` when it is an https://www.ikea.com/ URL (no credentials)."""
    text = _text(value)
    if not text or not text.startswith(IKEA_ORIGIN) or len(text) > 2048:
        return None
    if any(ch.isspace() for ch in text):
        return None
    return text


def _image(raw: Mapping[str, Any]) -> str | None:
    hero = ikea_url(raw.get("heroImage"))
    if hero:
        return hero
    media = raw.get("media")
    if isinstance(media, list):
        ordered = sorted(
            (item for item in media if isinstance(item, Mapping)),
            key=lambda item: _number(item.get("displayOrder")) or 0,
        )
        for item in ordered:
            url = ikea_url(item.get("url"))
            if url:
                return url
    return None


def parse_offer(raw: Any) -> dict[str, Any] | None:
    """One item of the offers API -> the offer dict stored by src.db."""
    if not isinstance(raw, Mapping):
        return None
    ikea_id = _text(raw.get("id")) or _text(raw.get("sekundId"))
    store_id = _text(raw.get("unitId"))
    if not ikea_id or not store_id:
        return None
    condition = raw.get("productCondition")
    return {
        "ikea_id": ikea_id,
        "store_id": store_id,
        "title": _text(raw.get("title")) or "?",
        "description": _text(raw.get("description")),
        "price": _number(raw.get("price")),
        "original_price": _number(raw.get("articlesPrice")),
        "currency": _text(raw.get("currency")),
        "condition": (
            _text(condition.get("code")) if isinstance(condition, Mapping) else None
        ),
        "reason_code": _text(raw.get("reasonForDiscount")),
        "reason": _text(raw.get("reasonDiscount")),
        "additional_info": _text(raw.get("additionalInfo")),
        "in_box": raw.get("isInBox") if isinstance(raw.get("isInBox"), bool) else None,
        "image_url": _image(raw),
        "url": ikea_url(raw.get("url")),
    }


def parse_store(raw: Any) -> dict[str, Any] | None:
    """One entry of the store list -> ``{id, name, city, kind}``."""
    if not isinstance(raw, Mapping):
        return None
    store_id = _text(raw.get("id"))
    name = (
        _text(raw.get("name"))
        or _text(raw.get("displayNameAlternate"))
        or _text(raw.get("displayName"))
    )
    if not store_id or not name or len(store_id) > 16:
        return None
    if raw.get("hideStore") is True:
        return None
    address = raw.get("address")
    classification = raw.get("buClassification")
    return {
        "id": store_id,
        "name": name,
        "city": _text(address.get("city")) if isinstance(address, Mapping) else None,
        "kind": (
            _text(classification.get("code"))
            if isinstance(classification, Mapping)
            else None
        ),
    }


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after")
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(raw).timestamp() - time.time()
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    if not math.isfinite(seconds):
        return None
    return min(max(0.0, seconds), MAX_RETRY_AFTER_SECONDS)


Sleep = Callable[[float], Awaitable[None]]


class IkeaClient:
    """Async client; use as ``async with IkeaClient() as ikea: ...``.

    ``transport`` (tests) replaces the network; ``sleep`` and ``clock``
    replace the pacing and backoff waits.
    """

    def __init__(
        self,
        *,
        offers_url: str | None = None,
        stores_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        request_delay: float | None = None,
        page_size: int | None = None,
        max_pages: int | None = None,
        user_agent: str | None = None,
        proxy: str | None = None,
        sleep: Sleep = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.offers_url = offers_url or config.offers_url()
        self.stores_url = stores_url or config.stores_url()
        self.max_retries = (
            config.IKEA_MAX_RETRIES if max_retries is None else max(0, max_retries)
        )
        self.request_delay = (
            config.IKEA_REQUEST_DELAY_SECONDS
            if request_delay is None
            else max(0.0, request_delay)
        )
        self.page_size = min(64, max(1, page_size or config.IKEA_PAGE_SIZE))
        self.max_pages = max(1, max_pages or config.IKEA_MAX_PAGES)
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(timeout or config.IKEA_TIMEOUT_SECONDS),
            headers={
                "User-Agent": user_agent or config.IKEA_USER_AGENT,
                "Accept": "application/json",
                "Accept-Language": f"{config.IKEA_LANGUAGE}-{config.IKEA_COUNTRY.upper()}",
            },
            proxy=(proxy if proxy is not None else config.IKEA_PROXY) or None,
            follow_redirects=True,
            trust_env=False,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- requests -----------------------------------------------------------
    async def _pace(self) -> None:
        if self._last_request is not None and self.request_delay > 0:
            wait = self._last_request + self.request_delay - self._clock()
            if wait > 0:
                await self._sleep(wait)
        self._last_request = self._clock()

    async def _get_json(
        self, url: str, params: Mapping[str, Any] | None, *, endpoint: str
    ) -> tuple[Any, int, int]:
        """GET ``url`` as JSON with pacing and retries: (body, status, requests)."""
        attempt = 0
        requests = 0
        async with self._lock:
            while True:
                await self._pace()
                requests += 1
                started = time.perf_counter()
                try:
                    response = await self._client.get(url, params=params)
                except httpx.TransportError as exc:
                    metrics.observe_ikea_request(endpoint, "network_error", started)
                    reason = (
                        f"{type(exc).__name__}: {exc}"
                        if str(exc)
                        else type(exc).__name__
                    )
                    if attempt >= self.max_retries:
                        raise IkeaError(
                            f"IKEA is unreachable ({reason})", retryable=True
                        ) from exc
                    delay = min(MAX_BACKOFF_SECONDS, 2.0**attempt)
                    logger.info(
                        "IKEA %s request failed (%s): retry in %.0f s",
                        endpoint,
                        reason,
                        delay,
                    )
                    attempt += 1
                    await self._sleep(delay)
                    continue
                except httpx.HTTPError as exc:  # redirect loop, bad encoding, ...
                    metrics.observe_ikea_request(endpoint, "request_error", started)
                    raise IkeaError(
                        f"request to IKEA failed ({type(exc).__name__})"
                    ) from exc
                status = response.status_code
                if status in RETRYABLE_STATUSES:
                    metrics.observe_ikea_request(endpoint, f"http_{status}", started)
                    if attempt >= self.max_retries:
                        raise IkeaError(
                            f"IKEA answered HTTP {status}",
                            status=status,
                            retryable=True,
                        )
                    delay = _retry_after(response)
                    if delay is None:
                        delay = min(MAX_BACKOFF_SECONDS, 2.0 ** (attempt + 1))
                    logger.info(
                        "IKEA %s answered HTTP %d: retry in %.0f s",
                        endpoint,
                        status,
                        delay,
                    )
                    attempt += 1
                    await self._sleep(delay)
                    continue
                if status != 200:
                    metrics.observe_ikea_request(endpoint, f"http_{status}", started)
                    detail = response.text[:200].strip()
                    raise IkeaError(
                        f"IKEA answered HTTP {status}"
                        + (f": {detail}" if detail else ""),
                        status=status,
                    )
                if len(response.content) > MAX_RESPONSE_BYTES:
                    metrics.observe_ikea_request(endpoint, "too_large", started)
                    raise IkeaError("IKEA sent an oversized response", status=status)
                try:
                    body = response.json()
                except ValueError as exc:
                    metrics.observe_ikea_request(endpoint, "invalid_json", started)
                    raise IkeaError(
                        "IKEA sent a response that is not JSON", status=status
                    ) from exc
                metrics.observe_ikea_request(endpoint, "ok", started)
                return body, status, requests

    # -- API ----------------------------------------------------------------
    async def search(self, query: str, store_ids: Sequence[str]) -> SearchResult:
        """Every offer IKEA returns for ``query`` in ``store_ids``.

        Long store lists are searched in groups of
        :data:`MAX_STORES_PER_SEARCH`; the result is truncated when any group
        had more pages than the cap.
        """
        stores = list(dict.fromkeys(str(s) for s in store_ids))
        result = SearchResult()
        seen: set[tuple[str, str]] = set()
        for start in range(0, len(stores), MAX_STORES_PER_SEARCH):
            group = stores[start : start + MAX_STORES_PER_SEARCH]
            await self._search_group(query, group, result, seen)
        return result

    async def _search_group(
        self,
        query: str,
        stores: list[str],
        result: SearchResult,
        seen: set[tuple[str, str]],
    ) -> None:
        allowed = set(stores)
        page = 0
        while True:
            params = {
                "size": self.page_size,
                "stores": ",".join(stores),
                "search": query,
                "page": page,
            }
            body, status, requests = await self._get_json(
                self.offers_url, params, endpoint="offers"
            )
            result.requests += requests
            result.http_status = status
            if not isinstance(body, Mapping) or not isinstance(
                body.get("content"), list
            ):
                raise IkeaError(
                    "unexpected offers response (no 'content' list)", status=status
                )
            result.pages += 1
            for raw in body["content"]:
                offer = parse_offer(raw)
                if offer is None or offer["store_id"] not in allowed:
                    continue
                key = (offer["store_id"], offer["ikea_id"])
                if key in seen:
                    continue
                seen.add(key)
                result.items.append(offer)
            total = _number(body.get("totalElements"))
            if total is not None and page == 0:
                result.total = (result.total or 0) + int(total)
            total_pages = _number(body.get("totalPages"))
            last = body.get("last") is True or not body["content"]
            if total_pages is not None:
                last = last or page + 1 >= int(total_pages)
            if last:
                return
            page += 1
            if page >= self.max_pages:
                result.truncated = True
                logger.warning(
                    "Search %r has more than %d pages: only the first %d were read",
                    query,
                    self.max_pages,
                    self.max_pages,
                )
                return

    async def stores(self) -> list[dict[str, Any]]:
        """The store list of the configured IKEA site, sorted by name."""
        body, status, _requests = await self._get_json(
            self.stores_url, None, endpoint="stores"
        )
        if not isinstance(body, list):
            raise IkeaError("unexpected store list (not a JSON array)", status=status)
        stores: dict[str, dict[str, Any]] = {}
        for raw in body:
            store = parse_store(raw)
            if store is not None:
                stores[store["id"]] = store
        if not stores:
            raise IkeaError("the store list is empty", status=status)
        return sorted(stores.values(), key=lambda store: store["name"].casefold())
