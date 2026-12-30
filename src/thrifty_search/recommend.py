"""Category requests ("best X under $N"): tell them apart and rank listings.

Ranking uses only what Google Shopping reports (rating, rating count, price,
seller name). Nothing here is tested or verified.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from typing import Any

from . import price_rules as rules
from . import price_sellers as sellers

TOP_N = 3
MIN_REVIEWS = 10
MIN_RATING = 3.8

NOUNS = frozenset(
    """headphone earbud speaker soundbar tv television monitor laptop chromebook
    tablet phone smartphone camera drone console keyboard mouse webcam microphone
    router printer projector charger watch smartwatch tracker ereader ssd drive
    vacuum mop purifier humidifier dehumidifier heater fan conditioner thermostat
    fryer airfryer blender mixer toaster microwave oven kettle grinder cooker pot
    pan skillet knife cookware dishwasher refrigerator fridge freezer washer dryer
    coffee espresso juicer cooler tumbler bottle grill smoker
    chair desk table sofa couch mattress pillow bed frame shelf bookshelf dresser
    lamp light rug curtain blanket sheet towel
    shoe sneaker boot sandal jacket coat hoodie jean pant short shirt dress sock
    legging clog seat pitcher battery batteries backpack bag suitcase luggage wallet sunglasses
    treadmill bike bicycle scooter dumbbell kettlebell rower elliptical mat
    tent kayak paddleboard binoculars flashlight hammock chainsaw mower trimmer
    blower generator drill saw wrench toolbox ladder
    toothbrush flosser razor shaver trimmer clipper straightener curler
    sunscreen moisturizer shampoo perfume cologne serum
    toy lego puzzle game doll stroller carseat crib monitor bottle diaper
    feeder litter leash crate dog cat
    guitar piano telescope microscope
    tire dashcam gift stand case cover band filter cable""".split()
)
BRANDS = frozenset(
    """sony bose apple airpods samsung galaxy jbl sennheiser anker soundcore beats
    lg tcl hisense vizio roku panasonic sharp toshiba amazon kindle google pixel
    iphone ipad macbook dell hp lenovo asus acer msi razer corsair logitech keychron
    canon nikon fujifilm gopro dji garmin fitbit microsoft xbox playstation nintendo
    meta sonos dyson shark ninja irobot roomba roborock eufy levoit coway honeywell
    breville cuisinart kitchenaid vitamix keurig nespresso instant hamilton oster
    philips braun oralb sonicare waterpik yeti stanley hydroflask weber traeger
    dewalt milwaukee makita ryobi bosch craftsman nike adidas brooks asics hoka
    newbalance skechers crocs levis patagonia columbia carhartt northface
    lego graco chicco britax petsafe herman steelcase ikea casper purple tempur
    brita pur birkenstock oakley crocs theragun therabody peloton schwinn bowflex toro greenworks ego husqvarna""".split()
)
# Words that describe a kind of product without naming one.
_DESCRIPTORS = frozenset(
    """a an the and or for with in of to on wireless wired cordless bluetooth
    electric smart portable small large big mini compact lightweight quiet noise
    canceling cancelling gaming mechanical ergonomic standing office home travel
    kids kid adult adults men mens women womens baby toddler senior seniors
    waterproof rechargeable outdoor indoor running hiking walking training gym
    kitchen air robot stick upright handheld stand power hair pet memory foam
    foldable adjustable digital manual automatic stainless steel cast iron
    over ear open new 4k hd uhd qled oled led mesh wifi car sleeping massage
    water resistance yoga exercise action security dash mirrorless single serve
    set holder inch board newborn infant family replacement aa aaa pack
    hardcover paperback""".split()
)
# Only these rewrites are made. Any other unfamiliar word may be a brand
# ("Brita" is not a misspelled "Britax"), so similarity matching is not used.
_TYPOS = {
    "hedphones": "headphones", "headfones": "headphones", "headphnes": "headphones",
    "earbudz": "earbuds", "wireles": "wireless", "wirless": "wireless",
    "bluetooh": "bluetooth", "blutooth": "bluetooth", "runing": "running",
    "vaccum": "vacuum", "vacum": "vacuum", "labtop": "laptop", "laptob": "laptop",
    "moniter": "monitor", "keybord": "keyboard", "matress": "mattress",
    "blendar": "blender", "chiar": "chair", "speker": "speaker", "camra": "camera",
    "samsnug": "samsung", "samung": "samsung", "sonny": "sony", "logitec": "logitech",
}
_STOPWORDS = frozenset("a an the and or for with in of to on by from who that".split())
_ACCESSORY_NOUNS = frozenset(
    """case cases cover charger cable adapter filter filters strap band tips liner
    liners sleeve holder mount protector cartridge cartridges refill refills pads""".split()
)
_BOOK_FORMATS = frozenset(("hardcover", "paperback", "hardback"))
_LINES = ("apple tv", "echo dot", "echo show", "fire tv stick")
_UNIT_TOKEN = re.compile(
    r"\d+(\.\d+)?(k|p|g|gb|tb|mm|cm|m|in|inch|oz|qt|l|ml|w|hz|mah|v|pk|pack|ct|"
    r"count|ft|lb|lbs|x|ah|s?t|nd|rd|th)"
)
_INTENT_DROP = frozenset(
    """best top good great cheap cheapest affordable budget inexpensive recommend
    recommended recommendation recommendations rated highest me my find show what
    whats which is are should i buy get please can you need want looking price
    prices deal deals some any one ones option options""".split()
)
_STRONG = re.compile(r"\b(best|top|good|great|recommend\w*|which|should|rated)\b")
_VALUE = re.compile(r"\b(cheap\w*|affordable|budget|inexpensive)\b")
_PRICE_PHRASE = re.compile(
    r"\b(best|cheapest|lowest|good)\s+(price|prices|deal|deals)(\s+(for|on|of))?\b"
)
_NOT_A_MODEL = re.compile(
    r"\b\d+[\s-]*(year|yr|month)s?([\s-]*olds?)?\b|\b\d[\s-]in[\s-]\d\b|"
    r"\b(4k|8k|5g|2k|3d|1080p|1440p|720p|\d+[\s-]?(people|person|player|cup|"
    r"burner|drawer|piece|ft|feet|foot|lbs?|sq ft))\b"
)
_DEVICES_WITH_ACCESSORIES = frozenset(
    "laptop phone iphone ipad tablet camera tv monitor watch console headphone".split()
)


def _singular(word: str) -> str:
    for candidate in (word, word[:-2] if word.endswith("es") else word, word[:-1]):
        if candidate in NOUNS:
            return candidate
    return word


def fix_spelling(text: str) -> str:
    """Correct the few misspellings known to be safe."""
    return " ".join(_TYPOS.get(word.lower(), word) for word in text.split())


@dataclass(frozen=True)
class Category:
    """A request for a kind of product rather than one product."""

    product: str
    noun: str | None
    brands: tuple[str, ...]
    value: bool
    extras: tuple[str, ...] = ()
    fits: tuple[str, ...] = ()
    compatible: str | None = None


def _is_generic(word: str) -> bool:
    return (
        word in _DESCRIPTORS
        or word in _STOPWORDS
        or word in _COLORS
        or _singular(word) in NOUNS
    )


def _is_code(token: str) -> bool:
    mixed = re.search(r"[a-z]", token) and re.search(r"\d", token)
    return bool(mixed) and not _UNIT_TOKEN.fullmatch(token)


def classify(text: str, price_cap: float | None) -> Category | None:
    """Return the category asked for, or None if `text` names one product.

    A product is named by a model code, or a known brand with a model name or
    number. Anything else is treated as a kind of product to recommend from.
    `text` must already have the price cap and seller phrases removed.
    """
    low = _PRICE_PHRASE.sub(" ", text.lower().replace("’", "").replace("'", ""))
    low = re.sub(r"\b(\d+)(st|nd|rd|th)[\s-]+gen(eration)?\b", r"\1", low)
    tokens = [t.strip(".,!?()") for t in low.split()]
    words = [t for t in tokens if t and t not in _INTENT_DROP]
    if all(w in _STOPWORDS for w in words):
        return None
    # what follows "for" says what it is for, not what it is
    cut = words.index("for") if "for" in words[1:] else len(words)
    head, tail = words[:cut], words[cut + 1 :]
    bare, _ = rules._split_measures(_NOT_A_MODEL.sub(" ", " ".join(head)))
    parts = [t.replace("-", "") for t in bare.split() if t != ","]
    code = any(_is_code(t) for t in parts)
    number = any(t.isdigit() for t in parts)
    branded = any(t in BRANDS for t in parts)
    named = branded and (
        number
        or bool(set(parts) & rules.VARIANT_WORDS - {"air"})
        or any(t and t not in BRANDS and not _is_generic(t) for t in parts)
    )
    book = bool(set(head) & _BOOK_FORMATS)
    line = any(name in " ".join(head) for name in _LINES)
    accessory = bool(head) and "with" not in head and (
        head[-1] in _ACCESSORY_NOUNS or "replacement" in head
    )
    # "best Nintendo Switch games" is shopping around; "best iPhone 16" is not
    browsing = _STRONG.search(low) and not (code or number or book)
    game = rules.is_game_query(" ".join(words)) and not any(
        _singular(w) in NOUNS - {"game"} for w in head
    )
    if not accessory and (code or book or line or named or game) and not browsing:
        return None
    # a part has to name the maker it is for; a shared line name is not enough
    maker = next(
        (w for w in tail if w != "my" and w.isascii() and not _is_generic(w)), None
    )
    spaced = [t for w in words for t in w.split("-")]
    nouns = [_singular(w) for w in head if _singular(w) in NOUNS]
    return Category(
        product=" ".join(words),
        noun=nouns[-1] if nouns else None,
        brands=tuple(w for w in spaced if w in BRANDS),
        value=bool(_VALUE.search(low)),
        extras=tuple(
            w for w in spaced if w.isalpha() and w not in BRANDS and not _is_generic(w)
        ),
        # an accessory must fit the model it was asked for
        fits=tuple(
            w.replace("-", "") for w in tail if accessory and any(map(str.isdigit, w))
        ),
        compatible=maker.replace("-", "") if accessory and maker else None,
    )


@dataclass(frozen=True)
class Listing:
    """One shopping result that is eligible to be recommended."""

    price: float
    seller: str
    title: str
    url: str | None
    rating: float
    count: int
    trusted: bool
    product_id: str


def reject_reason(
    category: Category, query: rules.Query, title: str, source: str
) -> str | None:
    """Why a listing cannot be recommended. Descriptive words are not required."""
    text = rules._clean(title)
    if rules._CONDITION.search(text) or rules._CONDITION.search(source.lower()):
        return "used_or_refurbished"
    if rules._FINANCING.search(text):
        return "financing_or_plan_price"
    body = text
    if category.noun == "vacuum" and "robot" in text and "replacement" not in text:
        body = re.sub(r"\bdock\b", " ", text)  # a robot's own base, not a spare
    if not query.wants_accessory and rules._is_accessory(rules.parse_query(""), body):
        return "accessory_or_part"
    noun = category.noun
    if not query.wants_accessory and noun in _DEVICES_WITH_ACCESSORIES and re.search(
        rf"\bfor\s+([\w\"-]+\s+){{0,3}}{noun}s?\b", text
    ):
        return "accessory_or_part"
    # spare parts are normally sold in packs
    part = category.compatible or category.fits or query.wants_accessory
    if not (query.wants_bundle or part) and rules.is_bundle(text, category.product):
        return "bundle"
    # "Deluxe" or "Professional" in a part's title names the machine it fits
    if not (category.compatible or category.fits) and rules.other_version(
        category.product, text
    ):
        return "other_edition_or_language"
    if rules._wrong_form_factor(set(category.product.split()), text):
        return "wrong_form_factor"
    asked = set(category.product.split())
    for wanted, other in (("womens", "mens"), ("mens", "womens")):
        if wanted in asked and re.search(rf"\b{other}\b", text):
            if not re.search(rf"\b{wanted}\b", text):
                return "wrong_audience"
    named = rules._joined(f"{text} , {source.lower().removesuffix('.com')}")
    if category.compatible and category.compatible not in named:
        return "brand_missing"
    if any(model not in rules._joined(text) for model in category.fits):
        return "model_mismatch"
    for size in ("aa", "aaa"):
        if size in asked and not re.search(rf"\b{size}\b", text):
            return "capacity_or_size_conflict"
    if category.brands and not any(
        {b, b.rstrip("s")} & named for b in category.brands
    ):
        return "brand_missing"
    _, measures = rules._split_measures(text)
    for dimension, wanted in query.measures.items():
        if dimension in measures and not wanted & measures[dimension]:
            return "capacity_or_size_conflict"
    return None


_COLORS = frozenset(
    """black white blue red green gray grey silver pink purple gold beige navy
    midnight graphite cream yellow orange teal brown""".split()
)


def _brand(title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower().replace("'", ""))
    known = next((w for w in words if w in BRANDS), None)
    if known:
        return known
    skip = _DESCRIPTORS | _COLORS | NOUNS
    first = words[0] if words else ""
    return "" if first in skip or first.isdigit() else first


def _maker(listing: Listing) -> str:
    """The brand, taken from the seller when it is that brand's own store."""
    store = sellers.seller_key(listing.seller)
    return store if store in BRANDS else _brand(listing.title)


