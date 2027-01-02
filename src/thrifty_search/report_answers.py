"""The "Answer" block of the usage report, built from a logged response.

Every value here is untrusted third-party text: it is all escaped, and only
http(s) URLs become links.
"""

from __future__ import annotations

from html import escape
from urllib.parse import urlsplit

from . import report_trace


def _text(value: object) -> str:
    if isinstance(value, list):
        return "; ".join(filter(None, map(_text, value)))
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _link(value: object) -> str:
    url = _text(value)
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return escape(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return escape(url)
    return (f'<a href="{escape(url)}" rel="noopener noreferrer" '
            f'referrerpolicy="no-referrer">{escape(url)}</a>')


def _paragraph(label: str, value: object) -> str:
    text = _text(value)
    return f"<p><strong>{label}:</strong> {escape(text)}</p>" if text else ""


def _items(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _record(record: dict) -> str:
    lines = [
        f"<strong>{escape(_text(record.get('title')))}</strong>",
        _link(record.get("url")),
        escape(_text(record.get("snippet"))),
        escape(_text(record.get("key_facts"))),
    ]
    return "<li>" + "<br>".join(filter(None, lines)) + "</li>"


def _offer(offer: dict) -> str:
    price = offer.get("price")
    amount = (f"${price:,.2f}"
              if isinstance(price, (int, float)) and not isinstance(price, bool)
              else _text(price))
    seller = _text(offer.get("seller"))
    lines = [
        escape(" at ".join(filter(None, (amount, seller)))),
        escape(_text(offer.get("title"))),
        _link(offer.get("url")),
        escape(_text(offer.get("why") or offer.get("why_not"))),
    ]
    return "<li>" + "<br>".join(filter(None, lines)) + "</li>"


def _offers(heading: str, offers: list[dict]) -> str:
    if not offers:
        return ""
    return (f"<p><strong>{heading}</strong></p>"
            f"<ul>{''.join(map(_offer, offers))}</ul>")


def _product(response: dict) -> str:
    # compact replies use pick/alternatives; detailed ones the longer names
    pick = response.get("pick") or response.get("trusted_pick")
    pick = pick if isinstance(pick, dict) else None
    others = _items(response.get("alternatives"))
    if not others and pick:
        chosen = (pick.get("price"), pick.get("seller"))
        others = [o for o in _items(response.get("offers_passed_gate"))
                  if (o.get("price"), o.get("seller")) != chosen]
    wanted = response.get("at_wanted_seller")
    handed = response.get("fallback")
    handed = handed if isinstance(handed, dict) else {}
    return "".join((
        _paragraph("Refused", response.get("refusal")),
        _paragraph("Suggested web search", handed.get("query")),
        _offers("Picks", _items(response.get("picks"))),
        _offers("Pick", [pick] if pick else []),
        _offers("Alternatives", others),
        _offers("At the seller you asked for",
                [wanted] if isinstance(wanted, dict) else []),
        _offers("Near misses (not an answer)",
                _items(response.get("near_misses"))),
        _offers("Unverified offers (not an answer)",
                _items(response.get("unverified_offers")
                       or response.get("untrusted_offers"))),
        _paragraph("Caveat", response.get("caveat")),
        _paragraph("Note", response.get("note")),
        _paragraph("Search error", response.get("serper_error")),
    ))


def _page(response: dict) -> str:
    items = "".join(
        "<li>" + escape(" | ".join(filter(None, (
            _text(p.get("name")), _text(p.get("price")),
            _text(p.get("was_price")) and f"was {_text(p.get('was_price'))}"))))
        + "</li>" for p in _items(response.get("products")))
    return "".join((
        _paragraph("Status", response.get("status")),
        _paragraph("Notice", response.get("notice")),
        f"<p>{_link(response.get('url'))}</p>",
        f"<ul>{items}</ul>" if items else "",
        _paragraph("Text", response.get("text")),
    ))


def answer_block(tool: str, response: object, trace: object = None) -> str:
    """A collapsed block showing what the caller got back, and how."""
    if not isinstance(response, dict):
        body = "<p>No answer was stored for this call.</p>"
    elif tool == "product_search":
        body = _product(response)
    elif tool == "read_page":
        body = _page(response)
    else:
        records = "".join(map(_record, _items(response.get("records"))))
        body = (_paragraph("Notice", response.get("notice"))
                + (f"<ol>{records}</ol>" if records
                   else "<p>No records were returned.</p>"))
    return (f'<details class="a"><summary>Answer</summary>{body}'
            f"{report_trace.steps_block(trace)}</details>")
