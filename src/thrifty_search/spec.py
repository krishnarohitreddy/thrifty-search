"""
Rule-based product-spec builder for the `product_search` tool.

The POC benchmarks (benchmarks/run_bench2.py and run_bench3.py) used a hand-written spec per
question: {sub_queries, required, model_regex, class_any, exclude,
price_min, price_max, target_seller, canonical}. An MCP tool only gets
a free-text query, so this module derives an equivalent spec with the
same spirit as the POC's rule-based planner — deterministic string
work, no LLM call (in production this is exactly where an LLM planner
would slot in, as noted in hybrid.py's Part B).

What it extracts from the query text:
  - target seller      "on Amazon" / "at Walmart" / "from Best Buy"
  - explicit price cap "under $500" / "below $300" / "$200 or less"
  - the product phrase (question/filler words stripped)
  - a model token      WH-1000XM5, AF101, 10281 -> model_regex
  - a product category (small table: headphones, TV, vacuum, ...) ->
    class tokens, accessory exclusions and a sane price band
"""

import re

FILLER = {
    "what", "is", "the", "a", "an", "of", "for", "me", "find", "show",
    "get", "buy", "please", "current", "currently", "cheapest", "cheap",
    "best", "lowest", "price", "prices", "cost", "much", "does", "do",
    "i", "can", "where", "right", "now", "today", "under", "over",
    "with", "and", "or", "near", "online", "deal", "deals", "sale",
    "shop", "shopping", "compare", "across", "retailers", "retailer",
    "stores", "store", "any", "good",
}

SELLER_RE = re.compile(
    r"\b(?:on|at|from)\s+(amazon|walmart|target|best\s?buy|ebay|costco|"
    r"newegg|home\s?depot|wayfair|lowes|lowe's)\b", re.I)
_AMOUNT = r"(\d[\d,]*(?:\.\d{1,2})?)"
# A bare "max" needs a "$": "Pro Max 256GB" is a model, not a price cap. Without
# a "$", a number followed by a unit ("under 15 inch") is a size.
CAP_RE = re.compile(
    r"\b(?:(?:(?:under|below|less than|up to|budget(?:\s+of)?|max(?:imum)?(?:\s+of)?)"
    r"\s*\$|max(?:imum)? price(?:\s+of)?\s*\$?)\s*" + _AMOUNT +
    r"|(?:under|below|less than|budget(?:\s+of)?)\s+(?=\d))"
    r"(?(1)|(\d[\d,]*(?:\.\d{1,2})?)(?![\d.,]*\s*(?:gb|tb|inch|in\b|\"|mm|cm|lbs?\b|"
    r"oz|qt|quart|w\b|watts?|hz|mah|v\b|hours?|years?|months?)))", re.I)
CAP2_RE = re.compile(
    r"\$\s*" + _AMOUNT + r"\s*(?:or less|or under|or below|max(?:imum)?\b|budget\b)", re.I)


def cap_value(match: re.Match[str]) -> float:
    """The dollar amount of a CAP_RE or CAP2_RE match."""
    return float(next(g for g in match.groups() if g).replace(",", ""))