def _signature(title: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return frozenset(words) - _COLORS - _DESCRIPTORS


def _same_model(a: Listing, b: Listing) -> bool:
    if a.product_id and a.product_id == b.product_id:
        return True
    # Google pools ratings across the listings of one product
    if a.count > 20 and (a.rating, a.count) == (b.rating, b.count):
        return True
    x, y = _signature(a.title), _signature(b.title)
    return bool(x and y) and len(x & y) / len(x | y) >= 0.6


def _group(listings: list[Listing]) -> list[list[Listing]]:
    groups: list[list[Listing]] = []
    for listing in sorted(listings, key=lambda x: (-x.count, x.price, x.title)):
        for group in groups:
            if _same_model(group[0], listing):
                group.append(listing)
                break
        else:
            groups.append([listing])
    return groups


def _offer(group: list[Listing]) -> Listing:
    """The listing to show for one model: a trusted, plausible, cheap one."""
    # with two listings there is no telling which price is the odd one
    floor = 0.6 * statistics.median(x.price for x in group) if len(group) > 2 else 0
    return min(
        (x for x in group if x.price >= floor),
        key=lambda x: (not x.trusted, x.price, x.url is None),
    )


# The only words a plain listing may add to the name that was asked for. Anything
# else ("Jackpot", "Vintage Bookshelf", "Stitch") marks a variant.
_PLAIN_WORDS = frozenset(
    "a an the and of with for game board classic original standard family kids "
    "adults hasbro gaming mattel ravensburger puzzle".split()
)


def _is_base(category: Category, title: str) -> bool:
    """Whether the title is the named thing itself, not a themed version."""
    main = re.split(r"[:(\[,|]| [-\u2013\u2014] | for ", rules._clean(title))[0]
    asked = set(category.product.split())
    extra = set(re.findall(r"[a-z]+", main)) - asked - _PLAIN_WORDS
    if category.noun not in ("game", "puzzle"):
        extra = {w for w in extra - BRANDS if not _is_generic(w) or w == "edition"}
    return not extra


def rank(
    category: Category, listings: list[Listing], price_cap: float | None
) -> list[dict[str, Any]]:
    """Up to TOP_N distinct models, best review-weighted rating first."""
    if price_cap:
        listings = [x for x in listings if x.price <= price_cap]
    if not listings:
        return []
    middle = statistics.median(x.price for x in listings)
    listings = [x for x in listings if x.price >= 0.25 * middle]
    rated = [x for x in listings if x.rating]
    prior = statistics.fmean(x.rating for x in rated) if rated else 4.0
    weight = min(500, max(50, statistics.median(x.count for x in rated))) if rated else 50

    def score(group: list[Listing]) -> float:
        best = max(group, key=lambda x: x.count)
        value = (best.count * best.rating + weight * prior) / (best.count + weight)
        if _maker(best) not in BRANDS:
            value -= 0.2
        if category.noun and category.noun not in best.title.lower():
            value -= 0.05
        title = best.title.lower()
        # the plain product before a kids', decorated, men's or women's one
        for narrowed in (rules._SUBVARIANT, rules._GENDERED):
            found = narrowed.search(rules._clean(best.title))
            if found and found[0].rstrip("s") not in category.product:
                value -= 0.3
        value -= 0.15 * sum(w.rstrip("s") not in title for w in category.extras)
        return value

    # a poorly rated product is never a recommendation, even to fill the list
    # nor one that only a few people have rated: fewer picks beat padding
    groups = []
    for group in _group(listings):
        best = max(group, key=lambda x: x.count)
        if best.rating >= MIN_RATING and best.count >= MIN_REVIEWS:
            groups.append(group)
    # a named game: the base one, and themed ones only when there is no base
    if category.extras and category.noun in (None, "game", "puzzle"):
        plain = [g for g in groups if any(_is_base(category, x.title) for x in g)]
        if plain and category.noun:
            groups = [[x for x in g if _is_base(category, x.title)] for g in plain]
    trusted = [[x for x in g if x.trusted] for g in groups]
    pool = [g for g, t in zip(groups, trusted) if t]
    if len(pool) < TOP_N:
        pool += [g for g, t in zip(groups, trusted) if not t]
    if category.value and len(pool) > TOP_N:
        limit = min(middle, statistics.median(_offer(g).price for g in pool))
        cheaper = [g for g in pool if _offer(g).price <= limit]
        if len(cheaper) >= TOP_N:
            pool = cheaper
    def themed(group: list[Listing]) -> bool:
        named = category.extras and category.noun is None
        return bool(named) and not any(_is_base(category, x.title) for x in group)

    pool.sort(
        key=lambda g: (
            themed(g), all(not x.trusted for x in g), -score(g), _offer(g).price
        )
    )
    if category.extras and category.noun in ("game", "puzzle"):
        pool.sort(key=lambda g: -max(x.count for x in g))

    chosen: list[list[Listing]] = []
    for distinct_brands in (True, False):
        for group in pool:
            if len(chosen) == TOP_N or group in chosen:
                continue
            brand = _maker(group[0])
            if distinct_brands and brand and any(
                brand == _maker(c[0]) for c in chosen
            ):
                continue
            chosen.append(group)
    chosen.sort(key=pool.index)
    picks = _describe(chosen, [_offer(g) for g in chosen])
    if category.extras and category.noun in ("game", "puzzle"):
        for pick, group in zip(picks, chosen):
            if not any(_is_base(category, x.title) for x in group):
                pick["why"] = f"themed or variant version; {pick['why']}"
    return picks


def _short_count(count: int) -> str:
    return f"{count / 1000:.0f}k" if count >= 1000 else str(count)


def _describe(
    groups: list[list[Listing]], offers: list[Listing]
) -> list[dict[str, Any]]:
    cheapest = min((o.price for o in offers), default=0)
    most = max((max(x.count for x in g) for g in groups), default=0)
    picks = []
    for position, (group, offer) in enumerate(zip(groups, offers)):
        best = max(group, key=lambda x: x.count)
        why = []
        if position == 0:
            why.append("top weighted rating")
        if best.count == most and most:
            why.append("most reviewed")
        if offer.price == cheapest and len(offers) > 1:
            why.append("lowest price of these")
        if not offer.trusted:
            why.append("seller not on trusted list")
        picks.append(
            {
                "title": offer.title,
                "price": offer.price,
                "seller": offer.seller,
                "rating": f"{best.rating} ({_short_count(best.count)})",
                "url": offer.url,
                "why": ", ".join(why) or "strong rating",
            }
        )
    return picks


def eligible_tier(source: str) -> str | None:
    """The seller tier if it may be recommended from, else None."""
    if sellers.is_foreign(source):
        return None
    tier = sellers.seller_tier(source)
    return tier if tier in (sellers.TRUSTED, sellers.UNKNOWN) else None
