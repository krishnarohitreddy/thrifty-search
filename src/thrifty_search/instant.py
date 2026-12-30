"""
Live single-fact answers that web pages serve badly: the time in a place
(Open-Meteo geocoding), exchange rates (Frankfurter, ECB reference rates)
and latest software versions (endoflife.date). No API keys.

Each detector must account for the whole question; anything else goes to
the normal search.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from . import config
from . import live
from . import middleware as mw
from . import weather

logger = logging.getLogger(__name__)

FX_CACHE_KIND = "fx"
VERSION_CACHE_KIND = "ver"
CACHE_TTL_S = {FX_CACHE_KIND: 15 * 60, VERSION_CACHE_KIND: 3600}

Record = dict[str, str]


def _cached_json(kind: str, url: str) -> tuple[Any, bool]:
    hit = mw._cache_get(kind, url)
    if hit is not None:
        return hit, True
    response = httpx.get(url, headers=live.HEADERS, timeout=live.TIMEOUT_S,
                         follow_redirects=True)
    response.raise_for_status()
    data = response.json()
    try:
        mw._cache_put(kind, url, data)
    except OSError as e:
        logger.warning("cache write failed: %s", e)
    return data, False


# -------------------------------------------------------------------- time ---

_TIME_PATTERNS = tuple(re.compile(p) for p in (
    r"^(?:what is )?(?:the )?(?:(?:current|local|exact) )*time (?:is it )?"
    r"(?:right now |now )?in (?P<place>.+?)(?: right now| now| today)?$",
    r"^what time is it (?:right now |now )?in (?P<place>.+?)"
    r"(?: right now| now)?$",
    r"^(?P<place>.+?) (?:current |local )time(?: now| right now)?$",
))
# one country-level answer would be wrong for these
_MANY_ZONES = frozenset(
    "us usa america canada russia australia brazil mexico indonesia".split()
) | {"united states"}


def _time_in(question: str) -> tuple[list[Record], str, bool] | None:
    text = live.normalise(question)
    match = next(filter(None, (p.match(text) for p in _TIME_PATTERNS)), None)
    if match is None:
        return None
    asked = match["place"].removeprefix("the ").strip()
    if asked in _MANY_ZONES or re.search(r"\d", asked) or len(asked) > 40:
        return None
    place = weather.geocode(asked)
    if place is None or not place.get("timezone"):
        return None
    now = datetime.now(ZoneInfo(place["timezone"]))
    name = ", ".join(dict.fromkeys(
        p for p in (place.get("name"), place.get("admin1"),
                    place.get("country")) if p))
    offset = now.strftime("%z")
    record = {
        "title": f"Current time in {name}",
        "url": "https://open-meteo.com/en/docs/geocoding-api",
        "snippet": f"{now:%H:%M on %A %Y-%m-%d} in {name} "
                   f"({place['timezone']}, UTC{offset[:3]}:{offset[3:]}).",
        "key_facts": "Computed from this machine's clock; place lookup by "
                     "Open-Meteo.com (CC BY 4.0).",
        "sub_query": f"time in {name}",
    }
    return [record], "open-meteo", False


# ---------------------------------------------------------------- currency ---

_CURRENCY_NAMES = {
    "us dollar": "USD", "dollar": "USD", "euro": "EUR",
    "british pound": "GBP", "pound sterling": "GBP", "pound": "GBP",
    "japanese yen": "JPY", "yen": "JPY", "indian rupee": "INR",
    "rupee": "INR", "chinese yuan": "CNY", "yuan": "CNY", "renminbi": "CNY",
    "swiss franc": "CHF", "franc": "CHF", "canadian dollar": "CAD",
    "australian dollar": "AUD", "new zealand dollar": "NZD",
    "hong kong dollar": "HKD", "singapore dollar": "SGD",
    "swedish krona": "SEK", "norwegian krone": "NOK", "danish krone": "DKK",
    "mexican peso": "MXN", "brazilian real": "BRL", "south korean won": "KRW",
    "korean won": "KRW", "south african rand": "ZAR", "rand": "ZAR",
    "turkish lira": "TRY", "polish zloty": "PLN", "thai baht": "THB",
}
_CODES = frozenset(_CURRENCY_NAMES.values()) | {
    "CZK", "HUF", "IDR", "ILS", "ISK", "MYR", "PHP", "RON"}
_CURRENCY = "(?:{})".format("|".join(sorted(
    [f"{n}s?" for n in _CURRENCY_NAMES] + [c.lower() for c in _CODES],
    key=len, reverse=True)))
_AMOUNT = r"(?:(?P<amount>\d[\d,]*(?:\.\d+)?) )?"
_FX_PATTERN = re.compile(
    r"^(?:(?:what is|how much is|convert) )?(?:the )?"
    r"(?:(?:current |latest |today )?(?:exchange|conversion) rate "
    r"(?:of |for |from |between )?)?"
    rf"{_AMOUNT}(?P<base>{_CURRENCY}) (?:to|in|into|vs|and) (?:the )?"
    rf"(?P<quote>{_CURRENCY})"
    r"(?: (?:exchange|conversion))?(?: rate)?(?: today| now| right now)?$")
# "how many yen is 250 dollars": the wanted currency comes first
_FX_REVERSED = re.compile(
    rf"^how (?:many|much) (?P<quote>{_CURRENCY}) "
    r"(?:is|are|for|can i get for|do i get for) "
    rf"(?P<amount>\d[\d,]*(?:\.\d+)?) (?P<base>{_CURRENCY})"
    r"(?: today| now| right now)?$")


def _code(word: str) -> str:
    if word.upper() in _CODES:
        return word.upper()
    return _CURRENCY_NAMES.get(word) or _CURRENCY_NAMES[word.removesuffix("s")]


def _exchange(question: str) -> tuple[list[Record], str, bool] | None:
    text = live.normalise(question)
    match = _FX_PATTERN.match(text) or _FX_REVERSED.match(text)
    if match is None:
        return None
    base, quote = _code(match["base"]), _code(match["quote"])
    if base == quote:
        return None
    url = f"https://api.frankfurter.dev/v1/latest?base={base}&symbols={quote}"
    data, cached = _cached_json(FX_CACHE_KIND, url)
    rate = data["rates"][quote]
    amount = float((match["amount"] or "1").replace(",", ""))
    record = {
        "title": f"{base} to {quote} exchange rate",
        "url": url,
        "snippet": f"{amount:,.10g} {base} = {amount * rate:,.4f} {quote} "
                   f"(rate dated {data['date']}).",
        "key_facts": "European Central Bank reference rate via "
                     "Frankfurter; updated once per working day, so it is "
                     "not a live market or card rate.",
        "sub_query": f"exchange rate {base} {quote}",
    }
    return [record], "frankfurter", cached


# ----------------------------------------------------------------- version ---

# asked name -> (endoflife.date product, display name)
_PRODUCTS = {
    "python": ("python", "Python"), "node": ("nodejs", "Node.js"),
    "nodejs": ("nodejs", "Node.js"), "node.js": ("nodejs", "Node.js"),
    "go": ("go", "Go"), "golang": ("go", "Go"), "rust": ("rust", "Rust"),
    "ruby": ("ruby", "Ruby"), "php": ("php", "PHP"),
    "django": ("django", "Django"), "react": ("react", "React"),
    "angular": ("angular", "Angular"), "vue": ("vue", "Vue"),
    "ubuntu": ("ubuntu", "Ubuntu"), "debian": ("debian", "Debian"),
    "postgresql": ("postgresql", "PostgreSQL"),
    "postgres": ("postgresql", "PostgreSQL"), "mysql": ("mysql", "MySQL"),
    "kubernetes": ("kubernetes", "Kubernetes"),
}
_PRODUCT = "(?P<name>{})".format("|".join(
    sorted(map(re.escape, _PRODUCTS), key=len, reverse=True)))
_QUALIFIER = r"(?:(?:latest|current|newest|stable|lts) )+"
_VERSION_PATTERNS = tuple(re.compile(p) for p in (
    rf"^(?:what is )?(?:the )?{_QUALIFIER}(?:version|release) of {_PRODUCT}$",
    rf"^(?:what is )?(?:the )?{_QUALIFIER}{_PRODUCT} (?:version|release)"
    r"(?: today| now)?$",
    rf"^{_PRODUCT} {_QUALIFIER}(?:version|release)$",
    rf"^what (?:version of {_PRODUCT}) is (?:the )?(?:latest|current)$",
))


def _is_lts(cycle: dict[str, Any], today: date) -> bool:
    lts = cycle.get("lts")
    if isinstance(lts, str):
        return date.fromisoformat(lts) <= today
    return bool(lts)


def _version(question: str) -> tuple[list[Record], str, bool] | None:
    text = live.normalise(question)
    match = next(filter(None, (p.match(text) for p in _VERSION_PATTERNS)),
                 None)
    if match is None:
        return None
    product, name = _PRODUCTS[match["name"]]
    url = f"https://endoflife.date/api/{product}.json"
    cycles, cached = _cached_json(VERSION_CACHE_KIND, url)
    today = date.today()
    newest = cycles[0]
    line = (f"Latest {name}: {newest['latest']} (released "
            f"{newest.get('latestReleaseDate', 'date unknown')}).")
    lts = next((c for c in cycles if _is_lts(c, today)), None)
    if lts is not None:
        line += f" Latest LTS: {lts['latest']}."
    older = ", ".join(c["latest"] for c in cycles[1:4])
    record = {
        "title": f"Latest {name} version",
        "url": f"https://endoflife.date/{product}",
        "snippet": line,
        "key_facts": f"Other recent release lines: {older}. "
                     "Source: endoflife.date (community maintained).",
        "sub_query": f"latest {name} version",
    }
    return [record], "endoflife.date", cached


_HANDLERS: tuple[tuple[str, Callable], ...] = (
    ("time", _time_in), ("currency", _exchange), ("version", _version))


def lookup(question: str) -> dict[str, Any] | None:
    """Answer a time, currency or version question, or None (never raises)."""
    started = time.perf_counter()
    for mode, handler in _HANDLERS:
        if not config.route_enabled(mode):
            continue
        try:
            found = handler(question)
            if found is None:
                continue
            records, engine, cached = found
            return live.result(question, records, mode=mode, engine=engine,
                               cache_hit=cached, started=started)
        except Exception as e:  # a live-source failure must not break search
            logger.warning("%s lookup failed, using web search: %s: %s",
                           mode, type(e).__name__, e)
    return None
