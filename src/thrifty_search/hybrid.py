"""
Round 3 — HYBRID price-finding pipeline.

Goal: find the best price across sellers with deterministic and
non-deterministic stages. Round 2 (shopping.py) found prices but could
not TRUST them: a $110 "Apple" AirPods listing, a $197.99 TV *bezel*
crowned as a TV, a $101.59 Dyson outlier, no-name brands winning
constraint questions. Round 3 rebuilds price-finding as an explicit
hybrid with a visible stage boundary:

  PART A — DETERMINISTIC stages. Same input -> same output, always.
    Pure functions, unit-tested, total-order sorts (no tie ever broken
    by iteration order), shuffle-invariant picks. The "best price"
    DECISION lives here and only here:
      A1 normalize_offer      currency/price parsing, title cleanup
      A2 spec_match           model-number regex + required/class tokens
      A3 hard_filter          price sanity bands, accessory/part keyword
                              exclusion (title AND seller), dedup
      A4 deterministic_pick   min by (price, seller, title) among a set

  PART B — NON-DETERMINISTIC stages (judgment under messiness).
    *** STAND-IN NOTICE *** No LLM is called here: this layer is implemented as scored fuzzy/heuristic judgment.
    It is labelled non-deterministic because its SEMANTICS are judgment
    (similarity, plausibility, trust), not exact rules — in production
    each function here is exactly where an LLM call would slot in
    (fuzzy product identity, listing-quality verdict, query reformulation).
    The heuristic code itself happens to be repeatable; an LLM's would
    not be, which is why the architecture keeps every FINAL decision in
    Part A: Part B only ANNOTATES offers (score + flags), Part A picks.
      B1 fuzzy_similarity     title vs canonical product (variants,
                              misspellings, truncated titles)
      B2 quality_score        condition signals (used/refurb/open-box),
                              seller-type signals (first-party retailer
                              vs marketplace/aggregator/B2B), cluster
                              outlier detection vs first-party median
      B3 expand_queries       variant sub-queries when pass 1 is junk

  PART C — pipeline wiring: intake (fan-out, reused from round 2)
    -> A1/A2/A3 -> B1/B2 annotate -> quality gate -> A4 picks
    -> payload shows BOTH the raw cheapest (ungated, round-2 style)
       and the best TRUSTED price, so the trust layer's effect is
       visible side by side.

Prices count only if present in fetched content (same rule as round 2).
"""

import base64
import difflib
import json
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, unquote, urlparse

from . import middleware as mw
from . import shopping
from . import trace

# ======================================================================
# PART A — DETERMINISTIC STAGES (pure functions; unit-tested)
# ======================================================================

_PRICE_TOKEN = re.compile(r"\$?\s?(\d{1,3}(?:,\d{3})*(?:\.\d{2})|\d+(?:\.\d{2})?)")


