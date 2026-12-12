from __future__ import annotations

import asyncio
import logging

import pytest

from src import log, telegram
from src.telegram import TelegramError
from tests.helpers import FakeTelegram


def run(coro):
    return asyncio.run(coro)


OFFER = {
    "id": 1,
    "title": "BILLY",
    "description": "libreria <bianco> & co_",
    "price": 29.0,
    "original_price": 59.0,
    "currency": "EUR",
    "condition": "AS_NEW",
    "reason": "Esposizione",
    "in_box": True,
    "additional_info": "graffio *leggero*",
    "store_name": "IKEA Torino - Collegno",
    "url": "https://www.ikea.com/it/it/second-hand/buy-from-ikea/#/torino/1?a=1&b=2",
    "watches": [{"query": "billy"}, {"query": "libreria"}],
}


def test_offer_message_escapes_html_and_shows_everything():
    text = telegram.offer_message(OFFER)
    assert "<b>BILLY</b> — libreria &lt;bianco&gt; &amp; co_" in text
    assert "<b>29,00 €</b> · <s>59,00 €</s> −51%" in text
    assert "IKEA Torino - Collegno" in text
    assert "Esposizione · Come nuovo · In scatola" in text
    assert "graffio *leggero*" in text
    assert "billy, libreria" in text
    assert (
        'href="https://www.ikea.com/it/it/second-hand/buy-from-ikea/#/torino/1?a=1&amp;b=2"'
        in text
    )
    assert len(text) <= telegram.CAPTION_LIMIT


def test_price_drop_message_and_long_texts():
    text = telegram.offer_message(OFFER, kind="price_drop", old_price=39.0)
    assert text.startswith("📉 <b>Prezzo ribassato</b>")
    assert "(prima 39,00 €)" in text
    long = dict(OFFER, title="X" * 2000)
    assert len(telegram.offer_message(long)) <= telegram.CAPTION_LIMIT


def test_summary_message_fits_one_message():
    offers = [dict(OFFER, title=f"PRODOTTO {i}") for i in range(200)]
    text = telegram.summary_message(offers, total=200)
    assert text.startswith("🛒 <b>Altre 200 nuove offerte</b>")
    assert len(text) <= telegram.MESSAGE_LIMIT


def test_format_price():
    assert telegram.format_price(1234.5) == "1.234,50 €"
    assert telegram.format_price(3, "SEK") == "3,00 SEK"
    assert telegram.format_price(None) == "—"


def test_send_offer_uses_the_photo_and_html():
    fake = FakeTelegram()

    async def go():
        async with fake.client() as bot:
            return await bot.send_offer(
                "42", "<b>x</b>", photo_url="https://www.ikea.com/a.jpg"
            )

    assert run(go()) == 101
    method, payload = fake.calls[0]
    assert method == "sendPhoto"
    assert payload == {
        "chat_id": "42",
        "photo": "https://www.ikea.com/a.jpg",
        "caption": "<b>x</b>",
        "parse_mode": "HTML",
    }


def test_send_offer_falls_back_to_text_when_the_photo_is_refused():
    fake = FakeTelegram()
    fake.photo_error = "Bad Request: wrong file identifier/HTTP URL specified"

    async def go():
        async with fake.client() as bot:
            return await bot.send_offer(
                "42", "hello", photo_url="https://www.ikea.com/a.jpg"
            )

    assert run(go()) == 101
    assert [m for m, _ in fake.calls] == ["sendPhoto", "sendMessage"]


def test_other_errors_are_raised_without_fallback():
    fake = FakeTelegram()
    fake.failures["42"] = (403, "Forbidden: bot was blocked by the user")

    async def go():
        async with fake.client() as bot:
            await bot.send_offer("42", "hello", photo_url="https://www.ikea.com/a.jpg")

    with pytest.raises(TelegramError, match="blocked") as info:
        run(go())
    assert info.value.status == 403 and not info.value.retryable
    assert len(fake.calls) == 1


def test_flood_wait_is_honoured():
    fake = FakeTelegram()
    fake.queue = [
        (
            429,
            {
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 3},
            },
        )
    ]
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    async def go():
        async with fake.client(sleep=sleep) as bot:
            return await bot.send_message("42", "hi")

    assert run(go()) == 101
    assert waits == [3.0]


def test_the_token_never_appears_in_errors():
    fake = FakeTelegram()
    fake.queue = [(400, {"ok": False, "description": f"bad bot{FakeTelegram.TOKEN}"})]

    async def go():
        async with fake.client() as bot:
            await bot.send_message("42", "hi")

    with pytest.raises(TelegramError) as info:
        run(go())
    assert FakeTelegram.TOKEN not in str(info.value)


def test_log_filter_redacts_secrets(caplog):
    handler_filter = log.RedactingFilter([FakeTelegram.TOKEN])
    record = logging.LogRecord(
        "x",
        logging.INFO,
        __file__,
        1,
        "POST https://api.telegram.org/bot%s/sendMessage",
        (FakeTelegram.TOKEN,),
        None,
    )
    assert handler_filter.filter(record)
    assert FakeTelegram.TOKEN not in record.getMessage()
    assert "<redacted>" in record.getMessage()


def test_a_token_is_required():
    with pytest.raises(ValueError):
        telegram.TelegramClient("")


def test_long_fields_never_cut_the_html():
    offer = dict(
        OFFER,
        reason="R" * 2000,
        additional_info="I" * 2000,
        description="D" * 2000,
        title="T" * 2000,
        watches=[{"query": "q" * 90}, {"query": "w" * 90}],
    )
    text = telegram.offer_message(offer)
    assert len(text) <= telegram.CAPTION_LIMIT
    assert text.endswith("Apri l'offerta su IKEA</a>")
    assert text.count("<b>") == text.count("</b>")


def test_overlong_messages_are_refused_not_cut():
    fake = FakeTelegram()

    async def go():
        async with fake.client() as bot:
            await bot.send_message("42", "x" * (telegram.MESSAGE_LIMIT + 1))

    with pytest.raises(TelegramError, match="longer than"):
        run(go())
    assert fake.calls == []
