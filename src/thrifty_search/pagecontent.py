"""
Picking the useful part of a page: product name and price pairs, and the
passages that bear on a question.

Prices are read from structured data and from the page layout, so they are
a reading of the page, not a checked offer.
"""

from __future__ import annotations

import html
import json
import re
from collections import defaultdict
from collections.abc import Iterator
from itertools import islice

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import PreformattedString

from . import relevance

MAX_PRODUCTS = 60
NAME_CHARS = 140
# layout reading is skipped beyond this many amounts: it is not a listing
MAX_PRICE_ELEMENTS = 400
# bounds on work, since markup is untrusted
MAX_PRICE_STRINGS = 2000
MAX_CARD_NODES = 800
# how far above a price its card may start
MAX_CARD_DEPTH = 14
MAX_CONSENT_BLOCKS = 30
# cards sharing one layout before it counts as a product list
MIN_REPEATS = 3

_SYMBOL = r"(?:(?<![A-Za-z])[A-Z]{1,3}\$|\$|[£€₹¥₩])"
_TRAILING = r"(?:€|₽|zł)"
# 1,299.90 (and 1,29,999) | 1.299,90 | 1 299,90 (no-break spaces) | 1299,90
_NUMBER = (r"(?:\d{1,3}(?:,\d{2})*(?:,\d{3})+(?:\.\d{2})?"
           r"|\d{1,3}(?:\.\d{3})+(?:,\d{2})?"
           r"|\d{1,3}(?:[\u00a0\u202f]\d{3})+(?:[.,]\d{2})?"
           r"|\d+(?:[.,]\d{2})?)"
           r"(?![.,]?\d)")  # so $2.5 is not read as $2
PRICE = re.compile(
    rf"{_SYMBOL}\s?{_NUMBER}"
    rf"|(?<![\d.,]){_NUMBER}\s?{_TRAILING}(?![\w\d])")
_HAS_CURRENCY = re.compile(r"[$£€₹¥₩₽]|zł")
_CURRENCY = {"USD": "$", "GBP": "£", "EUR": "€", "BRL": "R$", "AUD": "A$",
             "CAD": "C$", "HKD": "HK$", "NZD": "NZ$", "SGD": "S$",
             "MXN": "MX$", "INR": "₹", "JPY": "¥", "KRW": "₩"}

_WAS_CLASS = re.compile(
    r"(?:^|[-_ ])(?:was|strike\w*|compare|original|list-?price|old|regular|"
    r"msrp)(?=$|[-_ ])", re.I)
_WAS_BEFORE = re.compile(
    r"(?:\bwas|\breg\.?|\bregular(?: price)?|\blist(?: price)?|\boriginally|"
    r"\bmsrp|\btypical(?: price)?)\s*:?\s*$", re.I)
# amounts that are not what the thing costs
_NOT_A_PRICE_BEFORE = re.compile(
    r"\b(?:save|saving|over|under|orders? of|up to|bonus|win|earn|get|extra|"
    r"worth|minimum|min\.?|deposit|raised?|donate|give|spend)\s*:?\s*$", re.I)
_NOT_A_PRICE_AFTER = re.compile(
    r"^\s*(?:off\b|/\s?(?:mo|yr|month|year|week|wk|day|hr|hour)|per\b|"
    r"a (?:month|year|week|day)|\+?\s*shipping|gift ?card|bonus|cash ?back|"
    r"back\b|credit|guarantee|reward|donation|in (?:bonus|prizes|credit)|"
    r"(?:million|billion|trillion|thousand|mn|bn|tn|mio|mrd|millionen|"
    r"milhões|millones|crore|lakh)\b|[MBK]\b|万|億)", re.I)
_FROM = re.compile(r"\b(?:from|starting at)\s*:?\s*$", re.I)
# words that may stand beside an amount in a price label
_PRICE_WORDS = frozenset(
    "was now reg regular from price sale our list current only each ea "
    "starting at msrp typical original originally usd eur".split())
# headings and links that are not the name of a thing for sale
_NOT_A_NAME = re.compile(
    r"https?://|www\.|[?!%]|^(?:see|shop|view|learn more|read more|add to|"
    r"sign up|start|explore|get started|buy now|compare)\b|\b(?:sale|deals?|"
    r"save|free (?:delivery|shipping)|sign in|comments?|new tab|new window|"
    r"bonus|guarantee|donat\w*|up to|gift cards?|cookies?)\b|\boff\b(?!-)",
    re.I)
# containers whose amounts are promotion or page furniture
_NOISE = re.compile(
    r"(?:^|[-_ ])(?:banner|donat\w*|ticker|marquee|cookie\w*|consent|"
    r"announce\w*|newsletter|breadcrumbs?|paywall|popup|modal)(?=$|[-_ ])",
    re.I)
