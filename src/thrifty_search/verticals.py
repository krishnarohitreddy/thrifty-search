"""
Routes for packages, papers, crypto, places, videos, jobs, stock quotes and
sports scores. Each returns None, so that web search answers, when the
question is not its own or its source cannot be asked.
"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, quote_plus

import httpx

from . import config
from . import intents
from . import live
from . import livedata
from . import middleware as mw
from . import relevance
from . import serper

logger = logging.getLogger(__name__)

CACHE_KIND = "vt"
LIVE_CACHE_KIND = "vtlive"
CACHE_TTL_S = {CACHE_KIND: 3600, LIVE_CACHE_KIND: 60,
               livedata.TEAMS_KIND: livedata.TEAMS_TTL_S}
ARXIV_URL = "https://export.arxiv.org/api/query"
COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price"

Record = dict[str, str]
# (records, engine, cached, notice)
Found = tuple[list[Record], str, bool, "str | None"]


def _cached(kind: str, key: str, fetch: Callable[[], Any]) -> tuple[Any, bool]:
    hit = mw._cache_get(kind, key)
    if hit is not None:
        return hit, True
    data = fetch()
    try:
        mw._cache_put(kind, key, data)
    except OSError as e:
        logger.warning("cache write failed: %s", e)
    return data, False


def _get(url: str, **kwargs: Any) -> httpx.Response:
    return httpx.get(url, headers=live.HEADERS, timeout=live.TIMEOUT_S,
                     follow_redirects=True, **kwargs)


def _serper(kind: str, endpoint: str, body: dict) -> tuple[dict, bool]:
    return _cached(kind, f"{endpoint}:{sorted(body.items())}",
                   lambda: serper.post(endpoint, body,
                                       config.serper_api_key()))


def _record(title: str, url: str, snippet: str, sub_query: str,
            facts: str = "") -> Record:
    return {"title": title, "url": url, "snippet": snippet,
            "key_facts": facts, "sub_query": sub_query}


# ----------------------------------------------------------------- package ---

# below this a same-named package is more likely a placeholder than the
# thing asked about
_WELL_KNOWN_WEEKLY = 100_000
_WELL_KNOWN_RELEASES = 30
_REGISTRY_NAMES = {"pypi": "PyPI", "npm": "npm"}


def _downloads(url: str, *path: str) -> int | None:
    """Last week's downloads, or None when the statistics cannot be read."""
    try:
        r = _get(url)
        r.raise_for_status()
        value: Any = r.json()
        for key in path:
            value = value[key]
        return int(value)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


def _pypi(name: str) -> dict[str, Any] | None:
    r = _get(f"https://pypi.org/pypi/{quote(name, safe='')}/json")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    info = data["info"]
    uploaded = next((f.get("upload_time", "")[:10]
                     for f in data.get("urls") or []), "")
    line = f"Latest {info['name']} on PyPI: {info['version']}"
    if uploaded:
        line += f" (released {uploaded})"
    if info.get("requires_python"):
        line += f". Requires Python {info['requires_python']}"
    record = _record(f"{info['name']} {info['version']} (PyPI)",
                     f"https://pypi.org/project/{info['name']}/", line + ".",
                     f"pypi {name}", (info.get("summary") or "")[:150])
    return {"registry": "pypi", "record": record,
            "releases": len(data.get("releases") or {})}


def _npm(name: str) -> dict[str, Any] | None:
    r = _get(f"https://registry.npmjs.org/{quote(name, safe='@')}/latest")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    record = _record(f"{data['name']} {data['version']} (npm)",
                     f"https://www.npmjs.com/package/{data['name']}",
                     f"Latest {data['name']} on npm: {data['version']}.",
                     f"npm {name}", (data.get("description") or "")[:150])
    return {"registry": "npm", "record": record, "releases": 0}


