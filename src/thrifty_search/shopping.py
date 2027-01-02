"""
Round 2 extension — shopping / live-price pipeline on top of the round-1
middleware. Round 1's questions were general
knowledge an LLM can answer from memory. These are live-data questions an
LLM CANNOT answer from memory: current prices, cheapest picks across
retailers. They need an actual solution (a found price), not prose.

Design (extends middleware.py, does not rewrite it):
  question in
    -> planner emits product-focused sub-queries (defined per question in
       the bench spec — in production an LLM planner would emit them)
    -> fan-out IN PARALLEL across two sources:
         (a) Bing Shopping index (bing.com/shop) — structured offer cards
             {title, price, seller, url} aggregated across retailers
             (Amazon, Walmart, eBay, Best Buy, Target, Dyson, ...)
         (b) Bing web search -> fetch top pages -> extract $ amounts whose
             surrounding text matches the product (catches prices in
             articles / retailer pages the index missed)
    -> offers filtered by the question spec (match keywords, accessory
       excludes, sane price range) and deduplicated
    -> payload out: structured offers sorted by price + an explicit
       `cheapest` pick, under the same 800-token budget as round 1
    -> repeat questions served from the on-disk cache (kind "q2")

Source reality when probed (December 2026):
  amazon.com direct = block interstitial (2,654-byte page, no prices);
  walmart.com = connection dropped; dyson.com / ebay.com / homedepot.com
  = 403; bestbuy.com = timeouts; target.com = bot page; booking.com =
  202 challenge; expedia.com = 429. Bing web + Bing Shopping are the
  sources that actually answer. Prices count ONLY if they appeared in
  fetched content — nothing is invented.
"""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from . import middleware as mw
from . import trace

PRICE_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d{2})|\d+(?:\.\d{2})?)")

KNOWN_SELLERS = ["Amazon.com", "Amazon", "Walmart", "eBay", "Best Buy",
                 "Target", "Dyson", "Newegg", "Costco", "Macy's", "Adorama",
                 "B&H", "Home Depot", "Lowe's", "Wayfair", "Kohl's", "JCPenney",
                 "Samsung", "Apple", "Sony", "Ninja", "LEGO", "QVC", "HSN",
                 "Crutchfield", "Roborock", "TCL", "Hisense", "Hotels.com",
                 "Booking.com", "Expedia", "Priceline"]


def parse_price(s: str):
    try:
        return float(s.replace(",", ""))
    except Exception:
        return None


def prices_in(text: str) -> list[float]:
    out = []
    for m in PRICE_RE.finditer(text or ""):
        v = parse_price(m.group(1))
        if v is not None:
            out.append(v)
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def matches(title: str, spec: dict) -> bool:
    """Product match: every match keyword (normalized) in the title/text,
    no exclude keyword present."""
    t = _norm(title)
    if any(_norm(k) not in t for k in spec.get("match", [])):
        return False
    if spec.get("any_of") and not any(_norm(k) in t for k in spec["any_of"]):
        return False
    low = (title or "").lower()
    if any(x.lower() in low for x in spec.get("exclude", [])):
        return False
    return True


def in_range(v: float, spec: dict) -> bool:
    lo, hi = spec.get("price_min", 0), spec.get("price_max", 1e9)
    return lo <= v <= hi


# ------------------------------------------------------- Bing Shopping -----

def _seller_from_card(card) -> str:
    text = card.get_text(" | ", strip=True)
    parts = [p.strip() for p in text.split("|") if p.strip()]
    for p in reversed(parts):
        for s in KNOWN_SELLERS:
            if p.lower() == s.lower() or p.lower().startswith(s.lower()):
                return s
    # heuristic: last short segment that is not a price / rating
    for p in reversed(parts):
        if "$" not in p and len(p) < 32 and not re.search(r"ratings|star", p, re.I):
            return p
    return "unknown"


def _abs(url: str) -> str:
    return "https://www.bing.com" + url if url.startswith("/") else url