# how stores label the element holding a product's name
_NAMED_AS_PRODUCT = re.compile(r"(?:product|item)[-_]?(?:title|name)\b", re.I)
_CONSENT = re.compile(
    r"cookie|consent|gdpr|onetrust|cookiebot|didomi|qc-cmp|truste", re.I)
_CONSENT_LINE = re.compile(
    r"\b(?:we|site|website)\b.{0,60}\buses? cookies\b|\baccept(?: all)? "
    r"cookies\b|\bcookies and (?:similar|other) (?:technologies|identifiers)",
    re.I)

Product = dict[str, str]


def _clean(text: str) -> str:
    return " ".join(text.split())


def plain_text(value: str) -> str:
    """Entities decoded, any markup inside them removed."""
    return _clean(re.sub(r"</?[a-zA-Z][^<>]{0,200}>", " ",
                         html.unescape(value)))


def _short_text(element: Tag, limit: int, separator: str = "",
                nodes: int = 200) -> str | None:
    """get_text(strip=True), or None as soon as it is clear the element is
    longer than `limit` or has more than `nodes` descendants. Also None when
    joining without a separator would run two numbers into one: "398" beside a
    superscript "00" is not 39800."""
    parts: list[str] = []
    size = 0
    for number, node in enumerate(element.descendants):
        if number >= nodes:
            return None
        if (isinstance(node, NavigableString)
                and not isinstance(node, PreformattedString)):
            piece = node.strip()
            if piece:
                if (not separator and parts and parts[-1][-1].isdigit()
                        and piece[0].isdigit()):
                    return None
                parts.append(piece)
                size += len(piece)
                if size > limit:
                    return None
    return separator.join(parts)


def _json_nodes(value: object) -> Iterator[dict]:
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(reversed(node))
        elif isinstance(node, dict):
            yield node
            stack.extend(reversed([v for v in node.values()
                                   if isinstance(v, (dict, list))]))


def _stated(name: object, amount: object, currency: object) -> Product | None:
    """A product the page states as data; None if either part is unusable."""
    if not isinstance(name, str) or not isinstance(amount, (str, int, float)):
        return None
    name = plain_text(name)[:NAME_CHARS]
    amount = str(amount).strip()
    if PRICE.fullmatch(amount):
        price = amount
    elif (re.fullmatch(r"\d[\d.,]{0,15}", amount)
          and re.search(r"[1-9]", amount)):
        # no currency stated: give none rather than assume one
        code = str(currency or "").strip().upper()[:3]
        price = f"{_CURRENCY.get(code, code + ' ' if code else '')}{amount}"
    else:
        return None
    return {"name": name, "price": price} if name else None


def _declared(soup: BeautifulSoup) -> Iterator[Product]:
    """schema.org Product entries, as JSON-LD or microdata."""
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.get_text())
        except (ValueError, RecursionError):
            continue
        for node in _json_nodes(data):
            if node.get("@type") != "Product":
                continue
            offers = node.get("offers")
            offer = offers[0] if isinstance(offers, list) and offers else offers
            if not isinstance(offer, dict):
                continue
            product = _stated(node.get("name"),
                              offer.get("price", offer.get("lowPrice")),
                              offer.get("priceCurrency"))
            if product:
                yield product

    def prop(scope: Tag, name: str) -> str | None:
        element = scope.find(attrs={"itemprop": name})
        if element is None:
            return None
        return str(element.get("content") or element.get_text(" ", strip=True))

    for scope in soup.find_all(
            attrs={"itemtype": re.compile(r"schema\.org/Product$")},
            limit=MAX_PRODUCTS):
        product = _stated(prop(scope, "name"), prop(scope, "price"),
                          prop(scope, "priceCurrency"))
        if product:
            yield product


def _name(node: Tag) -> str:
    """A heading, link title or link text in `node`; never an image's alt."""
    candidates = (
        (4, (h.get_text(" ", strip=True) for h in node.find_all(
            ["h1", "h2", "h3", "h4", "h5", "h6"], limit=10))),
        (4, (e.get_text(" ", strip=True)
             for e in node.find_all(attrs={"itemprop": "name"}, limit=10))),
        (4, (e.get_text(" ", strip=True) for e in node.find_all(
            lambda t: any(_NAMED_AS_PRODUCT.search(" ".join(
                value if isinstance(value, list) else [value]))
                for key, value in t.attrs.items()
                if key == "class" or key.startswith("data-")), limit=3))),
        (8, (str(a["title"]) for a in node.find_all("a", title=True,
                                                    limit=10))),
        (12, (a.get_text(" ", strip=True)
              for a in node.find_all("a", limit=10))),
    )
    for shortest, found in candidates:
        for text in found:
            text = plain_text(text)
            if (len(text) >= shortest and re.search(r"[^\W\d_]{2}", text)
                    and not PRICE.search(text)
                    and not _NOT_A_NAME.search(text)
                    and not (text.endswith(".") and len(text.split()) >= 8)):
                return _uncut(node, text)[:NAME_CHARS]
    return ""


