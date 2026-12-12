from __future__ import annotations

import pytest

from src import matching


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("TVÄRFOT", "tvarfot"),
        ("  BILLY / OXBERG ", "billy oxberg"),
        ("divano-letto, 3 posti", "divano letto 3 posti"),
        ("Ærlig_fødder", "ærlig fødder"),
        (None, ""),
        (123, "123"),
    ],
)
def test_normalize(text, expected):
    assert matching.normalize(text) == expected


def offer(title, description="", price=10.0):
    return {"title": title, "description": description, "price": price}


def test_exact_matches_the_name_only():
    watch = {"query": "billy", "match_mode": "exact"}
    assert matching.matches(watch, offer("BILLY", "libreria"))
    assert not matching.matches(watch, offer("BILLY / OXBERG"))
    assert not matching.matches(watch, offer("LACK", "per billy"))


def test_exact_ignores_accents_and_case():
    assert matching.matches(
        {"query": "tvarfot", "match_mode": "exact"}, offer("TVÄRFOT")
    )


def test_words_needs_every_word_as_a_word_prefix():
    watch = {"query": "divano letto", "match_mode": "words"}
    assert matching.matches(watch, offer("FRIHETEN", "divano letto angolare a 3 posti"))
    assert not matching.matches(watch, offer("FRIHETEN", "divano angolare"))
    # prefixes of words, not substrings in the middle of a word
    assert matching.matches(
        {"query": "libr", "match_mode": "words"}, offer("BILLY", "libreria")
    )
    assert not matching.matches(
        {"query": "reria", "match_mode": "words"}, offer("BILLY", "libreria")
    )


def test_any_accepts_every_result_but_keeps_the_price_limit():
    watch = {"query": "x", "match_mode": "any", "max_price": 20}
    assert matching.matches(watch, offer("WHATEVER", price=20.0))
    assert not matching.matches(watch, offer("WHATEVER", price=20.5))
    assert not matching.matches(watch, offer("WHATEVER", price=None))


def test_default_mode_is_words_and_empty_query_never_matches():
    assert matching.matches({"query": "billy"}, offer("BILLY", "libreria"))
    assert not matching.matches({"query": " - ", "match_mode": "words"}, offer("BILLY"))


def test_within_price():
    assert matching.within_price(None, None)
    assert matching.within_price(10, 10.004)
    assert not matching.within_price(10, 10.01)
    assert not matching.within_price(10, True)
