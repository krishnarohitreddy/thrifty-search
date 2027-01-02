"""Deterministic listing rules: does this title offer the product asked for?"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

VARIANT_WORDS = frozenset(
    "pro max plus mini ultra fe lite se sl air slim oled xl ii iii iv".split()
)
# Query words a matching title may leave out.
OPTIONAL_WORDS = frozenset(
    "a an the and of for with new wireless wired cordless bluetooth electric smart "
    "noise canceling cancelling headphone headphones headset vacuum cleaner console "
    "system price".split()
)

# Phrases where a variant or accessory word does not mean a variant or accessory.
_COMPOUNDS = (
    (r"\bair[\s-]+(fryer|purifier|conditioner|compressor|mattress|pump)", r"air\1"),
    (r"\bstand[\s-]+(mixer|fan)", r"stand\1"),
    (r"\bultra[\s-]*hd\b", "uhd"),
    (r"\bultra[\s-]+wide", "ultrawide"),
    (r"\bultra[\s-]+(fast|thin|quiet|light|lightweight|precise|smooth|portable)\b", r"\1"),
    (r"\bcamera[\s-]+lens\b", "lens"),
    (r"\bmini[\s-]+led\b", "miniled"),
    (r"\b(\d+)\s*v[\s-]*max\b", r"\1volt"),  # "20V MAX" is a battery line
    (r"\bps[\s-]?([345])\b", r"playstation \1"),
    (r"\b(sit[\s/-]*(to[\s-]*)?stand|stand[\s-]*up)\b", "standup"),
    (r"\b(mop|vac(?:uum)?)[\s-]+combo\b", r"\1"),
    (r"\bcombo[\s-]+robot\b", "robot"),
)

# product line -> maker: listings often name only the line
_MAKER_OF = {
    "airpods": "apple", "iphone": "apple", "ipad": "apple", "macbook": "apple",
    "galaxy": "samsung", "playstation": "sony", "xbox": "microsoft",
    "kindle": "amazon", "quest": "meta", "pixel": "google", "roomba": "irobot",
}
# Nouns a title may leave out when the query already has a model code.
_CATEGORY_NOUNS = frozenset(
    "speaker mouse keyboard monitor camera blender router cooler grill toothbrush "
    "flosser tumbler machine espresso coffee maker mixer stand drill drone "
    "purifier fryer airfryer air massage gun printer robot".split()
)
_CONSOLE = re.compile(r"\b(playstation|xbox|nintendo|switch oled)\b")
# What a console normally ships with; anything else after "with" is a bundle.
_IN_CONSOLE_BOX = re.compile(
    r"(\b(neon|blue|red|white|black|gr[ae]y|and|&)\s*)*\bjoy[\s-]?cons?( controllers?)?|"
    r"\b(a |one |1 )?(dualsense |wireless )*controllers?\b|(blu[\s-]?ray )?disc drive|"
    r"\b\d+\s*[gt]b( (ssd|storage))?|\b(console|system|the|a)\b"
)
_EXTRAS = re.compile(
    r"\b(protection plan|repair (and|&) replace\w*|extended warranty|warranty protection|"
    r"\d[\s-]year (\w+ )?(warranty|protection)|package|pair of|\d room set|airtag|"
    r"power bank|memory card|sd card|lens (collection|kit))\b"
)
_LICENSED = re.compile(r"\b(star wars|disney|marvel|mickey mouse|hello kitty|harry potter)\b")
_PLAIN_EDITIONS = frozenset("standard disc us usa global international new the".split())

# A different product for a different buyer, unless asked for.
_SUBVARIANT = re.compile(
    r"\b(kids?|toddlers?|juniors?|youth|girls?|boys?|floral|printed|tie[\s-]?dye|"
    r"camo|glitter|graphic|marble[d]?|leopard|summary|workbook|study guide)\b"
)
_GENDERED = re.compile(r"\b(womens|mens|women|men|ladies)\b")
# A phone priced for a carrier contract is not the price of the phone.
_PHONE = re.compile(r"\b(iphone|pixel \d|galaxy [sz]\d)")
_CARRIER = re.compile(
    r"\b(activation|carrier[\s-]locked|prepaid|with (a )?(new )?(line|service)|"
    r"(?<!un)locked|verizon|at&t|t-mobile|boost mobile|cricket|straight talk|tracfone)\b"
)
# Query words a store title often leaves out; a pick without one is caveated.
_SOFT_WORDS = frozenset(
    "hardcover hardback paperback book novel unisex series version model original id".split()
)
_FORMATS = (r"hard(cover|back)", r"paperback")
_NOT_PRINT = re.compile(r"\b(audio ?book|audio cd|e-?book|kindle|mp3|dvd)\b")

_CONDITION = re.compile(
    r"\b(used|refurb(ished)?|renewed|reconditioned|recertified|remanufactured|"
    r"open[\s-]?box(ed)?|pre[\s-]?owned|for parts|parts only|like new|as[\s-]is|"
    r"broken|floor model|display model|geek squad certified|resale)\b"
)
_FINANCING = re.compile(r"/\s*mo\b|per month|monthly payment|installment|with (a )?plan\b")

_ACCESSORY = re.compile(
    r"\b(cases?|covers?|chargers?|cables?|adapters?|stands?|mounts?|holders?|skins?|"
    r"protectors?|straps?|bands?|ear ?pads?|cushions?|replacements?|parts?|filters?|"
    r"batter(y|ies)|remote|dock|sleeve|bag|pouch|tips|attachments?|brush roll|"
    r"liners?|accessor(y|ies)|empty box|box only|manual only|dummy)\b"
)
# Removed before the accessory and bundle checks: these describe the product itself.
_INCLUDED = re.compile(
    r"\b(with|w/|and|&)?\s*((magsafe|wireless|usb[\s-]?c|lightning)\s+)*"
    r"(charging|carry(ing)?) case\b|\bbattery[\s-](life|powered|operated)\b|"
    r"\b\d+[\s-]?(h|hr|hrs|hours?)\s+battery\b"
)
_COMPATIBLE = re.compile(r"\b(compatible (with|for)|designed for|made for|fits|replaces)\b")

_BUNDLE = re.compile(
    r"\b(bundled?|bundles|combo|kit|gift set|value pack|with free|plus free|"
    r"\d+[\s-]?pack|pack of \d+|set of \d+)\b|\s\+\s|"
    r"\b(with|w/)\s+([\w-]+\s+){0,3}(case|stand|charger|mount|bag|warranty|gift card)\b"
)
_BUNDLE_ASKED = re.compile(r"\b(bundles?|combo|kit|set|pack)\b|\s\+\s")

# A title naming two kinds of device is a set, even without "bundle" or "combo".
_DEVICE = (
    r"(keyboard|mouse|headset|headphone|earbud|webcam|monitor|console|controller|"
    r"laptop|tablet|printer|soundbar|subwoofer|camera|lens)s?"
)
# "for laptop, tablet" says what it works with, not what is in the box
_WORKS_WITH = re.compile(
    rf"\b(for|compatible with|works with)(\s+(a|the|and|or|pc|mac|{_DEVICE})\b[,/&]?)+"
)
_SAME_DEVICE = {"headset": "headphone", "earbud": "headphone"}

# unit pattern -> (dimension, multiplier)
_UNITS: tuple[tuple[str, str, float], ...] = (
    (r"-?\s*tb", "storage", 1000),
    (r"-?\s*gb", "storage", 1),
    (r'-?\s*inch(es)?|-in(?!-)|\s*"|[\s-]*class', "inches", 1),
    (r"mm", "mm", 1),
    (r"-?\s*oz|-?\s*ounces?", "oz", 1),
    (r"-?\s*qt|-?\s*quarts?", "quarts", 1),
    (r"l|-?\s*lit(er|re)s?", "liters", 1),
    (r"ml", "ml", 1),
    (r"w|-?\s*watts?", "watts", 1),
    (r"mah", "mah", 1),
    (r"hz", "hz", 1),
    (r"[\s-]?(pack|count|ct)", "count", 1),
)
_MEASURES = tuple(
    (re.compile(rf"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:{unit})(?![a-z0-9])"), dim, mult)
    for unit, dim, mult in _UNITS
)


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"\b([a-z])\.(?=[a-z]\b)", r"\1", text)  # "i.d." is "id"
    text = text.replace("”", '"').replace("″", '"').replace("''", '"')
    text = re.sub(r"['’]", "", text)
    text = re.sub(r"(?<=[a-z0-9])\+(?![a-z0-9])", " plus ", text)
    text = re.sub(r"\b(\d+)(st|nd|rd|th)[\s-]+gen(eration)?\b", r"\1", text)
    for pattern, replacement in _COMPOUNDS:
        text = re.sub(pattern, replacement, text)
    return text


def _split_measures(text: str) -> tuple[str, dict[str, set[float]]]:
    found: dict[str, set[float]] = {}
    for pattern, dimension, multiplier in _MEASURES:
        for match in pattern.finditer(text):
            found.setdefault(dimension, set()).add(float(match[1]) * multiplier)
        text = pattern.sub(" , ", text)
    return text, found


def _devices(text: str) -> frozenset[str]:
    found = re.findall(rf"\b{_DEVICE}\b", _WORKS_WITH.sub(" ", text))
    return frozenset(_SAME_DEVICE.get(name, name) for name in found)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:\.\d+)?", text)


def _joined(text: str) -> set[str]:
    """Words plus runs of up to three, so "WH 1000XM5" equals "WH-1000XM5"."""
    found: set[str] = set()
    for chunk in re.split(r"[^a-z0-9.\s-]+", text):
        words = _words(chunk)
        for size in (1, 2, 3):
            found.update("".join(words[i : i + size]) for i in range(len(words)))
    return found


def _present(word: str, title_words: set[str]) -> bool:
    singular = word[:-1] if word.endswith("s") else word
    return bool({word, singular, f"{word}s"} & title_words)


def _is_model_code(token: str) -> bool:
    return len(token) >= 5 and bool(re.search(r"[a-z]", token) and re.search(r"\d", token))


def _has_color_suffix(model: str, title_words: set[str]) -> bool:
    """KSM150PSER is a KSM150; RTX4070TI is not an RTX4070."""
    if not (_is_model_code(model) and len(model) >= 6 and model[-1].isdigit()):
        return False
    pattern = re.compile(rf"{re.escape(model)}(?!ti$|xt$|se$|fe$|sl$)[a-z]{{2,4}}")
    return any(pattern.fullmatch(word) for word in title_words)


@dataclass(frozen=True)
class Query:
    """What the user asked for, parsed once and matched against many titles."""

    brand: str | None
    models: tuple[str, ...]
    words: tuple[str, ...]
    variants: frozenset[str]
    measures: dict[str, set[float]]
    wants_accessory: bool
    wants_bundle: bool
    wants_condition: bool
    devices: frozenset[str]
    text: str = ""


def _wrong_form_factor(query_words: set[str], title: str) -> bool:
    buds = re.compile(r"\bear[\s-]?buds?\b|\bin[\s-]ear\b")
    cans = re.compile(r"\b(over|on)[\s-]ear\b|\bheadphones?\b")
    if query_words & {"headphone", "headphones"} and not query_words & {"earbuds"}:
        return bool(buds.search(title))
    if query_words & {"earbud", "earbuds"}:
        return bool(cans.search(title)) and not buds.search(title)
    return False


_LANGUAGES = (
    "spanish|espanol|french|francais|german|deutsch|italian|japanese|chinese|korean|"
    "portuguese|russian|arabic|hindi"
)
# Matched after accents are removed, so "edición" reads as "edicion".
_OTHER_VERSION = (
    # another language
    rf"\b({_LANGUAGES})[\s-]+(edition|version|language)\b",
    rf"[(\[]\s*({_LANGUAGES})\b",
    r"\b(edicion|libro|tapa (blanda|dura)|incluye|curso)\b",
    # another edition
    r"\b(anniversary|collectors?|deluxe|special edition|limited edition|large[\s-]print|"
    r"abridged|signed|course included|includes (a )?course|bonus course|with course)\b",
    # made for another market
    r"\b(japan|japanese|asian|international|global|uk|eu|european|chinese|korean)"
    r"[\s-]+(version|model|import|spec)\b",
    r"\b(imported version|import version|region (2|b))\b",
)
_FOREIGN_WORDS = frozenset("el los las del una para und der das della les des avec pour".split())


# Accents English brand names rarely use (unlike "é" in "Nescafé"), and the small
# words that confirm them. A book title needs no confirmation.
_FOREIGN_ACCENT = re.compile("[áíóúãõñç¿¡]")
_FOREIGN_SMALL = frozenset("da de do dos das del el la los y e o".split())
_BOOK = re.compile(r"\b(hardcover|hardback|paperback|book|novel)\b")


def _unaccented(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def other_version(query_text: str, title: str) -> bool:
    """A language, edition or regional version the query did not ask for."""
    asked, text = _unaccented(query_text), _unaccented(title)
    for pattern in _OTHER_VERSION:
        if any(found[0].strip("([ ") not in asked for found in re.finditer(pattern, text)):
            return True
    # two function words of another language mean the title is not in English
    words = set(_words(text))
    foreign = words & _FOREIGN_WORDS
    if _FOREIGN_ACCENT.search(title) and not _FOREIGN_ACCENT.search(query_text):
        if words & _FOREIGN_SMALL or _BOOK.search(query_text):
            return True
    return len(foreign) >= 2 and not foreign & set(_words(asked))


def _special_edition(query_text: str, title: str) -> bool:
    """An edition, or a "for Business" style version, that was not asked for."""
    asked = set(_words(query_text))
    for word in re.findall(r"\b([a-z0-9]+)[\s-]+edition\b", title):
        plain = word in _PLAIN_EDITIONS or any(c.isdigit() for c in word)
        # "digital edition" is handled with the console rules
        if not plain and word != "digital" and word not in asked:
            return True
    # a licensed design of an everyday item; for LEGO the theme is the product
    if "lego" not in asked and any(
        found[0] not in query_text for found in _LICENSED.finditer(title)
    ):
        return True
    return any(
        re.search(rf"\bfor {who}\b", title) and who not in asked
        for who in ("business", "mac")
    ) or bool(re.search(r"\bmodified\b", title))


def is_bundle(title: str, asked: str = "") -> bool:
    """Whether a cleaned title sells more than the one item.

    An extra the query itself names ("power bank") is not a bundle.
    """
    text = _INCLUDED.sub(" ", title)
    if _BUNDLE.search(text) or any(
        match[0] not in asked for match in _EXTRAS.finditer(text)
    ):
        return True
    # "Speakers" for one speaker is a pair
    if re.search(r"\bspeaker\b", asked) and re.search(r"\bspeakers\b", text):
        return True
    if not _CONSOLE.search(text):
        return False
    parts = re.split(r"\bwith\b|\bw/|\bincludes\b", text, maxsplit=1)
    if len(parts) == 1:
        return False
    # a trailing retailer part number is not an item in the box
    rest = re.sub(r"\b\d{6,}[a-z]?\b", " ", _IN_CONSOLE_BOX.sub(" ", parts[1]))
    return bool(re.search(r"[a-z]{3,}", rest))


def parse_query(product: str) -> Query:
    """Break a product phrase into the parts a title has to satisfy."""
    text = _clean(product)
    wants_condition = bool(_CONDITION.search(text))
    wants_bundle = bool(_BUNDLE_ASKED.search(text))
    body, measures = _split_measures(_CONDITION.sub(" ", text))
    tokens = [
        re.sub(r"[^a-z0-9.]", "", raw).strip(".") for raw in re.split(r"[\s,/()]+", body)
    ]
    tokens = [token for token in tokens if token]
    skipped = OPTIONAL_WORDS | VARIANT_WORDS
    brand = next(
        (t for t in tokens if not any(c.isdigit() for c in t) and t not in skipped),
        None,
    )
    models = tuple(t for t in tokens if any(c.isdigit() for c in t))
    words = tuple(
        t for t in tokens if t not in models and t != brand and t not in skipped
    )
    return Query(
        brand=brand,
        models=models,
        words=words,
        variants=frozenset(_words(body)) & VARIANT_WORDS,
        measures=measures,
        wants_accessory=bool(_ACCESSORY.search(text)),
        wants_bundle=wants_bundle,
        wants_condition=wants_condition,
        devices=_devices(text),
        text=text,
    )


def _is_accessory(query: Query, title: str) -> bool:
    if _COMPATIBLE.search(title):
        return True
    names = [n for n in (query.brand, *query.words[:1]) if n]
    if any(re.search(rf"\bfor (the )?{re.escape(n)}\b", title) for n in names):
        return True
    # anything after "with" is something in the box, judged by the bundle rule
    head = re.split(r"\bwith\b|\bw/|\bincludes\b", _INCLUDED.sub(" ", title))[0]
    return bool(_ACCESSORY.search(head))


_PLATFORM = re.compile(
    r"\b(?:nintendo\s+)?(switch(?:\s*2)?)\b|\b(playstation\s*[45])\b|"
    r"\b(xbox(?:\s+series(?:\s*x(?:\s*[|/]\s*s)?|\s*s)?|\s+one))(?!\w)|\b(pc)\b"
)
# Words that make a platform query about hardware rather than a game.
_HARDWARE = frozenset(
    "console consoles controller controllers oled lite dock headset case charger card "
    "wheel stand grip games accessories bundle slim pro digital joycon".split()
)
# Words around a title that do not make it a different work.
_PACKAGING = frozenset(
    "a an the of and for by video game standard edition physical us usa new nintendo "
    "sony microsoft playstation xbox paperback hardcover hardback book novel".split()
)


def _platforms(text: str) -> set[str]:
    out = set()
    for match in _PLATFORM.finditer(text):
        name = re.sub(r"\s+", " ", next(g for g in match.groups() if g))
        if name.startswith("switch"):
            name = "switch 2" if name.endswith("2") else "switch"
        elif name.startswith("xbox"):
            name = "xbox one" if name.endswith("one") else "xbox series"
        out.add(name.replace("playstation4", "playstation 4").replace(
            "playstation5", "playstation 5"))
    return out


def is_game_query(text: str) -> bool:
    """A named game plus its platform, such as "Elden Ring PS5"."""
    cleaned = _clean(text)
    name = _words(_PLATFORM.sub(" ", cleaned))
    return bool(_platforms(cleaned) and name) and not set(name) & (
        _HARDWARE | _PACKAGING - {"a", "an", "the", "of", "and", "game", "edition"}
    )


def different_work(query_text: str, title: str) -> bool:
    """A sequel or spin-off: the title's main part adds words ("Children of Dune").

    A subtitle, author or format after a separator is not part of the main part.
    """
    main = re.split(r"[:(\[,|]| [-\u2013\u2014] | by ", _PLATFORM.sub(" ", title))[0]
    return bool(set(_words(main)) - set(_words(query_text)) - _PACKAGING)


def _game_reason(query: Query, text: str) -> str | None:
    wanted, found = _platforms(query.text), _platforms(text)
    if not found:
        return "platform_unconfirmed"
    if not wanted & found:
        return "platform_mismatch"
    if re.search(r"\b(import|asia|asian|japan|japanese|region)\b", text):
        return "special_edition"
    name = _words(_PLATFORM.sub(" ", query.text))
    words = _joined(text)
    if not all(_present(w, words) for w in name if w not in _PACKAGING):
        return "query_word_missing"
    return "different_work" if different_work(query.text, text) else None


def rejection_reason(query: Query, title: str, source: str) -> str | None:
    """Return a stable reason string if the listing must be rejected, else None."""
    text = _clean(title)
    used = bool(_CONDITION.search(text) or _CONDITION.search(source.lower()))
    if used != query.wants_condition:
        return "condition_not_as_asked" if query.wants_condition else "used_or_refurbished"
    if _FINANCING.search(text):
        return "financing_or_plan_price"
    text = _CONDITION.sub(" ", text)
    if not query.wants_accessory and _is_accessory(query, text):
        return "accessory_or_part"
    body, measures = _split_measures(text)
    if not query.wants_bundle and is_bundle(text, query.text):
        return "bundle"
    in_box = _devices(re.split(r"\bwith\b|\bw/|\bincludes\b", text)[0])
    if not query.wants_bundle and len(in_box) > 1 and in_box - query.devices:
        return "bundle"
    # a multipack states its count in the title; a single item usually does not
    if "count" in query.measures and "count" not in measures:
        return "capacity_or_size_conflict"

    asked = set(_words(query.text))
    if _wrong_form_factor(asked, text):
        return "wrong_form_factor"
    if other_version(query.text, text) or _special_edition(query.text, text):
        return "special_edition"
    if any(found[0] not in query.text for found in _SUBVARIANT.finditer(text)):
        return "sub_variant"
    if _PHONE.search(query.text) and _CARRIER.search(text):
        if not _CARRIER.search(query.text):
            return "carrier_or_plan_phone"
    for wanted, other in (_FORMATS, _FORMATS[::-1]):
        if re.search(wanted, query.text) and re.search(other, text):
            return "format_conflict"
    if _BOOK.search(query.text):
        if any(m[0] not in query.text for m in _NOT_PRINT.finditer(text)):
            return "format_conflict"

    if is_game_query(query.text):
        return _game_reason(query, text)
    if _BOOK.search(query.text) and different_work(query.text, text):
        return "different_work"

    title_words = _joined(body)
    brand_store = re.sub(r"[^a-z0-9]", "", source.lower().removesuffix(".com"))
    implied = any(
        _MAKER_OF.get(word) == query.brand and _present(word, title_words)
        for word in query.words
    )
    if query.brand and query.brand != brand_store and not implied:
        if not _present(query.brand, title_words):
            return "brand_missing"
    for model in query.models:
        # a bare "65" may be written "65-inch" in the title
        is_size = model.isdigit() and int(model) >= 24
        if model not in title_words and not (
            (is_size and float(model) in measures.get("inches", set()))
            or _has_color_suffix(model, title_words)
        ):
            return "model_mismatch"
    for dimension, wanted in query.measures.items():
        if dimension in measures and not wanted <= measures[dimension]:
            return "capacity_or_size_conflict"
    variants = frozenset(_words(body)) & VARIANT_WORDS
    console = bool(_CONSOLE.search(query.text))
    if console and "playstation" in asked:
        variants -= {"slim"} - query.variants  # Slim is the current base model
    if query.variants - variants:
        return "variant_missing"
    if variants - query.variants:
        return "variant_added"
    if console and "digital" in _words(body) and "digital" not in asked:
        return "variant_added"
    words = query.words
    if any(_is_model_code(model) for model in query.models):
        words = tuple(w for w in words if w not in _CATEGORY_NOUNS)
    if not all(_present(w, title_words) for w in words if w not in _SOFT_WORDS):
        return "query_word_missing"
    return None


def is_gendered(query: Query, title: str) -> bool:
    """Whether the title narrows to men or women though the query did not."""
    return bool(_GENDERED.search(_clean(title)) and not _GENDERED.search(query.text))


def unstated_sizes(query: Query, title: str) -> list[str]:
    """Sizes and capacities the query names and the title says nothing about."""
    body, stated = _split_measures(_clean(title))
    bare = set(_words(body))
    out = []
    for pattern, dimension, _ in _MEASURES:
        if dimension in stated:
            continue
        for match in pattern.finditer(query.text):
            # "LG C4 55 OLED" states its inches without the unit
            if not (dimension == "inches" and match[1] in bare):
                out.append(" ".join(match[0].split()))
    return list(dict.fromkeys(out))


def unconfirmed(query: Query, title: str) -> list[str]:
    """Sizes and format words the query has and the title leaves out."""
    words = _joined(_clean(title))
    return unstated_sizes(query, title) + [
        w for w in query.words if w in _SOFT_WORDS and not _present(w, words)
    ]