def _uncut(node: Tag, name: str) -> str:
    """The full name when the page shows a shortened one."""
    start = name.removesuffix("...").removesuffix("\u2026").rstrip()
    if start == name:
        return name
    for a in node.find_all("a", title=True, limit=10):
        title = plain_text(str(a["title"]))
        if title.startswith(start):
            return title
    return name


def _is_label(text: str) -> bool:
    """Whether an element holds a price and little else, not a sentence."""
    words = re.findall(r"[^\W\d_]+", PRICE.sub(" ", text))
    return sum(len(w) for w in words if w.lower() not in _PRICE_WORDS) <= 6


def _price_elements(soup: BeautifulSoup) -> list[Tag]:
    """The smallest elements holding a whole amount, in page order. A price
    split over several elements is found at their common parent."""
    found: dict[int, Tag] = {}
    texts: dict[int, str | None] = {}
    for string in soup.find_all(string=_HAS_CURRENCY,
                                limit=MAX_PRICE_STRINGS):
        element = string.parent
        for _ in range(3):
            if element is None or element.name in ("body", "html"):
                break
            if id(element) not in texts:
                texts[id(element)] = _short_text(element, 60)
            text = texts[id(element)]
            if text is None:  # an amount in a sentence is not a card's price
                break
            if PRICE.search(text):
                if _is_label(text):
                    found[id(element)] = element
                break
            element = element.parent
        if len(found) > MAX_PRICE_ELEMENTS:
            break
    return list(found.values())


def _is_was(element: Tag, card: Tag, before: str) -> bool:
    node: Tag | None = element
    while node is not None and node is not card:
        if (node.name in ("del", "s", "strike")
                or _WAS_CLASS.search(" ".join(node.get("class", [])))):
            return True
        node = node.parent
    return bool(_WAS_BEFORE.search(before))


def _amounts(element: Tag, card: Tag) -> Iterator[tuple[str, bool]]:
    """(amount, is it a former price) for one price element."""
    # not _clean: a no-break space can be the thousands separator
    text = _short_text(element, 60) or ""
    context = text
    if element is not card and element.parent is not None:
        context = _short_text(element.parent, 80, " ") or text
    for match in PRICE.finditer(text):
        amount = match.group()
        if amount[-1].isdigit():  # "€ 29,99" and "€29,99" are one price
            amount = re.sub(r"(?<=\D)\s(?=\d)", "", amount, count=1)
        at = context.find(match.group())
        before = context[:at] if at >= 0 else text[:match.start()]
        after = text[match.end():] or (
            context[at + len(match.group()):] if at >= 0 else "")
        if (not re.search(r"[1-9]", amount)
                or _NOT_A_PRICE_BEFORE.search(before)
                or _NOT_A_PRICE_AFTER.search(after)):
            continue
        was = _is_was(element, card, before)
        if _FROM.search(before):
            amount = f"from {amount}"
        yield amount, was


def _noisy(node: Tag) -> bool:
    for _ in range(6):
        if node is None or node.name in ("body", "html", "main"):
            return False
        marks = " ".join([*node.get("class", []), str(node.get("id", ""))])
        if _NOISE.search(marks):
            return True
        node = node.parent
    return False


def _linked(card: Tag) -> bool:
    """A link in or around the card: the clickable layer is often beside the
    text, a level or two up."""
    if card.name == "a" or card.find_parent("a", href=True):
        return True
    node: Tag | None = card
    for _ in range(6):
        if node is None or node.name in ("body", "html"):
            return False
        below = list(islice(node.descendants, MAX_CARD_NODES + 1))
        if len(below) > MAX_CARD_NODES:
            return False  # too big to be one card
        if any(isinstance(d, Tag) and d.name == "a" and d.get("href")
               for d in below):
            return True
        node = node.parent
    return False


def _layout(node: Tag) -> tuple:
    """What two cards of one list have in common: tag and class names."""
    def mark(tag: Tag) -> tuple:
        return (tag.name, *sorted({re.sub(r"\d+", "", c)
                                   for c in tag.get("class", [])}))
    return mark(node), mark(node.parent)