def search_bing_shop(query: str, n: int = 30) -> list[dict]:
    """Structured offers from the Bing Shopping index."""
    started = time.perf_counter()
    try:
        r = httpx.get("https://www.bing.com/shop",
                      # without an explicit market Bing can answer "No
                      # shopping results"; prices here are parsed as USD
                      params={"q": query, "FORM": "SHOPTB", "cc": "US",
                              "setmkt": "en-US"},
                      headers=mw.UA, timeout=20.0)
    except Exception as e:
        trace.searched("bing shopping", query, started=started,
                       error=trace.error_name(e))
        return []
    soup = BeautifulSoup(r.text, "html.parser")
    offers, seen = [], set()
    for card in soup.select("div.br-card"):
        a = card.select_one("a.br-titlelink")
        if not a:
            continue
        title = a.get_text(" ", strip=True)
        price_el = card.select_one(".pd-price") or card
        found = prices_in(price_el.get_text(" ", strip=True))
        if not title or not found:
            continue
        url = _abs(mw._decode_bing_url(a.get("href", "")))
        key = (title[:40], found[0], _seller_from_card(card))
        if key in seen:
            continue
        seen.add(key)
        offers.append({"title": title, "price": found[0],
                       "seller": _seller_from_card(card), "url": url,
                       "via": "bing_shop"})
        if len(offers) >= n:
            break
    # sponsored offer links carry offers the organic cards miss (incl. Amazon)
    for a in soup.select("a.br-offLink"):
        parts = [p.strip() for p in a.get_text(" | ", strip=True).split("|") if p.strip()]
        found = None
        title = ""
        for p in parts:
            if not title and "$" not in p and len(p) > 8:
                title = p
            pr = prices_in(p)
            if pr and found is None:
                found = pr[0]
        seller = "unknown"
        for p in reversed(parts):
            for s in KNOWN_SELLERS:
                if p.lower().startswith(s.lower()):
                    seller = s
                    break
            if seller != "unknown":
                break
        if not title or found is None:
            continue
        key = (title[:40], found, seller)
        if key in seen:
            continue
        seen.add(key)
        offers.append({"title": title, "price": found, "seller": seller,
                       "url": _abs(a.get("href", "")), "via": "bing_shop_ad"})
    trace.searched("bing shopping", query, offers, started=started,
                   error="" if r.status_code == 200
                   else f"HTTP {r.status_code}")
    return offers


# ------------------------------------------------- web price extraction ----

def extract_web_prices(text: str, url: str, spec: dict, limit: int = 3) -> list[dict]:
    """$ amounts whose surrounding context mentions the product."""
    out = []
    if not text or mw._looks_blocked(text):
        return out
    for m in PRICE_RE.finditer(text):
        v = parse_price(m.group(1))
        if v is None or not in_range(v, spec):
            continue
        ctx = text[max(0, m.start() - 140): m.end() + 60]
        if matches(ctx, spec):
            host = urlparse(url).netloc.replace("www.", "")
            out.append({"title": re.sub(r"\s+", " ", ctx).strip()[:160],
                        "price": v, "seller": host, "url": url,
                        "via": "web_page"})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- pipeline -

