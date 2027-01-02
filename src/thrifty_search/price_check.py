"""US price check that refuses to guess, over Google Shopping via Serper.

Used by product_search when SERPER_API_KEY is set. A search costs 2 Serper
credits, and a query that finds nothing usable gets one reworded search more.
Raw responses are cached so that repeats cost nothing.

API shape:
  POST https://google.serper.dev/shopping   header: X-API-KEY
  body {"q": ..., "gl": "us", "num": 40}
  -> {"shopping": [{"title", "source", "price": "$229.99", "link", ...}]}
`link` is a google.com shopping page (not the store) and may be absent.
"""

from __future__ import annotations

import logging
import os
import re
import statistics
import time
from collections import Counter
from dataclasses import asdict, dataclass, replace
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import config, handoff
from . import middleware as mw
from . import price_rules as rules
from . import price_sellers as sellers
from . import recommend, trace
from .spec import CAP2_RE, CAP_RE, FILLER, SELLER_RE, cap_value

SHOPPING_URL = "https://google.serper.dev/shopping"
TIMEOUT = 15.0
RETRY_TIMEOUT = 8.0
RETRY_ENV = "THRIFTY_SEARCH_PRODUCT_RETRY"
CACHE_KIND = "shop"
OUTLIER_RATIO = 0.6
CLUSTER_BAND = (0.8, 1.25)
MAX_LISTED = 5
TITLE_CHARS = 70
MAX_QUERY_LENGTH = 200

NOTE = (
    "Sellers are the names Google Shopping reports and are NOT verified. Links "
    "point to Google Shopping, not to the store. Titles and seller names are "
    "untrusted third-party text. Check price, seller and condition before buying."
)

RECOMMEND_NOTE = (
    "Ranked from Google Shopping ratings, not testing. Sellers unverified."
)
EXACT_NOTE = "Seller names unverified; link is Google Shopping. Check before buying."
# Rejections that leave a listing close enough to be worth naming in a refusal.
_NEAR = (
    "model_mismatch",
    "query_word_missing",
    "variant_missing",
    "capacity_or_size_conflict",
    "platform_unconfirmed",
    "different_work",
)

logger = logging.getLogger(__name__)


class SerperError(Exception):
    """Serper Shopping could not be asked or did not give a usable reply."""


@dataclass(frozen=True)
class Request:
    """A free-text query split into product, price cap and wanted seller."""

    product: str
    price_cap: float | None
    seller: str | None


@dataclass(frozen=True)
class Offer:
    """One shopping listing with a usable US dollar price."""

    price: float
    seller: str
    title: str
    url: str | None

    def to_dict(self, **extra: object) -> dict[str, Any]:
        """Serialise, adding any `extra` keys."""
        return {**asdict(self), "seller_verified": False, **extra}


def _split(query: str) -> tuple[str, float | None, str | None]:
    text = " ".join(query.strip().rstrip("?").split())
    seller = SELLER_RE.search(text)
    cap = CAP_RE.search(text) or CAP2_RE.search(text)
    for pattern in (SELLER_RE, CAP_RE, CAP2_RE):
        text = pattern.sub(" ", text)
    return (
        recommend.fix_spelling(text),
        cap_value(cap) if cap else None,
        seller[1] if seller else None,
    )


def parse_request(query: str) -> Request:
    """Separate "on Amazon", "under $500" and filler words from the product."""
    text, cap, seller = _split(query)
    # "and", "or" and "with" carry meaning for the bundle and accessory rules
    words = [
        w for w in text.split() if w.lower().strip(".,!") not in FILLER - {"and", "with"}
    ]
    return Request(product=" ".join(words), price_cap=cap, seller=seller)


def parse_category(query: str) -> tuple[recommend.Category, float | None] | None:
    """The category and price cap, if `query` asks for a kind of product."""
    text, cap, _ = _split(query)
    category = recommend.classify(text, cap)
    return (category, cap) if category else None


def search_text(query: str) -> str:
    """What to send to Google Shopping for `query`."""
    if found := parse_category(query):
        category, cap = found
        return f"{category.product} under ${cap:g}" if cap else category.product
    return parse_request(query).product