def _laid_out(soup: BeautifulSoup) -> Iterator[Product]:
    """Product cards: the smallest linked block around a price that also
    names something, kept only when the page repeats that layout. A single
    amount beside a heading is not evidence of a product."""
    elements = _price_elements(soup)
    if len(elements) > MAX_PRICE_ELEMENTS:
        return
    priced = {id(e) for e in elements}
    cards: dict[int, tuple[Tag, str, list[Tag]]] = {}
    seen: dict[int, tuple[int, str] | None] = {}
    for element in elements:
        node: Tag | None = element
        for _ in range(MAX_CARD_DEPTH):
            if node is None or node.name in ("body", "html"):
                break
            if id(node) not in seen:
                below = list(islice(node.descendants, MAX_CARD_NODES + 1))
                seen[id(node)] = None if len(below) > MAX_CARD_NODES else (
                    sum(id(d) in priced for d in below), _name(node))
            # too big, or past the card and into the list
            if seen[id(node)] is None or seen[id(node)][0] > 4:
                break
            name = seen[id(node)][1]
            if name:
                cards.setdefault(id(node), (node, name, []))[2].append(element)
                break
            node = node.parent
    lists: dict[tuple, list[Product]] = defaultdict(list)
    order: list[Product] = []
    for card, name, prices in cards.values():
        if not _linked(card) or _noisy(card):
            continue
        amounts = [a for e in prices for a in _amounts(e, card)]
        current = next((a for a, was in amounts if not was), None)
        if current is None:
            continue
        product = {"name": name, "price": current}
        former = next((a for a, was in amounts if was and a != current), None)
        if former:
            product["was_price"] = former
        lists[_layout(card)].append(product)
        order.append(product)
    repeated = {id(p) for group in lists.values()
                if len({p["name"].lower() for p in group}) >= MIN_REPEATS
                for p in group}
    yield from (p for p in order if id(p) in repeated)


def products(markup: str) -> list[Product]:
    """Only what the page states as data or lays out as a list: none is
    better than a wrong one."""
    soup = BeautifulSoup(markup, "html.parser")
    declared = list(_declared(soup))
    for tag in soup(["script", "style", "noscript", "template", "nav",
                     "footer", "aside"]):
        tag.decompose()
    found: dict[str, Product] = {}
    for product in [*declared, *_laid_out(soup)]:
        key = product["name"].lower()
        if key not in found:
            found[key] = product
        elif ("was_price" in product
              and product["price"].lstrip("$£€") ==
              found[key]["price"].lstrip("$£€")):
            found[key]["was_price"] = product["was_price"]
    return list(found.values())[:MAX_PRODUCTS]


def without_consent(markup: str) -> str:
    """The page without its cookie banner or preference panel."""
    if not _CONSENT.search(markup):
        return markup
    soup = BeautifulSoup(markup, "html.parser")
    total = len(soup.get_text(" ", strip=True))
    found = soup.find_all(limit=MAX_CONSENT_BLOCKS, name=
        lambda t: t.name not in ("html", "body", "main", "article") and bool(
            _CONSENT.search(" ".join([*t.get("class", []),
                                      str(t.get("id", ""))]))))
    removed = False
    for tag in found:
        if tag.decomposed or tag.find(["main", "article", "h1"]):
            continue
        text = _short_text(tag, 8000, " ", nodes=3000)
        # a wrapper named for consent state holds the page: keep it
        if text is not None and len(text) <= total / 2 + 200:
            tag.decompose()
            removed = True
    return str(soup) if removed else markup


def without_consent_lines(text: str, title: str) -> str:
    if re.search(r"cookie|privacy|consent", title, re.I):
        return text  # a page about cookies
    return "\n".join(line for line in text.split("\n")
                     if not _CONSENT_LINE.search(line))


def all_text(markup: str) -> str:
    """Every line of the body, for pages with no article-like main text."""
    soup = BeautifulSoup(markup, "html.parser")
    for tag in soup(["script", "style", "noscript", "template", "svg"]):
        tag.decompose()
    lines = (soup.body or soup).get_text("\n", strip=True).split("\n")
    return "\n".join(dict.fromkeys(map(_clean, lines)))


def passages(question: str, text: str, limit: int) -> str:
    """Up to `limit` characters: the blocks covering most of the question's
    words, in page order; the start of the page when nothing matches."""
    blocks: list[str] = []
    for line in text.split("\n"):
        line = _clean(line)
        while line:
            cut = line
            if len(line) > 400:
                cut = line[:400].rsplit(" ", 1)[0]
            blocks.append(cut)
            line = line[len(cut):].strip()
    words = relevance.terms(question)
    scores = [relevance.matched(words, block) for block in blocks]
    ranked = sorted(range(len(blocks)), key=lambda i: -scores[i])
    if ranked and scores[ranked[0]]:
        ranked = [i for i in ranked if scores[i]]
    picked: list[int] = []
    used = 0
    for i in ranked:
        if used + len(blocks[i]) > limit:
            if not picked:
                return blocks[i][:limit]
            continue
        picked.append(i)
        used += len(blocks[i]) + 1
    return "\n".join(blocks[i] for i in sorted(picked))
