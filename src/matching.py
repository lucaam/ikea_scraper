"""Which IKEA offers match a watched product.

IKEA's search is fuzzy (it also looks at descriptions: "tavolo" returns
table lamps), so every result is checked against the watch's own criteria:

* ``exact``: the product name equals the query (``BILLY`` matches the
  ``BILLY`` bookcase, not ``BILLY / OXBERG``): the old app's behaviour;
* ``words``: every word of the query starts a word of the name or the
  description (``divano letto`` matches "divano letto a 3 posti");
* ``any``: every result of IKEA's search.

and, for every mode, the maximum price when the watch has one. Text is
compared case-insensitively and without accents (``tvarfot`` matches
``TVÄRFOT``).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from .db import PRICE_EPSILON, MatchMode

_SEPARATORS = re.compile(r"[\W_]+", re.UNICODE)


def normalize(text: Any) -> str:
    """Lower case, no accents, words separated by single spaces."""
    decomposed = unicodedata.normalize("NFKD", str(text or "")).casefold()
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(part for part in _SEPARATORS.split(plain) if part)


def words(text: Any) -> list[str]:
    return normalize(text).split()


def within_price(max_price: float | None, price: Any) -> bool:
    if max_price is None:
        return True
    if not isinstance(price, int | float) or isinstance(price, bool):
        return False
    return float(price) <= float(max_price) + PRICE_EPSILON


def matches(watch: Mapping[str, Any], offer: Mapping[str, Any]) -> bool:
    """True when ``offer`` (a parsed IKEA offer) satisfies ``watch``."""
    if not within_price(watch.get("max_price"), offer.get("price")):
        return False
    mode = watch.get("match_mode") or MatchMode.WORDS
    if mode == MatchMode.ANY:
        return True
    query = words(watch.get("query"))
    if not query:
        return False
    if mode == MatchMode.EXACT:
        return words(offer.get("title")) == query
    haystack = words(f"{offer.get('title') or ''} {offer.get('description') or ''}")
    return all(any(word.startswith(term) for word in haystack) for term in query)