def normalize_price(raw) -> float | None:
    """A1: any price-ish input -> float USD, or None. Deterministic."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return round(float(raw), 2)
    m = _PRICE_TOKEN.search(str(raw))
    if not m:
        return None
    try:
        return round(float(m.group(1).replace(",", "")), 2)
    except ValueError:
        return None


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def destination_domain(url: str) -> str | None:
    """A1: where does this offer link ACTUALLY go? Bing ad click-throughs
    (bing.com/aclick?u=a<base64>) carry the real destination inside the
    `u` parameter; decode it. Direct retailer URLs speak for themselves.
    Bing productdetails pages have no destination -> None (unverifiable).
    Pure string work — deterministic. This matters because the round-3
    runs showed the index's seller STRING is an attack surface: ads
    attributed to 'Dyson'/'Apple' whose click-through lands on Temu or
    PricePretzel, and a swarm of them drags the 'first-party' price
    median down until junk looks normal."""
    if not url:
        return None
    try:
        u = urlparse(url)
        host = u.netloc.replace("www.", "")
        if "bing.com" not in host:
            return host or None
        raw = (parse_qs(u.query).get("u") or [""])[0]
        if not raw:
            return None
        # The whole `u` value is the base64 payload (it merely STARTS
        # with 'a' because "https" encodes that way — an earlier version
        # of this function stripped the 'a' as a "prefix" and silently
        # decoded nothing; the unit test had encoded the same wrong
        # assumption). Try the value as-is, then the a1/a-prefixed
        # variants other Bing link types use.
        candidates = [raw]
        if raw.startswith("a1"):
            candidates.append(raw[2:])
        if raw.startswith("a"):
            candidates.append(raw[1:])
        for cand in candidates:
            try:
                decoded = base64.urlsafe_b64decode(
                    cand + "=" * (-len(cand) % 4)).decode("utf-8", "ignore")
                dest = unquote(decoded)
                if dest.startswith("http"):
                    return urlparse(dest).netloc.replace("www.", "") or None
            except Exception:
                continue
        return None
    except Exception:
        return None


def normalize_offer(o: dict) -> dict | None:
    """A1: canonical offer shape; None if it has no usable price."""
    price = normalize_price(o.get("price"))
    if price is None:
        return None
    url = o.get("url", "")
    return {"title": re.sub(r"\s+", " ", str(o.get("title", ""))).strip(),
            "price": price,
            "seller": str(o.get("seller", "unknown")).strip() or "unknown",
            "url": url,
            "dest_domain": destination_domain(url),
            "via": o.get("via", "")}


def spec_match(title: str, spec: dict) -> bool:
    """A2: exact spec matching. All of:
      - every required token present (normalized substring)
      - model regex hits (if the spec defines one) — e.g. WH-1000XM5,
        AF101, 10281, Dyson V8/V10/... model numbers
      - at least one product-CLASS token present (if defined) — a TV
        must say tv/uhd/4k/...; a brand name alone is NOT a class.
        (This is the rule that kills the Samsung Frame *bezel*: its
        title has the brand and the size but no TV class token.)
    """
    t = _norm(title)
    if any(_norm(k) not in t for k in spec.get("required", [])):
        return False
    rx = spec.get("model_regex")
    if rx and not re.search(rx, t):
        return False
    cls = spec.get("class_any")
    if cls and not any(_norm(k) in t for k in cls):
        return False
    feat = spec.get("feature_any")
    if feat and not any(_norm(k) in t for k in feat):
        return False
    return True


def hard_filter(offers: list[dict], spec: dict) -> tuple[list[dict], list[dict]]:
    """A3: returns (kept, rejected[{offer, reason}]). Reasons are stable
    strings so rejections are auditable and testable. Checks, in order:
    spec match -> price sanity band -> accessory/part exclusion applied
    to title AND seller (round 2 checked the title only, which is how
    Etsy/Giftly gift cards survived the hotel question) -> dedup by
    (product signature, seller) keeping the lowest price."""
    kept, rejected, seen = [], [], {}
    lo, hi = spec.get("price_min", 0), spec.get("price_max", 1e18)
    excludes = [x.lower() for x in spec.get("exclude", [])]
    seller_excludes = [x.lower() for x in spec.get("seller_exclude", [])]
    for o in offers:
        if not spec_match(o["title"], spec):
            rejected.append({"offer": o, "reason": "spec_mismatch"})
            continue
        if not (lo <= o["price"] <= hi):
            rejected.append({"offer": o, "reason": "price_out_of_band"})
            continue
        low_t, low_s = o["title"].lower(), o["seller"].lower()
        if any(x in low_t for x in excludes):
            rejected.append({"offer": o, "reason": "accessory_or_junk_keyword"})
            continue
        if any(x in low_s for x in seller_excludes):
            rejected.append({"offer": o, "reason": "excluded_seller"})
            continue
        key = (_norm(o["title"])[:40], o["seller"].lower())
        if key in seen:
            prev = seen[key]
            if o["price"] < prev["price"]:
                rejected.append({"offer": prev, "reason": "duplicate_higher_price"})
                kept.remove(prev)
                seen[key] = o
                kept.append(o)
            else:
                rejected.append({"offer": o, "reason": "duplicate_higher_price"})
            continue
        seen[key] = o
        kept.append(o)
    return kept, rejected


def deterministic_pick(offers: list[dict]) -> dict | None:
    """A4: THE decision. Min by a total order (price, seller, title) —
    no ties, no iteration-order dependence, shuffle-invariant."""
    if not offers:
        return None
    return min(offers, key=lambda o: (o["price"], o["seller"].lower(),
                                      _norm(o["title"])))


def deterministic_core(offers: list[dict], spec: dict) -> dict:
    """Part A only: normalize -> filter -> raw pick (round-2 behaviour,
    but exact). Used by the repeatability proof."""
    normed = [n for n in (normalize_offer(o) for o in offers) if n]
    kept, rejected = hard_filter(normed, spec)
    return {"kept": kept, "rejected": rejected,
            "raw_cheapest": deterministic_pick(kept)}


# ======================================================================
# PART B — NON-DETERMINISTIC STAGES (judgment layer)
# *** STAND-IN: scored heuristics standing in for LLM judgment. ***
# In production an LLM would do B1 (is this the same product?),
# B2 (is this listing genuine/new/trustworthy?) and B3 (reformulate
# the query). Here they are fuzzy scorers — same spirit, no API key.
# ======================================================================

# Seller tiers (normalized-name substring match).
TIER1_SELLERS = ["amazon", "walmart", "best buy", "bestbuy", "target",
                 "costco", "newegg", "macy", "kohl", "lego", "dyson",
                 "sony", "ninja", "samsung", "tcl", "apple", "qvc",
                 "hsn", "lowe", "home depot", "adorama", "b&h",
                 "crutchfield", "abt", "bj", "wayfair", "staples",
                 "officedepot", "gamestop", "verizon", "att", "tmobile"]
MARKETPLACE_SELLERS = ["ebay", "alibaba", "aliexpress", "pricepretzel",
                       "unknown", "aisle", "accessory", "belmont",
                       "etsy", "giftly", "giftory", "temu", "wish"]
B2B_SELLERS = ["alibaba", "globalsources", "dhgate", "made-in-china"]
CONDITION_WORDS = ["used", "refurbished", "refurb", "open-box", "open box",
                   "pre-owned", "preowned", "for parts", "body only",
                   "renewed"]  # note: "renewed" is Amazon's refurb label
RECOGNIZED_BRANDS = ["dyson", "sony", "ninja", "lego", "apple", "samsung",
                     "tcl", "lg", "hisense", "vizio", "onn", "wyze",
                     "roborock", "shark", "irobot", "eufy", "dreame",
                     "insignia", "toshiba", "philips", "bose", "jbl",
                     "anker", "kitchenaid", "instant", "keurig"]

TRUST_THRESHOLD = 50


def _seller_tier(seller: str) -> str:
    s = seller.lower()
    if any(x in s for x in B2B_SELLERS):
        return "b2b"
    if any(x in s for x in TIER1_SELLERS):
        return "tier1"
    if any(x in s for x in MARKETPLACE_SELLERS):
        return "marketplace"
    return "unknown"


# Verified-destination tiers: when the click-through domain is known it
# outranks the seller STRING the index claims (see destination_domain).
DOMAIN_TIERS = {"apple.com": "tier1", "amazon.com": "tier1",
                "walmart.com": "tier1", "bestbuy.com": "tier1",
                "target.com": "tier1", "dyson.com": "tier1",
                "sony.com": "tier1", "sharkninja.com": "tier1",
                "lego.com": "tier1", "samsung.com": "tier1",
                "tcl.com": "tier1", "qvc.com": "tier1", "hsn.com": "tier1",
                "lowes.com": "tier1", "homedepot.com": "tier1",
                "newegg.com": "tier1", "macys.com": "tier1",
                "kohls.com": "tier1", "costco.com": "tier1",
                "abt.com": "tier1", "staples.com": "tier1",
                "wayfair.com": "tier1", "roborock.com": "tier1",
                "wyze.com": "tier1",
                "ebay.com": "marketplace", "temu.com": "marketplace",
                "aliexpress.com": "marketplace",
                "pricepretzel.com": "marketplace", "etsy.com": "marketplace",
                "giftly.com": "marketplace", "giftory.com": "marketplace",
                "alibaba.com": "b2b"}


def effective_tier(offer: dict) -> tuple[str, str | None]:
    """(tier, verified_domain). The decoded destination domain, when
    known, decides the tier; the claimed seller string is the fallback."""
    dom = offer.get("dest_domain")
    if dom:
        for d, t in DOMAIN_TIERS.items():
            if dom == d or dom.endswith("." + d):
                return t, dom
    return _seller_tier(offer["seller"]), None


def fuzzy_similarity(title: str, canonical: str) -> float:
    """B1: 0..1 similarity between an offer title and the canonical
    product name — token overlap blended with sequence similarity, so
    variants/misspellings/truncations score high and wrong products
    score low. (LLM slot: true product-identity judgment.)"""
    a, b = _norm(title), _norm(canonical)
    if not a or not b:
        return 0.0
    toks_a = set(re.findall(r"[a-z]+|\d+", title.lower()))
    toks_b = set(re.findall(r"[a-z]+|\d+", canonical.lower()))
    overlap = len(toks_a & toks_b) / max(1, len(toks_b))
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    return round(0.7 * overlap + 0.3 * seq, 3)


def cluster_stats(offers: list[dict]) -> dict:
    """Price-cluster context for outlier detection: overall median and
    the first-party (tier-1 seller) median — the price the product
    actually trades at through real retailers."""
    prices = [o["price"] for o in offers]
    vt1 = [o["price"] for o in offers
           if effective_tier(o)[0] == "tier1" and effective_tier(o)[1]]
    ct1 = [o["price"] for o in offers if effective_tier(o)[0] == "tier1"]
    # Reference price = median of DOMAIN-VERIFIED first-party offers
    # when at least two exist: unverifiable claimed-first-party offers
    # don't get to set the reference (a swarm of them at $110-150 is
    # exactly how the AirPods cluster poisoned the median in round 3's
    # first runs). Fall back to the claimed first-party median, and
    # say which one was used.
    if len(vt1) >= 2:
        med, verified = statistics.median(vt1), True
    elif ct1:
        med, verified = statistics.median(ct1), False
    else:
        med, verified = None, False
    return {"median_all": statistics.median(prices) if prices else None,
            "median_tier1": med, "median_tier1_verified": verified,
            "n_tier1": len(ct1)}


def quality_score(offer: dict, stats: dict) -> tuple[int, list[str]]:
    """B2: listing-quality judgment -> (score, flags). An offer is
    TRUSTED at score >= TRUST_THRESHOLD. Signals:
      + seller is a first-party retailer / brand store
      - marketplace / aggregator / unattributed seller
      - B2B wholesale seller (not a consumer offer at all)
      + organic shopping-index card (sponsored-ad seller attribution
        is weaker — round 2's $139 'Sony' came via an ad link)
      + recognized product brand in the title
      - condition words: used / refurbished / open-box / for parts
      - price implausibly below the first-party cluster median
        (clone/used/misattributed-listing signature)
    (LLM slot: genuine listing-quality verdict — condition, seller
    reputation, too-good-to-be-true judgment in prose.)"""
    score, flags = 50, []
    tier, dom = effective_tier(offer)
    claimed = _seller_tier(offer["seller"])
    verified = dom is not None
    if claimed == "tier1" and dom and tier in ("marketplace", "b2b"):
        # The index SAID a first-party store; the link goes to a
        # marketplace. Attribution fraud — the strongest junk signal
        # the round-3 runs found.
        score -= 15
        flags.append(f"seller_misattribution:{dom}")
    if tier == "tier1":
        if verified:
            score += 25
        else:
            # Claimed first-party, but the link can't prove it
            # (Bing productdetails page). Half credit — round 3 showed
            # unverifiable 'Apple'/'Dyson' attributions are wrong
            # often enough that they can't carry full trust.
            score += 10
            flags.append("seller_unverified")
    elif tier == "b2b":
        score -= 45
        flags.append("b2b_wholesale_seller")
    else:
        score -= 25
        flags.append(f"{tier}_seller")
    if offer.get("via") == "bing_shop":
        score += 10
    t = offer["title"].lower()
    if any(b in t for b in RECOGNIZED_BRANDS):
        score += 15
    for w in CONDITION_WORDS:
        if w in t:
            score -= 40
            flags.append(f"condition:{w}")
            break
    med = stats.get("median_tier1")
    if med:
        ratio = offer["price"] / med
        if ratio < 0.45:
            score -= 55
            flags.append(f"price_outlier:{ratio:.2f}x_first_party_median")
        elif ratio < 0.60:
            score -= 30
            flags.append(f"price_discount:{ratio:.2f}x_first_party_median")
        if not verified and claimed == "tier1" and ratio < 0.60:
            # Unverifiable seller identity AND a too-good price: the
            # exact shape of the fake-'Apple' organic cards.
            score -= 20
            flags.append("unverified_seller_at_discount")
    return score, flags


def annotate(offers: list[dict], canonical: str) -> list[dict]:
    """B1+B2: attach similarity, quality score, flags, trusted bit."""
    stats = cluster_stats(offers)
    out = []
    for o in offers:
        s, flags = quality_score(o, stats)
        out.append({**o, "similarity": fuzzy_similarity(o["title"], canonical),
                    "quality": s, "flags": flags,
                    "trusted": s >= TRUST_THRESHOLD})
    return out


def expand_queries(question: str, spec: dict, reason: str) -> list[str]:
    """B3: variant sub-queries when pass 1 returned junk — brand+model
    only, a 'buy <product> price' phrasing, and the canonical name.
    (LLM slot: true query reformulation.)"""
    canon = spec.get("canonical", question)
    variants = [f"{canon} price", f"buy {canon}"]
    req = " ".join(spec.get("required", []))
    if req:
        variants.append(req)
    seen, out = set(spec.get("sub_queries", [])), []
    for v in variants:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out[:2]


# ======================================================================
# PART C — PIPELINE (intake reuses round 2's fan-out; decisions in A)
# ======================================================================

PAGE_CHARS = 6000   # page text searched for prices


def _intake(sub_queries: list[str], spec: dict) -> tuple[list[dict], dict]:
    """Fan-out intake, same shape as shopping.run_shopping: shop index
    (narrow pool + retry; Bing throttles >~4 concurrent) + top web page
    per sub-query with price extraction. Returns (raw offers, timings)."""
    t = time.perf_counter()

    def shop_with_retry(sq):
        res = shopping.search_bing_shop(sq)
        if not res:
            time.sleep(1.0)
            res = shopping.search_bing_shop(sq)
        return res

    with ThreadPoolExecutor(max_workers=3) as ex:
        shop_offers = [o for lst in ex.map(trace.carry(shop_with_retry),
                                         sub_queries)
                       for o in lst]
    with ThreadPoolExecutor(max_workers=3) as ex:
        web_results = {sq: r for sq, r in
                       zip(sub_queries, ex.map(
                           trace.carry(lambda s: mw.search(s, 3)),
                           sub_queries))}
    search_ms = (time.perf_counter() - t) * 1000

    targets, seen = [], set()
    for sq in sub_queries:
        for r in web_results.get(sq, [])[:1]:
            if r["url"] not in seen:
                seen.add(r["url"])
                targets.append(r)
    t = time.perf_counter()
    web_offers, page_chars = [], []
    if targets:
        with ThreadPoolExecutor(max_workers=len(targets)) as ex:
            texts = list(ex.map(
                trace.carry(lambda r: mw.fetch_extract(
                    r["url"], mw.BROWSED_PAGE_CHARS)),
                targets))
        for r, full in zip(targets, texts):
            text = full[:PAGE_CHARS]
            web_offers += _web_prices(text, r["url"], spec)
            page_chars.append(0 if mw._looks_blocked(text) else len(full))
    fetch_ms = (time.perf_counter() - t) * 1000
    return shop_offers + web_offers, {"search_ms": round(search_ms, 1),
                                      "fetch_extract_ms": round(fetch_ms, 1),
                                      "page_chars": page_chars}


def _web_prices(text: str, url: str, spec: dict, limit: int = 3) -> list[dict]:
    """Prices on a fetched page whose surrounding context spec-matches
    (round 2's extract_web_prices, re-pointed at Part A matching)."""
    out = []
    if not text or mw._looks_blocked(text):
        return out
    from urllib.parse import urlparse
    for m in shopping.PRICE_RE.finditer(text):
        v = shopping.parse_price(m.group(1))
        if v is None:
            continue
        ctx = text[max(0, m.start() - 140): m.end() + 60]
        if spec_match(ctx, spec):
            out.append({"title": re.sub(r"\s+", " ", ctx).strip()[:160],
                        "price": v,
                        "seller": urlparse(url).netloc.replace("www.", ""),
                        "url": url, "via": "web_page"})
        if len(out) >= limit:
            break
    return out


def run_core(offers: list[dict], spec: dict) -> dict:
    """The full hybrid core on an already-fetched offer list:
    A (filter) -> B (annotate) -> A (picks). Pure given the offers —
    this is what the repeatability proof runs twice."""
    det = deterministic_core(offers, spec)
    kept = annotate(det["kept"], spec.get("canonical", ""))
    trusted = [o for o in kept if o["trusted"]]
    target = spec.get("target_seller")
    target_pick = None
    if target:
        at = [o for o in kept if target in o["seller"].lower()]
        target_pick = deterministic_pick(at)
    return {"raw_cheapest": det["raw_cheapest"],
            "trusted_pick": deterministic_pick(trusted),
            "target_pick": target_pick,
            "offers": kept, "rejected": det["rejected"],
            "n_trusted": len(trusted)}


def run_hybrid(question: str, spec: dict) -> dict:
    """Live pipeline: intake -> core -> (B3 expansion + one re-run if
    the trust gate found <2 trusted offers) -> token-budgeted payload
    showing raw cheapest AND trusted pick side by side."""
    t0 = time.perf_counter()
    raw, timings = _intake(spec["sub_queries"], spec)
    page_chars = timings.pop("page_chars", [])
    core = run_core(raw, spec)
    expanded = []
    if core["n_trusted"] < 2:
        expanded = expand_queries(question, spec, "few_trusted")
        if expanded:
            raw2, t2 = _intake(expanded, spec)
            page_chars += t2.pop("page_chars", [])
            core2 = run_core(raw + raw2, spec)
            if core2["n_trusted"] > core["n_trusted"]:
                core = core2
                timings = {k: round(timings.get(k, 0) + t2.get(k, 0), 1)
                           for k in ("search_ms", "fetch_extract_ms")}
    total_ms = (time.perf_counter() - t0) * 1000

    trusted_sorted = sorted((o for o in core["offers"] if o["trusted"]),
                            key=lambda o: (o["price"], o["seller"].lower()))
    compact = [{"title": o["title"][:80], "price": o["price"],
                "seller": o["seller"], "quality": o["quality"],
                "flags": o["flags"]}
               for o in trusted_sorted[:8]]
    payload = {"question": question,
               "trusted_pick": _pick_view(core["trusted_pick"]),
               "raw_cheapest_untrusted_gate_off": _pick_view(core["raw_cheapest"]),
               "target_seller_pick": _pick_view(core["target_pick"]),
               "trusted_offers": compact}
    while mw.est_tokens(json.dumps(payload)) > mw.TOKEN_BUDGET and \
            len(payload["trusted_offers"]) > 1:
        payload["trusted_offers"].pop()
    return {"question": question, "core": core, "payload": payload,
            "payload_tokens_est": mw.est_tokens(json.dumps(payload)),
            "browsing_tokens": mw.browsing_tokens(page_chars),
            "expanded_queries": expanded,
            "timings": {**timings, "total_ms": round(total_ms, 1)}}


def _pick_view(o: dict | None) -> dict | None:
    if o is None:
        return None
    return {"title": o["title"][:80], "price": o["price"],
            "seller": o["seller"],
            **({"quality": o["quality"], "flags": o["flags"]}
               if "quality" in o else {})}