def run_shopping(question: str, spec: dict, use_cache: bool = True) -> dict:
    t0 = time.perf_counter()
    if use_cache:
        hit = mw._cache_get("q2", question)
        if hit is not None:
            hit["cache_hit"] = True
            hit["timings"]["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return hit

    subs = spec["sub_queries"]

    # fan-out: every sub-query hits the shop index AND web search in parallel.
    # NOTE: firing >~4 simultaneous Bing requests from one address makes Bing
    # serve variant/throttled pages with no offer cards (observed in
    # testing: 6 concurrent -> 2 offers total; sequential -> 60+). So shop
    # searches run in a narrow pool with one retry on an empty result.
    def shop_with_retry(sq):
        res = search_bing_shop(sq)
        if not res:
            time.sleep(1.0)
            res = search_bing_shop(sq)
        return res

    t = time.perf_counter()
    with ThreadPoolExecutor(max_workers=3) as ex:
        shop_offers = [o for lst in ex.map(shop_with_retry, subs) for o in lst]
    with ThreadPoolExecutor(max_workers=3) as ex:
        web_results = {sq: r for sq, r in zip(subs, ex.map(lambda s: mw.search(s, 3), subs))}
    search_ms = (time.perf_counter() - t) * 1000

    # fetch top web page per sub-query in parallel, extract matching prices
    targets, seen = [], set()
    for sq in subs:
        for r in web_results.get(sq, [])[:1]:
            if r["url"] not in seen:
                seen.add(r["url"])
                targets.append(r)
    t = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, len(targets))) as ex:
        texts = list(ex.map(lambda r: mw.fetch_extract(r["url"]), targets))
    web_offers = []
    for r, text in zip(targets, texts):
        web_offers += extract_web_prices(text, r["url"], spec)
    fetch_ms = (time.perf_counter() - t) * 1000

    # filter + dedupe + sort
    offers, seen = [], set()
    for o in shop_offers + web_offers:
        if not matches(o["title"], spec) or not in_range(o["price"], spec):
            continue
        key = (o["seller"].lower(), o["price"], _norm(o["title"])[:40])
        if key in seen:
            continue
        seen.add(key)
        offers.append(o)
    offers.sort(key=lambda o: o["price"])

    # Payload shaping: Bing redirect URLs run 200-700 chars each and would
    # eat the whole token budget (observed: budget trimming cut 60+ real
    # offers down to 2). So the payload carries compact records with a
    # `ref` index into a link table kept alongside the result — what an
    # LLM caller reads is title/price/seller; the full URL is one lookup.
    links = [o["url"] for o in offers]
    compact = [{"title": o["title"][:90], "price": o["price"],
                "seller": o["seller"], "via": o["via"], "ref": i}
               for i, o in enumerate(offers)]
    # Diversity-aware selection: a pure price-sort lets a swarm of cheap
    # marketplace ads (14 eBay listings at $120-127) fill every slot and
    # crowd out Amazon/Walmart/Best Buy entirely — observed in testing.
    # Take the cheapest offer per seller first, then fill by price.
    picked, seen_sellers = [], set()
    for o in compact:
        if o["seller"] not in seen_sellers:
            seen_sellers.add(o["seller"])
            picked.append(o)
    picked_ids = {id(o) for o in picked}
    picked += [o for o in compact if id(o) not in picked_ids]
    payload = {"question": question,
               "cheapest": compact[0] if compact else None,
               "offers": picked[:14]}
    while mw.est_tokens(json.dumps(payload)) > mw.TOKEN_BUDGET and len(payload["offers"]) > 1:
        payload["offers"].pop()

    total_ms = (time.perf_counter() - t0) * 1000
    result = {"question": question, "cache_hit": False, "sub_queries": subs,
              "payload": payload, "links": links,
              "payload_tokens_est": mw.est_tokens(json.dumps(payload)),
              "n_offers": len(payload["offers"]),
              "sellers": sorted({o["seller"] for o in payload["offers"]}),
              "timings": {"search_ms": round(search_ms, 1),
                          "fetch_extract_ms": round(fetch_ms, 1),
                          "total_ms": round(total_ms, 1)}}
    if use_cache:
        mw._cache_put("q2", question, result)
    return result


# ------------------------------------------- baseline price evaluation -----

def baseline_offers(context: str, spec: dict) -> list[dict]:
    """What prices could an LLM extract from the baseline's raw context?
    Sections are the search-results block + each fetched page (URL known)."""
    offers = []
    sections = re.split(r"\n--- PAGE \d+: .*?\((https?://[^)]+)\) ---\n", context)
    # sections: [search_block, url1, body1, url2, body2, ...]
    blocks = [(sections[0], "search_results")]
    for i in range(1, len(sections) - 1, 2):
        blocks.append((sections[i + 1], sections[i]))
    for text, url in blocks:
        for m in PRICE_RE.finditer(text or ""):
            v = parse_price(m.group(1))
            if v is None or not in_range(v, spec):
                continue
            ctx = text[max(0, m.start() - 140): m.end() + 60]
            if matches(ctx, spec):
                host = ("bing_search_snippets" if url == "search_results"
                        else urlparse(url).netloc.replace("www.", ""))
                offers.append({"price": v, "seller": host, "url": url,
                               "title": re.sub(r"\s+", " ", ctx).strip()[:120]})
    # dedupe near-identical
    uniq, seen = [], set()
    for o in sorted(offers, key=lambda o: o["price"]):
        key = (o["seller"], o["price"])
        if key not in seen:
            seen.add(key)
            uniq.append(o)
    return uniq
