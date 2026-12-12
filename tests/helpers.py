"""Fakes shared by the scanner tests: IKEA and Telegram behind httpx.MockTransport."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from src.ikea import IkeaClient
from src.telegram import TelegramClient

OFFERS_URL = "https://ikea.test/offers"
STORES_URL = "https://ikea.test/stores.json"

STORES = [
    {
        "id": "456",
        "name": "IKEA Torino - Collegno",
        "displayName": "Torino - Collegno",
        "address": {"city": "Collegno"},
        "buClassification": {"code": "STORE"},
        "hideStore": False,
    },
    {
        "id": "233",
        "name": "IKEA Milano - Carugate",
        "address": {"city": "Carugate"},
        "buClassification": {"code": "STORE"},
    },
    {
        "id": "704",
        "name": "IKEA Cagliari - Elmas",
        "address": {"city": "Cagliari"},
        "buClassification": {"code": "SMALL"},
    },
]


def raw_offer(
    ikea_id: int | str,
    store: str,
    title: str,
    *,
    description: str = "",
    price: float | None = 10.0,
    original: float | None = 20.0,
    **extra: Any,
) -> dict[str, Any]:
    """An item as the offers API returns it."""
    item = {
        "id": int(ikea_id) if str(ikea_id).isdigit() else ikea_id,
        "sekundId": str(ikea_id),
        "title": title,
        "description": description,
        "price": price,
        "articlesPrice": original,
        "currency": "EUR",
        "heroImage": f"https://www.ikea.com/it/it/images/products/{title.lower()}__{ikea_id}_s5.jpg",
        "media": [],
        "productCondition": {"code": "AS_NEW"},
        "isInBox": False,
        "reasonDiscount": "Reso cliente",
        "reasonForDiscount": "CUSTOMER_RETURN",
        "additionalInfo": None,
        "unitId": store,
        "url": f"https://www.ikea.com/it/it/second-hand/buy-from-ikea/#/x/{ikea_id}",
    }
    item.update(extra)
    return item


class FakeIkea:
    """A catalogue of raw offers served like the real API (search, stores, pages)."""

    def __init__(self, offers: Iterable[Mapping[str, Any]] = (), page_size: int = 64):
        self.offers: list[dict[str, Any]] = [dict(o) for o in offers]
        self.stores = list(STORES)
        self.page_size = page_size
        self.requests: list[httpx.Request] = []
        # Responses forced for the next requests: (status, body or None, headers)
        self.queue: list[tuple[int, Any, dict[str, str]]] = []
        self.search_errors: dict[str, int] = {}  # query -> HTTP status
        self.search_filter: Callable[[str, dict[str, Any]], bool] | None = None

    def matches_search(self, query: str, offer: Mapping[str, Any]) -> bool:
        if self.search_filter is not None:
            return self.search_filter(query, dict(offer))
        text = f"{offer.get('title', '')} {offer.get('description', '')}".lower()
        return all(word in text for word in query.lower().split())

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.queue:
            status, body, headers = self.queue.pop(0)
            content = json.dumps(body).encode() if body is not None else b"oops"
            return httpx.Response(status, content=content, headers=headers)
        url = urlsplit(str(request.url))
        if url.path.endswith("stores.json"):
            return httpx.Response(200, json=self.stores)
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        query = params.get("search", "")
        if query in self.search_errors:
            return httpx.Response(self.search_errors[query], json={"error": "boom"})
        stores = set(params.get("stores", "").split(","))
        size = int(params.get("size", self.page_size))
        page = int(params.get("page", 0))
        found = [
            o
            for o in self.offers
            if str(o.get("unitId")) in stores and self.matches_search(query, o)
        ]
        chunk = found[page * size : (page + 1) * size]
        pages = max(1, -(-len(found) // size))
        return httpx.Response(
            200,
            json={
                "content": chunk,
                "totalElements": len(found),
                "totalPages": pages,
                "number": page,
                "last": page + 1 >= pages,
            },
        )

    def client(self, **kwargs: Any) -> IkeaClient:
        async def no_sleep(_seconds: float) -> None:
            return None

        options: dict[str, Any] = {
            "offers_url": OFFERS_URL,
            "stores_url": STORES_URL,
            "transport": httpx.MockTransport(self.handler),
            "request_delay": 0,
            "max_retries": 2,
            "sleep": no_sleep,
        }
        options.update(kwargs)
        return IkeaClient(**options)


class FakeTelegram:
    """Records Bot API calls; ``failures`` maps a chat id to an error answer."""

    TOKEN = "123456:TEST-token-abcdefghijklmnop"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.failures: dict[str, tuple[int, str]] = {}
        self.photo_error: str | None = None
        self.queue: list[tuple[int, dict[str, Any]]] = []
        self._next_id = 100

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content or b"{}")
        self.calls.append((method, payload))
        if self.queue:
            status, body = self.queue.pop(0)
            return httpx.Response(status, json=body)
        if method == "getMe":
            return httpx.Response(
                200, json={"ok": True, "result": {"username": "iks_bot"}}
            )
        chat = str(payload.get("chat_id"))
        if chat in self.failures:
            status, description = self.failures[chat]
            return httpx.Response(
                status,
                json={"ok": False, "error_code": status, "description": description},
            )
        if method == "sendPhoto" and self.photo_error:
            return httpx.Response(
                400,
                json={"ok": False, "error_code": 400, "description": self.photo_error},
            )
        self._next_id += 1
        return httpx.Response(
            200, json={"ok": True, "result": {"message_id": self._next_id}}
        )

    def sent(self, method: str | None = None) -> list[dict[str, Any]]:
        return [p for m, p in self.calls if method is None or m == method]

    def client(self, **kwargs: Any) -> TelegramClient:
        async def no_sleep(_seconds: float) -> None:
            return None

        options: dict[str, Any] = {
            "api_base": "https://telegram.test",
            "transport": httpx.MockTransport(self.handler),
            "max_retries": 2,
            "sleep": no_sleep,
        }
        options.update(kwargs)
        return TelegramClient(self.TOKEN, **options)
