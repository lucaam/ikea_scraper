from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from src import ikea
from src.ikea import IkeaError
from tests.helpers import FakeIkea, raw_offer


def run(coro):
    return asyncio.run(coro)


def params(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(str(request.url)).query).items()}


def test_parse_offer_maps_every_field():
    raw = raw_offer(
        885521255,
        "456",
        "GLITTRAN",
        description="miscelatore",
        price=54.0,
        original=139.0,
        additionalInfo="imballo danneggiato",
        isInBox=True,
    )
    offer = ikea.parse_offer(raw)
    assert offer == {
        "ikea_id": "885521255",
        "store_id": "456",
        "title": "GLITTRAN",
        "description": "miscelatore",
        "price": 54.0,
        "original_price": 139.0,
        "currency": "EUR",
        "condition": "AS_NEW",
        "reason_code": "CUSTOMER_RETURN",
        "reason": "Reso cliente",
        "additional_info": "imballo danneggiato",
        "in_box": True,
        "image_url": raw["heroImage"],
        "url": raw["url"],
    }


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {"title": "X"},
        {"id": 1, "title": "X"},
        {"unitId": "456", "title": "X"},
    ],
)
def test_parse_offer_skips_items_without_ids(raw):
    assert ikea.parse_offer(raw) is None


def test_parse_offer_is_defensive_about_types_and_urls():
    raw = raw_offer(
        1,
        "456",
        "X",
        price="12,5",
        original=True,
        heroImage="javascript:alert(1)",
        url="https://evil.example/x",
        productCondition="GOOD",
        isInBox="yes",
        media=[
            {"url": "https://www.ikea.com/b.jpg", "displayOrder": 2},
            {"url": "http://www.ikea.com/a.jpg", "displayOrder": 1},
        ],
    )
    offer = ikea.parse_offer(raw)
    assert offer["price"] == 12.5
    assert offer["original_price"] is None
    assert offer["condition"] is None
    assert offer["in_box"] is None
    assert offer["url"] is None
    assert offer["image_url"] == "https://www.ikea.com/b.jpg"


def test_parse_store():
    store = ikea.parse_store(
        {
            "id": "456",
            "name": "IKEA Torino - Collegno",
            "displayName": "Torino - Collegno",
            "address": {"city": "Collegno"},
            "buClassification": {"code": "STORE"},
        }
    )
    assert store == {
        "id": "456",
        "name": "IKEA Torino - Collegno",
        "city": "Collegno",
        "kind": "STORE",
    }
    assert ikea.parse_store({"id": "1", "name": "Hidden", "hideStore": True}) is None
    assert ikea.parse_store({"name": "No id"}) is None


def test_search_covers_several_stores_in_one_request():
    fake = FakeIkea(
        [
            raw_offer(1, "456", "BILLY"),
            raw_offer(2, "233", "BILLY"),
            raw_offer(3, "704", "BILLY"),
            raw_offer(4, "456", "LACK"),
        ]
    )

    async def go():
        async with fake.client() as client:
            return await client.search("billy", ["456", "233"])

    result = run(go())
    assert [o["ikea_id"] for o in result.items] == ["1", "2"]
    assert result.requests == 1 and result.pages == 1 and not result.truncated
    assert params(fake.requests[0]) == {
        "size": "64",
        "stores": "456,233",
        "search": "billy",
        "page": "0",
    }


def test_search_reads_every_page_and_drops_duplicates_and_foreign_stores():
    offers = [raw_offer(i, "456", "BILLY") for i in range(1, 6)]
    fake = FakeIkea(offers + [raw_offer(3, "456", "BILLY")], page_size=2)
    fake.offers.append(raw_offer(99, "999", "BILLY"))
    fake.search_filter = lambda q, o: True

    async def go():
        async with fake.client(page_size=2) as client:
            return await client.search("billy", ["456"])

    result = run(go())
    assert [o["ikea_id"] for o in result.items] == ["1", "2", "3", "4", "5"]
    assert result.pages == 3 and result.requests == 3


def test_search_stops_at_the_page_cap():
    fake = FakeIkea([raw_offer(i, "456", "BILLY") for i in range(1, 10)], page_size=2)

    async def go():
        async with fake.client(page_size=2, max_pages=2) as client:
            return await client.search("billy", ["456"])

    result = run(go())
    assert result.truncated and result.pages == 2 and len(result.items) == 4
    assert result.total == 9


def test_search_without_stores_makes_no_request():
    fake = FakeIkea()

    async def go():
        async with fake.client() as client:
            return await client.search("billy", [])

    assert run(go()).items == [] and fake.requests == []