def _weekly(registry: str, name: str) -> int | None:
    if registry == "pypi":
        return _downloads("https://pypistats.org/api/packages/"
                          f"{quote(name, safe='')}/recent", "data",
                          "last_week")
    return _downloads("https://api.npmjs.org/downloads/point/last-week/"
                      f"{quote(name, safe='@')}", "downloads")


def _registries(intent: intents.Intent) -> list[dict[str, Any]]:
    """The packages of this name, most downloaded first."""
    fetchers = {"pypi": (_pypi,), "npm": (_npm,)}.get(intent.ecosystem,
                                                      (_pypi, _npm))
    found, errors = [], []
    for fetch in fetchers:
        try:
            package = fetch(intent.subject)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            errors.append(e)
            continue
        if package:
            found.append(package)
    if errors and not found:
        raise errors[0]
    if not intent.ecosystem:
        for p in found:
            p["weekly"] = _weekly(p["registry"], intent.subject)
        found.sort(key=lambda p: -(p["weekly"] or 0))
    return found


def _package(intent: intents.Intent) -> Found | None:
    key = f"package:{intent.ecosystem}:{intent.subject}"
    found, cached = _cached(CACHE_KIND, key, lambda: _registries(intent))
    if not intent.hinted:
        found = [p for p in found
                 if (p["weekly"] or 0) >= _WELL_KNOWN_WEEKLY
                 or (p["weekly"] is None
                     and p["releases"] >= _WELL_KNOWN_RELEASES)]
    if not found:
        return None
    notice = None
    if not intent.ecosystem:
        first = _REGISTRY_NAMES[found[0]["registry"]]
        notice = f"Read as the {first} package '{intent.subject}'"
        if len(found) > 1:
            other = _REGISTRY_NAMES[found[1]["registry"]]
            notice += f" (more downloaded); {other} has one of the same name"
        notice += ". For other software of this name, say which."
    return [p["record"] for p in found], "registry", cached, notice


# ---------------------------------------------------------------- academic ---

def _parse_arxiv(text: str) -> list[Record]:
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("feed declares a DTD")
    ns = {"a": "http://www.w3.org/2005/Atom"}
    records = []
    for entry in ET.fromstring(text).findall("a:entry", ns):
        def field(name: str) -> str:
            return " ".join(entry.findtext(f"a:{name}", "", ns).split())

        authors = [a.findtext("a:name", "", ns)
                   for a in entry.findall("a:author", ns)]
        who = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")
        records.append(_record(
            field("title"), field("id").replace("http://", "https://"),
            field("summary")[:180], "arxiv",
            f"{who}; {field('published')[:10]}"))
    return records


def _arxiv(query: str, limit: int) -> list[Record]:
    r = _get(ARXIV_URL, params={"search_query": query, "sortBy": "relevance",
                                "max_results": limit})
    r.raise_for_status()
    return _parse_arxiv(r.text)