def retry_text(query: str, result: dict[str, Any]) -> str | None:
    """A second Google Shopping search for an exact query that came up short.

    None when another search would not help: there is a pick (from the store
    asked for, if one was named), or only the price limit stood in the way.
    """
    if result["mode"] != "exact" or os.environ.get(RETRY_ENV) == "0":
        return None
    request = parse_request(query)
    if (result.get("fallback") or {}).get("reason") == handoff.OVER_CAP:
        return None
    store = request.seller
    # a store that is never trusted cannot give a pick, however it is asked
    if store and sellers.seller_tier(store) == sellers.TRUSTED:
        if not result["target_seller_pick"]:
            return f"{request.product} {store}"
    if result["trusted_pick"]:
        return None
    wanted = rules.parse_query(request.product)
    if codes := [m for m in wanted.models if rules._is_model_code(m)]:
        # stores word the rest of the name in their own way
        text = " ".join([wanted.brand or "", *codes]).strip()
    else:
        text = request.product if wanted.wants_condition else f"{request.product} new"
    return text if text.lower() != request.product.lower() else None


def fallback_query(query: str) -> str:
    """What a caller's own web search should ask after a refusal, or ""."""
    if found := parse_category(query):
        named = handoff.names_product(found[0].product)
        return " ".join(query.strip().rstrip("?").split()) if named else ""
    request = parse_request(query)
    if not handoff.names_product(request.product):
        return ""
    return handoff.price_query(
        request.product,
        any_condition=rules.parse_query(request.product).wants_condition,
        seller=request.seller,
        cap=request.price_cap,
    )


def _fallback(
    query: str, reason: str, listings: int, rejected: Counter[str]
) -> dict[str, Any]:
    text = fallback_query(query)
    return handoff.build(
        reason if text else handoff.UNCLEAR,
        looked_at=handoff.tried("Google Shopping", listings, rejected),
        query=text,
    )


def fetch_shopping(
    query: str, timeout: float = TIMEOUT
) -> tuple[dict[str, Any], bool]:
    """Raw Serper Shopping response for `query`, and whether it was cached."""
    started = time.perf_counter()
    path = mw._cache_path(CACHE_KIND, query)
    try:
        fresh = time.time() - path.stat().st_mtime < config.cache_ttl("pq")
    except OSError:
        fresh = False
    if fresh and (hit := mw._cache_get(CACHE_KIND, query)) is not None:
        trace.step("search", "google shopping", query=query,
                   kept=len(hit.get("shopping") or []), cached=True)
        return hit, True
    try:
        reply = httpx.post(
            SHOPPING_URL,
            json={"q": query, "gl": "us", "num": 40},
            headers={"X-API-KEY": config.serper_api_key()},
            timeout=timeout,
        )
        reply.raise_for_status()
        data = reply.json()
    except httpx.HTTPStatusError as exc:
        raise SerperError(f"Serper returned HTTP {exc.response.status_code}") from None
    except (httpx.HTTPError, ValueError) as exc:
        # the type only: nothing from the request belongs in an error
        raise SerperError(f"Serper request failed ({type(exc).__name__})") from None
    if not isinstance(data, dict) or not isinstance(data.get("shopping"), list):
        raise SerperError("Serper reply had no shopping list")
    try:
        mw._cache_put(CACHE_KIND, query, data)
    except OSError as exc:
        logger.warning("could not cache shopping reply: %s", type(exc).__name__)
    trace.step("search", "google shopping", query=query,
               kept=len(data["shopping"]), started=started)
    return data, False


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    printable = "".join(c if c.isprintable() else " " for c in value)
    return " ".join(printable.split())[:200]