def test_retries_on_429_honouring_retry_after():
    fake = FakeIkea([raw_offer(1, "456", "BILLY")])
    fake.queue = [(429, {"x": 1}, {"Retry-After": "7"}), (503, {"x": 1}, {})]
    waits: list[float] = []

    async def sleep(seconds):
        waits.append(seconds)

    async def go():
        async with fake.client(sleep=sleep, max_retries=3) as client:
            return await client.search("billy", ["456"])

    result = run(go())
    assert len(result.items) == 1 and result.requests == 3
    assert waits == [7.0, 4.0]


def test_gives_up_after_the_retries():
    fake = FakeIkea()
    fake.queue = [(503, {}, {})] * 3

    async def go():
        async with fake.client(max_retries=2) as client:
            await client.search("billy", ["456"])

    with pytest.raises(IkeaError) as info:
        run(go())
    assert info.value.status == 503 and info.value.retryable


def test_client_errors_are_not_retried():
    fake = FakeIkea()
    fake.queue = [(400, "Size must be less than or equal to 64", {})]

    async def go():
        async with fake.client() as client:
            await client.search("billy", ["456"])

    with pytest.raises(IkeaError, match="HTTP 400"):
        run(go())
    assert len(fake.requests) == 1


def test_network_errors_are_retried_then_reported():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ConnectError("refused", request=request)

    async def no_sleep(_):
        return None

    async def go():
        async with ikea.IkeaClient(
            offers_url="https://ikea.test/o",
            transport=httpx.MockTransport(handler),
            request_delay=0,
            max_retries=1,
            sleep=no_sleep,
        ) as client:
            await client.search("billy", ["456"])

    with pytest.raises(IkeaError, match="unreachable"):
        run(go())
    assert len(calls) == 2


def test_invalid_json_and_unexpected_shapes_raise():
    fake = FakeIkea()
    fake.queue = [(200, None, {})]

    async def go():
        async with fake.client() as client:
            await client.search("billy", ["456"])

    with pytest.raises(IkeaError, match="not JSON"):
        run(go())
    fake.queue = [(200, {"no": "content"}, {})]
    with pytest.raises(IkeaError, match="content"):
        run(go())


def test_requests_are_paced():
    fake = FakeIkea([raw_offer(i, "456", "BILLY") for i in range(4)], page_size=2)
    fake.search_filter = lambda q, o: True
    waits: list[float] = []
    now = [100.0]

    async def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    async def go():
        async with fake.client(
            page_size=2, request_delay=1.5, sleep=sleep, clock=lambda: now[0]
        ) as client:
            await client.search("billy", ["456"])

    run(go())
    assert waits == [1.5]


def test_stores_sorted_and_parsed():
    fake = FakeIkea()

    async def go():
        async with fake.client() as client:
            return await client.stores()

    stores = run(go())
    assert [s["id"] for s in stores] == ["704", "233", "456"]


def test_empty_store_list_is_an_error():
    fake = FakeIkea()
    fake.stores = []

    async def go():
        async with fake.client() as client:
            return await client.stores()

    with pytest.raises(IkeaError, match="empty"):
        run(go())


def test_retry_after_parsing():
    assert (
        ikea._retry_after(httpx.Response(429, headers={"Retry-After": "500"})) == 120.0
    )
    assert (
        ikea._retry_after(httpx.Response(429, headers={"Retry-After": "soon"})) is None
    )
    assert ikea._retry_after(httpx.Response(429)) is None


def test_long_store_lists_are_searched_in_groups(monkeypatch):
    monkeypatch.setattr(ikea, "MAX_STORES_PER_SEARCH", 2)
    fake = FakeIkea(
        [
            raw_offer(1, "456", "BILLY"),
            raw_offer(2, "233", "BILLY"),
            raw_offer(3, "704", "BILLY"),
        ]
    )

    async def go():
        async with fake.client() as client:
            return await client.search("billy", ["456", "233", "704", "456"])

    result = run(go())
    assert sorted(o["ikea_id"] for o in result.items) == ["1", "2", "3"]
    assert [params(r)["stores"] for r in fake.requests] == ["456,233", "704"]
    assert result.total == 3 and not result.truncated


def test_other_httpx_errors_become_ikea_errors():
    def handler(request):
        raise httpx.TooManyRedirects("loop", request=request)

    async def go():
        async with ikea.IkeaClient(
            stores_url="https://ikea.test/s",
            transport=httpx.MockTransport(handler),
            request_delay=0,
        ) as client:
            await client.stores()

    with pytest.raises(IkeaError, match="TooManyRedirects"):
        run(go())