# category key phrases -> (class_any, exclude, price_min, price_max)
CATEGORIES = [
    (("airpods", "earbuds", "earbud"),
     ["earbuds", "wireless", "generation", "gen", "magsafe"],
     ["tips", "strap", "skin", "lanyard"],
     20, 600),
    (("headphones", "headphone"),
     ["headphone", "headphones", "wireless", "earbuds"],
     ["case", "cover", "earpad", "ear pad", "cushion", "strap"],
     25, 1000),
    (("television", " tv"),
     ["tv", "television", "uhd", "4k", "2160p", "qled", "oled"],
     ["mount", "stand", "soundbar", "antenna", "remote", "bezel"],
     80, 5000),
    (("vacuum",),
     ["vacuum", "cordless", "stick"],
     ["filter", "battery", "charger", "dock", "attachment",
      "brush head", "crevice", "wall mount", "parts"],
     40, 1500),
    (("air fryer", "fryer"),
     ["airfryer", "fryer"],
     ["liner", "basket", "rack", "cookbook", "cover"],
     25, 600),
    (("laptop", "notebook"),
     ["laptop", "notebook"],
     ["bag", "sleeve", "skin", "screen protector"],
     150, 5000),
    (("smartwatch", "watch"),
     ["watch", "smartwatch"],
     ["band", "strap", "screen protector"],
     25, 2000),
    (("sneakers", "sneaker", "shoes", "shoe"),
     ["shoes", "shoe", "sneakers", "sneaker", "running"],
     ["laces", "socks", "insole", "cleaner"],
     20, 600),
    (("iphone", "smartphone", "phone"),
     ["phone", "smartphone", "iphone", "galaxy", "pixel"],
     ["case", "cover", "screen protector", "cable"],
     50, 2500),
    (("tablet", "ipad"),
     ["tablet", "ipad"],
     ["case", "cover", "stylus", "screen protector"],
     50, 2500),
    (("monitor",),
     ["monitor", "display"],
     ["mount", "arm", "cable"],
     50, 3000),
]

GENERIC_EXCLUDES = ["for parts", "empty box", "box only", "gift card",
                    "ebook", "kindle edition"]
GENERIC_BAND = (1, 100000)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def build_spec(query: str) -> dict:
    """Free-text product query -> hybrid pipeline spec dict."""
    q = " ".join(query.strip().rstrip("?").split())
    low = q.lower()

    target = None
    m = SELLER_RE.search(low)
    if m:
        target = re.sub(r"\s+", " ", m.group(1).lower())

    cap = None
    m = CAP_RE.search(low) or CAP2_RE.search(low)
    if m:
        cap = cap_value(m)

    # product phrase: drop the seller/cap phrases, then filler words
    phrase = SELLER_RE.sub(" ", q)
    phrase = CAP_RE.sub(" ", phrase)
    phrase = CAP2_RE.sub(" ", phrase)
    tokens = [t for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-']*", phrase)
              if t.lower() not in FILLER]
    if not tokens:                      # degenerate query: keep it whole
        tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-']*", q)
    product = " ".join(tokens)
    plow = " " + product.lower() + " "

    class_any, excludes, pmin, pmax = None, list(GENERIC_EXCLUDES), \
        GENERIC_BAND[0], GENERIC_BAND[1]
    cat_word = None
    for keys, cls, exc, lo_, hi_ in CATEGORIES:
        if any(k in plow for k in keys):
            class_any, excludes, pmin, pmax = cls, list(exc), lo_, hi_
            cat_word = keys[0].strip()
            break
    if cap is not None:
        pmax = cap
        if class_any is None:
            pmin = max(1, round(0.2 * cap))

    # model token: a token mixing letters and digits (WH-1000XM5, AF101)
    # or a bare set number of 4+ digits (10281)
    model_regex = None
    for t in tokens:
        n = _norm(t)
        if (re.fullmatch(r"[a-z]+\d+[a-z0-9]*", n) and len(n) >= 4) or \
           (n.isdigit() and len(n) >= 4):
            model_regex = re.escape(n)
            break

    # required tokens: the brand (first token) plus, when there is no
    # model regex to lean on, the remaining non-category product tokens
    required = [tokens[0]]
    if model_regex is None:
        for t in tokens[1:]:
            if cat_word and t.lower().rstrip("s") == cat_word.rstrip("s"):
                continue
            if len(required) < 3:
                required.append(t)

    subs = [product, f"{product} price"]
    subs.append(f"{product} {target}" if target else f"buy {product}")
    subs = list(dict.fromkeys(s for s in subs if s.strip()))[:3]

    spec = {"sub_queries": subs,
            "required": required,
            "exclude": excludes,
            "price_min": pmin, "price_max": pmax,
            "canonical": product}
    if model_regex:
        spec["model_regex"] = model_regex
    if class_any:
        spec["class_any"] = class_any
    if target:
        spec["target_seller"] = target
    return spec