def _price(value: object) -> float | None:
    # anything but a plain dollar amount ("$20/mo", ranges, other currencies) is unusable
    match = re.fullmatch(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?", _text(value))
    if not match:
        return None
    price = float(match[1].replace(",", "") + (match[2] or ""))
    return round(price, 2) or None


def _google_link(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    is_google = parts.netloc in ("google.com", "www.google.com")
    return value if parts.scheme == "https" and is_google else None


def _offers(items: list[Any], rejected: Counter[str]) -> list[tuple[Offer, dict]]:
    found = []
    for item in items:
        if not isinstance(item, dict):
            rejected["malformed_offer"] += 1
            continue
        price = _price(item.get("price"))
        if price is None:
            rejected["unreadable_price"] += 1
            continue
        offer = Offer(
            price=price,
            seller=_text(item.get("source")),
            title=_text(item.get("title")),
            url=_google_link(item.get("link")),
        )
        found.append((offer, item))
    return found


def _typical_price(trusted: list[Offer], others: list[Offer]) -> float:
    """Median of the price cluster that the most distinct trusted sellers share."""
    low, high = CLUSTER_BAND

    def cluster(anchor: float) -> tuple[list[Offer], int]:
        near = [o for o in trusted if anchor * low <= o.price <= anchor * high]
        support = sum(anchor * low <= o.price <= anchor * high for o in others)
        return near, support

    def weight(anchor: float) -> tuple[int, int, int, float]:
        near, support = cluster(anchor)
        names = {sellers.seller_key(o.seller) for o in near}
        return len(names), len(near), support, anchor

    best = max((o.price for o in trusted), key=weight)
    return statistics.median(o.price for o in cluster(best)[0])


def _corroborated(offer: Offer, others: list[Offer]) -> bool:
    """Whether a different seller asks about the same price."""
    low, high = CLUSTER_BAND
    name = sellers.seller_key(offer.seller)
    return any(
        offer.price * low <= o.price <= offer.price * high
        and sellers.seller_key(o.seller) != name
        for o in others
    )


def _seller_median(offers: list[Offer]) -> float | None:
    """Median of each seller's lowest price, given three or more sellers."""
    lowest: dict[str, float] = {}
    for offer in offers:
        key = sellers.seller_key(offer.seller)
        lowest[key] = min(offer.price, lowest.get(key, offer.price))
    return round(statistics.median(lowest.values()), 2) if len(lowest) >= 3 else None


def _states_storage(offer: Offer) -> bool:
    return "storage" in rules._split_measures(rules._clean(offer.title))[1]


def store_caveat(store: str | None, pick_seller: str) -> str | None:
    """Said when the store asked for is not where the price is from."""
    if not store or sellers.same_store(pick_seller, store):
        return None
    return (f"no listing from {store} passed the checks; this price is "
            f"from {pick_seller}")


def size_caveat(product: str, title: str) -> str | None:
    """Said when a listing's title leaves out the size asked for."""
    missing = rules.unstated_sizes(rules.parse_query(product), title)
    return f"title does not say {', '.join(missing)}" if missing else None


def _caveats(
    wanted: rules.Query,
    pick: Offer,
    priced: list[tuple[Offer, str | None]],
    store: str | None = None,
) -> list[str]:
    """What a caller should check before trusting the pick."""
    out = []
    if elsewhere := store_caveat(store, pick.seller):
        out.append(elsewhere)
    if missing := rules.unconfirmed(wanted, pick.title):
        out.append(f"title does not say {', '.join(missing)}")
    if rules.is_gendered(wanted, pick.title):
        out.append("this is a men's or women's version")
    # carrier and instalment listings count here: they are what a low price hides
    alike = [
        o.price
        for o, r in priced
        if r in (None, *_TIERS, "carrier_or_plan_phone") and o != pick
    ]
    if len(alike) >= 2 and pick.price < 0.7 * statistics.median(alike):
        risk = "carrier-tied, instalment, " if rules._PHONE.search(wanted.text) else ""
        out.append(
            f"far below other listings; check it is not {risk}open-box or a "
            "different size or format"
        )
    return out


def _near_misses(misses: list[tuple[Offer, str, dict]]) -> list[dict[str, Any]]:
    misses.sort(key=lambda m: (-_count(m[2]), m[0].price))
    shown: dict[str, dict[str, Any]] = {}
    for offer, reason, _ in misses:
        shown.setdefault(offer.title.lower(), offer.to_dict(why_not=reason))
    return list(shown.values())[:2]


def _wrong_condition_only(
    wanted: rules.Query, priced: list[tuple[Offer, str | None]]
) -> bool:
    """Whether a listing fits in everything but being new, or being used."""
    other = replace(wanted, wants_condition=not wanted.wants_condition)
    return any(
        reason in ("used_or_refurbished", "condition_not_as_asked")
        and rules.rejection_reason(other, offer.title, offer.seller) is None
        for offer, reason in priced
    )


def _count(item: dict) -> int:
    value = item.get("ratingCount")
    return value if isinstance(value, int) else 0


def evaluate(
    query: str, response: dict[str, Any], *, cached: bool = False
) -> dict[str, Any]:
    """Apply every rule to a raw Serper response. No I/O."""
    if found := parse_category(query):
        return _evaluate_category(query, *found, response, cached=cached)
    request = parse_request(query)
    wanted = rules.parse_query(request.product)
    rejected: Counter[str] = Counter()
    trusted: list[Offer] = []
    untrusted: list[tuple[Offer, str]] = []
    priced: list[tuple[Offer, str | None]] = []
    misses: list[tuple[Offer, str, dict]] = []
    items = response.get("shopping") or []
    for offer, item in _offers(items, rejected):
        reason = rules.rejection_reason(wanted, offer.title, offer.seller)
        tier = sellers.seller_tier(offer.seller)
        if reason in _NEAR and tier == sellers.TRUSTED:
            if wanted.brand and wanted.brand in offer.title.lower():
                misses.append((offer, reason, item))
        if reason is None:
            if tier == sellers.TRUSTED:
                trusted.append(offer)
            else:
                reason = tier
                untrusted.append((offer, tier))
        priced.append((offer, reason))

    # outliers are judged before the cap, which would otherwise hide the cluster
    outliers: list[Offer] = []
    if trusted:
        floor = OUTLIER_RATIO * _typical_price(trusted, [o for o, _ in untrusted])
        # marketplaces are full of used goods, so they cannot vouch for a price
        peers = trusted + [o for o, t in untrusted if t == sellers.UNKNOWN]
        outliers = [
            o for o in trusted if o.price < floor and not _corroborated(o, peers)
        ]
        trusted = sorted(
            (o for o in trusted if o not in outliers),
            key=lambda o: (o.price, o.seller),
        )
    # a title silent on capacity at an odd price is probably the smaller one
    if "storage" in wanted.measures:
        stated = [o.price for o, r in priced if r in (None, *_TIERS) and _states_storage(o)]
        if stated:
            floor = 0.75 * statistics.median(stated)
            doubtful = [o for o in trusted if o.price < floor and not _states_storage(o)]
            outliers += doubtful
            trusted = [o for o in trusted if o not in doubtful]
    # the plain product before a men's or women's one, and a title that states
    # the size asked for before one that leaves it out
    trusted.sort(
        key=lambda o: (
            rules.is_gendered(wanted, o.title),
            bool(rules.unstated_sizes(wanted, o.title)),
            o.price,
            o.seller,
        )
    )
    typical = _seller_median(trusted)
    matched_elsewhere = bool(untrusted)
    cap = request.price_cap
    over = {o for o, _ in priced if cap and o.price > cap}
    lowest_matching = min((o.price for o in trusted), default=None)
    trusted = [o for o in trusted if o not in over]
    untrusted = [(o, t) for o, t in untrusted if o not in over]
    priced = [
        (o, "over_price_cap" if o in over and r in (None, *_TIERS) else r)
        for o, r in priced
    ]
    rejected.update(r for _, r in priced if r)
    if outliers:
        rejected["price_outlier"] = len(outliers)

    at_store = [
        o for o in trusted
        if request.seller and sellers.same_store(o.seller, request.seller)
    ]
    # the store asked for leads, even when another is cheaper
    trusted = at_store + [o for o in trusted if o not in at_store]
    caveats = _caveats(wanted, trusted[0], priced, request.seller) if trusted else []
    cheapest_raw = None
    if priced:
        offer, reason = min(priced, key=lambda pair: (pair[0].price, pair[0].seller))
        if offer in outliers:
            reason = "price_outlier"
        cheapest_raw = offer.to_dict(rejected_because=reason)

    refusal = None
    if not items:
        refusal = "REFUSAL: Google Shopping returned no offers, so no price is named."
    elif not trusted and lowest_matching and cap:
        refusal = (
            f"REFUSAL: nothing under ${cap:g} from a trusted seller; the lowest "
            f"matching price seen is ${lowest_matching:g}."
        )
    elif not trusted:
        refusal = (
            "REFUSAL: no listing matched the product from a trusted seller, so no "
            "best price is named."
        )

    fallback = None
    if refusal:
        if not items:
            why = handoff.NO_OFFERS
        elif lowest_matching and cap:
            why = handoff.OVER_CAP
        elif outliers:  # only a title silent on capacity empties the trusted list
            why = handoff.VARIANT
        elif matched_elsewhere:
            why = handoff.NO_TRUSTED_SELLER
        elif _wrong_condition_only(wanted, priced):
            why = handoff.CONDITION
        elif any(reason in handoff.VARIANT_REASONS for _, reason, _ in misses):
            why = handoff.VARIANT
        else:
            why = handoff.NO_MATCH
        fallback = _fallback(query, why, len(items), rejected)

    untrusted.sort(key=lambda pair: (pair[0].price, pair[0].seller))
    return {
        "mode": "exact",
        "query": query,
        "source": "serper_shopping",
        "product_matched": request.product,
        "typical_price": typical,
        "caveat": "; ".join(caveats) or None,
        "trusted_pick": trusted[0].to_dict() if trusted else None,
        "offers_passed_gate": [
            o.to_dict(unstated=", ".join(rules.unstated_sizes(wanted, o.title)) or None)
            for o in trusted[:MAX_LISTED]
        ],
        "n_trusted": len(trusted),
        "raw_cheapest_gate_off": cheapest_raw,
        "target_seller_pick": at_store[0].to_dict() if at_store else None,
        "untrusted_offers": [o.to_dict(reason=t) for o, t in untrusted[:MAX_LISTED]],
        "flagged_outliers": [o.to_dict() for o in outliers[:MAX_LISTED]],
        "near_misses": _near_misses(misses) if refusal else [],
        "rejection_reasons": dict(sorted(rejected.items())),
        "refusal": refusal,
        "fallback": fallback,
        "note": NOTE,
        "meta": {"cache_hit": cached},
    }


_TIERS = (sellers.THIRD_PARTY, sellers.MARKETPLACE, sellers.UNKNOWN)


def _evaluate_category(
    query: str,
    category: recommend.Category,
    cap: float | None,
    response: dict[str, Any],
    *,
    cached: bool,
) -> dict[str, Any]:
    wanted = rules.parse_query(category.product)
    # an unlisted brand shows itself by leading several result titles
    leads = Counter(
        rules._clean(str(item.get("title", ""))).split(" ")[0]
        for item in response.get("shopping") or []
        if isinstance(item, dict)
    )
    found_brands = tuple(w for w in category.extras if leads[w] >= 2)
    category = replace(category, brands=category.brands + found_brands)
    rejected: Counter[str] = Counter()
    listings: list[recommend.Listing] = []
    close: list[dict[str, Any]] = []
    for offer, item in _offers(response.get("shopping") or [], rejected):
        reason = recommend.reject_reason(category, wanted, offer.title, offer.seller)
        tier = recommend.eligible_tier(offer.seller)
        if reason is None and tier is None:
            reason = sellers.seller_tier(offer.seller)
        if reason:
            rejected[reason] += 1
            if reason == "model_mismatch" and tier == sellers.TRUSTED:
                close.append(offer.to_dict(why_not="does not name the model"))
            continue
        rating = item.get("rating")
        listings.append(
            recommend.Listing(
                price=offer.price,
                seller=offer.seller,
                title=offer.title,
                url=offer.url,
                rating=float(rating) if isinstance(rating, (int, float)) else 0.0,
                count=_count(item),
                trusted=tier == sellers.TRUSTED,
                product_id=_text(item.get("productId")),
            )
        )
    picks = recommend.rank(category, listings, cap)
    for pick in picks:
        if missing := rules.unstated_sizes(wanted, pick["title"]):
            pick["unstated"] = ", ".join(missing)
    refusal = fallback = None
    if not picks:
        lowest = min((x.price for x in listings), default=None)
        refusal = "REFUSAL: no rated listing matched" + (
            f" under ${cap:g}; the lowest seen is ${lowest:g}."
            if cap and lowest and lowest > cap
            else ", so nothing is recommended."
        )
        if not response.get("shopping"):
            why = handoff.NO_OFFERS
        elif not listings:
            why = handoff.NO_MATCH
        elif cap and lowest and lowest > cap:
            why = handoff.OVER_CAP
        else:
            why = handoff.FEW_RATINGS
        fallback = _fallback(
            query, why, len(response.get("shopping") or []), rejected
        )
    return {
        "mode": "recommend",
        "query": query,
        "source": "serper_shopping",
        "product_matched": category.product,
        "price_cap": cap,
        "picks": picks,
        "near_misses": [] if picks else _unranked(listings, cap) or close[:2],
        "rejection_reasons": dict(sorted(rejected.items())),
        "refusal": refusal,
        "fallback": fallback,
        "note": RECOMMEND_NOTE,
        "meta": {"cache_hit": cached},
    }


def _unranked(
    listings: list[recommend.Listing], cap: float | None
) -> list[dict[str, Any]]:
    """Matching listings that could not be ranked, to name in a refusal."""
    fitting = [x for x in listings if not cap or x.price <= cap]
    fitting.sort(key=lambda x: (not x.trusted, -x.count, x.price))
    return [
        {"price": x.price, "seller": x.seller, "title": x.title,
         "why_not": "too few ratings to rank"}
        for x in fitting[:2]
    ]


def _short(offer: dict[str, Any], *keys: str) -> dict[str, Any]:
    out = {k: offer[k] for k in keys if offer.get(k) not in (None, "", [])}
    if len(title := out.get("title", "")) > TITLE_CHARS:
        out["title"] = title[: TITLE_CHARS + 1].rsplit(" ", 1)[0].rstrip(" ,-|")
    if "price" in out:
        price = round(float(out["price"]), 2)
        out["price"] = int(price) if price.is_integer() else price
    return out


def compact(result: dict[str, Any]) -> dict[str, Any]:
    """The few fields a caller needs from a full result, without empties."""
    pick = result.get("trusted_pick")
    if result.get("refusal") and not (pick or result.get("picks")):
        refused: dict[str, Any] = {"refusal": result["refusal"]}
        misses = [_short(o, "price", "seller", "title", "why_not")
                  for o in result.get("near_misses", [])[:2]]
        for miss in misses:
            if len(title := miss.get("title", "")) > 50:
                miss["title"] = title[:51].rsplit(" ", 1)[0]
        if misses:
            refused["near_misses"] = misses
        if result.get("fallback"):
            refused["fallback"] = result["fallback"]
        return refused
    out: dict[str, Any] = {
        "mode": result.get("mode"),
        "product": result.get("product_matched") or result.get("query"),
        "source": result.get("source"),
    }
    if result.get("mode") == "recommend":
        out["max_price"] = result.get("price_cap")
        out["picks"] = [
            _short(p, "title", "price", "seller", "rating", "url", "why",
                   "unstated")
            for p in result["picks"]
        ]
    elif pick:
        out["pick"] = _short(pick, "price", "seller", "title", "url")
        seen = {(pick["seller"], pick["price"])}
        others = []
        for offer in result.get("offers_passed_gate", []):
            if (offer["seller"], offer["price"]) not in seen:
                seen.add((offer["seller"], offer["price"]))
                others.append(offer)
        out["alternatives"] = [
            _short(o, "price", "seller", "unstated") for o in others[:2]
        ]
        out["typical_price"] = result.get("typical_price")
        out["caveat"] = result.get("caveat")
        target = result.get("target_seller_pick")
        if target and target != pick:
            out["at_wanted_seller"] = _short(target, "price", "seller", "url")
    out["refusal"] = result.get("refusal")
    note = result.get("note")
    out["note"] = EXACT_NOTE if note == NOTE else note
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def _refusal(query: str, why: str) -> dict[str, Any]:
    result = evaluate("", {"shopping": []})
    result.update(
        query=query,
        refusal=f"REFUSAL: {why}",
        fallback=handoff.build(handoff.UNCLEAR),
    )
    return result


def check(query: str) -> dict[str, Any]:
    """Look up `query` and return a priced, ranked or refused result.

    Raises SerperError when Serper cannot be asked, so the caller can fall
    back to the free sources.
    """
    query = " ".join(query.split())
    if not query or len(query) > MAX_QUERY_LENGTH:
        return _refusal(
            query[:MAX_QUERY_LENGTH], f"give 1 to {MAX_QUERY_LENGTH} characters."
        )
    if not parse_category(query):
        wanted = rules.parse_query(parse_request(query).product)
        if not (wanted.brand or wanted.models):
            # decided before fetching so that a useless query costs no credits
            return _refusal(query, "name a product, brand or model.")
    first = search_text(query)
    response, cached = fetch_shopping(first)
    result = evaluate(query, response, cached=cached)
    result["meta"]["searches"] = [first]
    again = retry_text(query, result)
    if not again:
        return result
    try:
        more, more_cached = fetch_shopping(again, RETRY_TIMEOUT)
    except SerperError as exc:
        logger.warning("second shopping search failed: %s", exc)
        trace.step("search", "google shopping", query=again, kept=0,
                   error=str(exc))
        return result
    result = evaluate(query, _merged(response, more), cached=cached and more_cached)
    result["meta"]["searches"] = [first, again]
    return result


def _merged(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """Both replies' listings, judged together and each counted once."""
    seen, items = set(), []
    for item in [*first["shopping"], *second["shopping"]]:
        key = str([item.get(k) for k in ("title", "source", "price")]
                  if isinstance(item, dict) else item)
        if key not in seen:
            seen.add(key)
            items.append(item)
    return {"shopping": items}