def _squash(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", title.lower()))


def _academic(intent: intents.Intent) -> Found | None:
    phrase = _squash(re.sub(r"\b(?:arxiv|papers?|preprints?)\b", " ",
                            intent.subject))
    words = relevance.terms(phrase)[:6]
    if not words:
        return None

    def fetch() -> list[Record]:
        if " " in phrase:
            titled = _arxiv(f'ti:"{phrase}"', 10)
            exact = [r for r in titled if _squash(r["title"]) == phrase]
            if titled:
                return (exact + [r for r in titled if r not in exact])[:4]
        return _arxiv(" AND ".join(f"all:{w}" for w in words), 4)

    records, cached = _cached(CACHE_KIND, "arxiv:" + phrase, fetch)
    return (records, "arxiv", cached, None) if records else None


# ------------------------------------------------------------------ crypto ---

def _crypto(intent: intents.Intent) -> Found | None:
    coin = intent.subject

    def fetch() -> dict:
        r = _get(COINGECKO_URL, params={
            "ids": coin, "vs_currencies": "usd",
            "include_24hr_change": "true"})
        r.raise_for_status()
        return r.json()[coin]

    data, cached = _cached(LIVE_CACHE_KIND, "coin:" + coin, fetch)
    line = f"{coin.title()}: ${data['usd']:,} USD"
    if data.get("usd_24h_change") is not None:
        line += f" ({data['usd_24h_change']:+.2f}% in 24 h)"
    record = _record(f"{coin.title()} price",
                     f"https://www.coingecko.com/en/coins/{coin}",
                     line + ".", f"price {coin}", "Source: CoinGecko.")
    return [record], "coingecko", cached, None


# ------------------------------------------------------------------ serper ---

def _local(intent: intents.Intent) -> Found | None:
    if not config.serper_usable():
        return None
    if not intent.place:
        record = _record(
            "Location needed",
            "https://www.google.com/maps/search/" + quote_plus(intent.subject),
            f"This server does not know where you are. Ask for a city or ZIP, "
            f"then search '{intent.subject} in <place>'.", "local")
        return [record], "none", False, None
    data, cached = _serper(CACHE_KIND, "places",
                           {"q": f"{intent.subject} in {intent.place}"})
    records = []
    # some queries get map pins with coordinates and nothing else
    for p in [p for p in data.get("places") or [] if p.get("title")][:5]:
        rating = (f"{p['rating']} stars ({p.get('ratingCount', '?')} reviews)"
                  if p.get("rating") else "")
        hours = p.get("openingHours") or p.get("openNow")
        details = (rating, p.get("category"), p.get("address"),
                   p.get("phoneNumber"), f"hours: {hours}" if hours else "")
        url = p.get("website") or (
            f"https://www.google.com/maps?cid={p['cid']}" if p.get("cid")
            else "")
        text = "; ".join(str(d) for d in details if d)
        if text:
            records.append(_record(p["title"], url.split("?utm")[0], text,
                                   "local"))
    if not records:
        return None
    notice = (None if any("hours:" in r["snippet"] for r in records)
              else "Opening hours were not provided.")
    return records, "serper-places", cached, notice


def _videos(intent: intents.Intent) -> Found | None:
    if not config.serper_usable():
        return None
    data, cached = _serper(CACHE_KIND, "videos",
                           {"q": intent.subject, "safe": "active"})
    records = [_record(
        v.get("title", ""), v.get("link", ""),
        "; ".join(x for x in (v.get("channel") or v.get("source"),
                              v.get("duration"), v.get("date")) if x),
        "video") for v in (data.get("videos") or [])[:5] if v.get("link")]
    return (records, "serper-videos", cached, None) if records else None


def _jobs(intent: intents.Intent) -> Found | None:
    if not config.serper_usable():
        return None
    data, cached = _serper(CACHE_KIND, "search",
                           {"q": intent.subject, "num": 8, "tbs": "qdr:m"})
    records = [_record(o.get("title", ""), o["link"],
                       o.get("snippet", "")[:160], "jobs", o.get("date", ""))
               for o in data.get("organic") or []
               if o.get("link") and "wikipedia.org" not in o["link"]][:5]
    notice = ("These are job listing pages from the past month; open one to "
              "see which positions are still open.")
    return (records, "serper", cached, notice) if records else None


_NUMBER = re.compile(r"^\s*[$\u20ac\u00a3\u20b9]?\s?\d[\d,]*(?:\.\d+)?")


def _live_value(data: dict, kind: str, query: str) -> Record | None:
    """The answer Google computed itself. A quoted web page is not a live
    price, so a quote needs a bare number."""
    box = data.get("answerBox") or {}
    if kind == "quote":
        value = str(box.get("answer") or box.get("price") or "")
        if not _NUMBER.match(value):
            return None
        extra = " ".join(str(box[k]) for k in ("currency", "priceChange",
                                               "date") if box.get(k))
        return _record(box.get("title") or query,
                       box.get("link") or "https://www.google.com/search?q="
                       + quote_plus(query),
                       f"{value} {extra}".strip(), kind,
                       "Google answer box; may be delayed.")
    found = serper.direct_answer(
        {k: data[k] for k in ("answerBox", "sportsResults") if k in data},
        query)
    if found is None or not re.search(r"\d", found["snippet"]):
        return None
    return _record(found["title"], found["url"], found["snippet"], kind,
                   "Google answer box; check the date it refers to.")


def _quote(intent: intents.Intent, question: str) -> Found | None:
    notice = None
    if config.route_enabled("yahoo"):
        try:
            explicit = "$" + intent.subject in question.lower()

            def fetch() -> Record | dict | None:
                symbol = livedata.resolve_symbol(intent.subject, explicit)
                return livedata.quote_record(symbol) if symbol else {}

            record, cached = _cached(LIVE_CACHE_KIND,
                                     f"yahoo:{explicit}:{intent.subject}",
                                     fetch)
            if record:
                return [record], "yahoo", cached, None
            if record == {}:
                notice = (f"Which '{intent.subject[:30]}'? Ask for the "
                          "ticker.")
        except Exception as e:  # unofficial feed: any surprise falls back
            logger.warning("yahoo quote failed: %s", type(e).__name__)
    found = _live(intent)
    if found and notice:
        return (*found[:3], f"{notice} {found[3] or ''}".strip())
    return found


def _sports(intent: intents.Intent, question: str) -> Found | None:
    if config.route_enabled("espn"):
        try:
            records, cached = _cached(
                LIVE_CACHE_KIND, "espn:" + live.normalise(question),
                lambda: livedata.sports_records(question))
            if records and records[0]["title"] == "No game found":
                return [], "espn", cached, (
                    f"{records[0]['snippet'].split(' (')[0]}. Do not guess. "
                    f"{records[0]['url']}")
            if records:
                return records, "espn", cached, None
        except Exception as e:  # unofficial feed: any surprise falls back
            logger.warning("espn lookup failed: %s", type(e).__name__)
    return _live(intent)


def _live(intent: intents.Intent) -> Found | None:
    """Google's own answer box, or an explicit "no live value"."""
    if not config.serper_usable():
        return None
    query = (f"{intent.subject} stock price" if intent.kind == "quote"
             else intent.subject)
    data, cached = _serper(LIVE_CACHE_KIND, "search", {"q": query, "num": 5})
    record = _live_value(data, intent.kind, query)
    if record:
        return [record], "serper", cached, None
    links = [o for o in data.get("organic") or []
             if o.get("link") and "wikipedia.org" not in o["link"]][:3]
    if not links:
        return None
    what = "quote" if intent.kind == "quote" else "score or standings"
    url = links[0]["link"]
    if len(url) > 120:
        url = live.search_link(query)
    return [], "serper", cached, f"No live {what}. Do not guess. {url}"


# intent kind -> (config route name, handler)
_HANDLERS: dict[str, tuple[str, Callable]] = {
    "package": ("package", _package), "academic": ("academic", _academic),
    "crypto": ("crypto", _crypto), "local": ("local", _local),
    "video": ("video", _videos), "jobs": ("jobs", _jobs),
    "quote": ("quote", _quote), "sports": ("scores", _sports),
}
# these also read the question's own wording
_NEEDS_QUESTION = frozenset({"quote", "sports"})


def lookup(question: str) -> dict[str, Any] | None:
    """Answer from a specialised source, or None (never raises)."""
    started = time.perf_counter()
    intent = intents.detect(question)
    if intent is None or intent.kind not in _HANDLERS:
        return None
    route, handler = _HANDLERS[intent.kind]
    if not config.route_enabled(route):
        return None
    try:
        found = (handler(intent, question) if intent.kind in _NEEDS_QUESTION
                 else handler(intent))
    except Exception as e:  # the type only: nothing from the request
        logger.warning("%s lookup failed, using web search: %s",
                       intent.kind, type(e).__name__)
        return None
    if found is None:
        return None
    records, engine, cached, notice = found
    res = live.result(question, records, mode=intent.kind, engine=engine,
                      cache_hit=cached, started=started)
    res["notice"] = notice
    res["failed"] = not records
    return res
