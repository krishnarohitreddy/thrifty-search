"""
Official yearly tax limits, answered from yearly_limits.json.

Every value was read in the irs.gov document named beside it. A question is
answered only when each of its words is one this module understands, so an
extra qualifier (a state, a SIMPLE plan, an income limit, a lifetime gift
amount) goes to web search instead of getting the nearest federal figure.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import date
from functools import cache
from importlib import resources
from typing import Any

from . import live

_PHRASES = (
    (r"\b(401|403) ?\(? ?([kb])\b\)?", r"\1\2"),
    (r"\bage[ds]? ", ""),
    (r"\b60 ?(?:-|to|through) ?63\b", "6063"),
    (r"\b(50|55|65) ?\+", r"\1 over"),
    (r"\bcatch[- ]?ups?\b", "catchup"),
    (r"\b(?:carry[- ]?over|carry[- ]?forward|roll[- ]?over)\b", "carryover"),
    (r"\bheads? of (?:a )?households?\b", "hoh"),
    (r"\bself[- ]only\b", "self"),
    (r"\btax[- ]free\b", "taxfree"),
    (r"\bhealth ?care\b", "health"),
    (r"\bflexible spending (?:account|arrangement)s?\b", "fsa"),
    (r"\bhealth savings accounts?\b", "hsa"),
)

_COMMON = frozenset(
    "what is are was the a an of for in on to i my me we you can how much do "
    "does irs us federal tax taxes year annual yearly this current limit "
    "limits max maximum amount much new".split())
_GIVING = frozenset("contribute contribution contributions put into allowed "
                    "allowable".split())
_FILING = {
    "single": "single unmarried individual individuals",
    "joint": "joint jointly married couple couples",
    "separate": "separate separately",
    "hoh": "hoh",
}
_ADDITIONAL = frozenset("additional extra blind senior seniors 65 over "
                        "older and or".split())


@dataclass(frozen=True)
class _Value:
    year: str
    item: str
    variant: str
    amount: int
    source: str
    checked_on: str

    @property
    def dollars(self) -> str:
        return f"${self.amount:,}"


@cache
def _table() -> dict[tuple[str, str, str], _Value]:
    text = (resources.files(__package__) / "yearly_limits.json").read_text(
        encoding="utf-8")
    values = (_Value(**row) for row in json.loads(text))
    return {(v.year, v.item, v.variant): v for v in values}


Parts = list[tuple[str, str, str]]  # (label, item, variant)


def _allowed(words: set[str], *vocabulary: str | frozenset[str]) -> bool:
    known = set(_COMMON)
    for group in vocabulary:
        known |= set(group.split()) if isinstance(group, str) else group
    return words <= known


def _retirement(words: set[str], plan: str) -> tuple[str, Parts] | None:
    name = "/".join(p for p in ("401k", "403b") if p in words)
    vocabulary = ("401k 403b employee elective deferral deferrals defer "
                  "catchup 50 6063 over older and")
    if not _allowed(words, vocabulary, _GIVING):
        return None
    standard = (f"{name} catch-up, age 50+", f"{plan}-catch-up", "50")
    higher = (f"{name} catch-up, age 60-63", f"{plan}-catch-up", "60-63")
    if "catchup" in words:
        if "6063" in words:
            return "catch-up", [higher]
        return "catch-up", [standard, higher]
    if words & {"50", "6063", "over", "older"}:
        return None  # deferral plus catch-up: not one table value
    if not words & ({"limit", "limits", "max", "maximum", "much", "deferral",
                     "deferrals"} | _GIVING):
        return None
    return "employee deferral limit", [
        (f"{name} employee deferral", f"{plan}-deferral", ""),
        ("catch-up age 50+", f"{plan}-catch-up", "50"),
        ("catch-up age 60-63", f"{plan}-catch-up", "60-63")]


def _ira(words: set[str]) -> tuple[str, Parts] | None:
    if not _allowed(words, "ira iras roth traditional catchup 50 over older",
                    _GIVING):
        return None
    catch_up = ("IRA catch-up, age 50+", "ira-catch-up", "50")
    if "catchup" in words:
        return "IRA catch-up", [catch_up]
    if words & {"50", "over", "older"} or not words & (
            {"limit", "limits", "max", "maximum", "much"} | _GIVING):
        return None
    return "IRA contribution limit", [
        ("traditional and Roth IRA combined", "ira-contribution", ""),
        ("catch-up age 50+", "ira-catch-up", "50")]


def _hsa(words: set[str]) -> tuple[str, Parts] | None:
    vocabulary = "hsa hsas self individual single family coverage and"
    if not _allowed(words, vocabulary, _GIVING) or not words & (
            {"limit", "limits", "max", "maximum", "much"} | _GIVING):
        return None
    wanted = [name for name, marks in (
        ("self", {"self", "individual", "single"}), ("family", {"family"}))
        if words & marks] or ["self", "family"]
    labels = {"self": "HSA self-only", "family": "HSA family"}
    return "HSA contribution limit", [
        (labels[name], "hsa-contribution", name) for name in wanted]


def _fsa(words: set[str]) -> tuple[str, Parts] | None:
    vocabulary = ("fsa fsas health medical carryover salary reduction "
                  "unused")
    if not _allowed(words, vocabulary, _GIVING):
        return None
    limit = ("health FSA salary reduction", "fsa-contribution", "")
    carryover = ("maximum carryover, if the plan allows it", "fsa-carryover",
                 "")
    if "carryover" in words:
        return "health FSA carryover", [carryover]
    if not words & ({"limit", "limits", "max", "maximum", "much"} | _GIVING):
        return None
    return "health FSA limit", [limit, carryover]


def _gift(words: set[str]) -> tuple[str, Parts] | None:
    # "exemption" usually means the lifetime amount, which is not here
    vocabulary = ("gift gifts give exclusion taxfree free per person "
                  "recipient without")
    if not _allowed(words, vocabulary) or not words & {
            "exclusion", "annual", "limit", "limits", "taxfree", "free"}:
        return None
    return "gift tax annual exclusion", [
        ("per recipient", "gift-exclusion", "")]


def _deduction(words: set[str]) -> tuple[str, Parts] | None:
    filing = " ".join(_FILING.values()) + " filing filer filers status"
    if not _allowed(words, "standard deduction deductions", filing,
                    _ADDITIONAL):
        return None
    named = [status for status, marks in _FILING.items()
             if words & set(marks.split())]
    if "separate" in named:  # "married filing separately"
        named = [s for s in named if s != "joint"]
    if len(named) > 1:
        return None
    statuses = named or ["single", "joint", "separate", "hoh"]
    labels = {"single": "single", "joint": "married filing jointly",
              "separate": "married filing separately",
              "hoh": "head of household"}
    base = [(labels[s], "standard-deduction", s) for s in statuses]
    if not words & (_ADDITIONAL - {"and", "or"}):
        return "standard deduction", base
    married = {"joint", "separate"}
    extra = []
    if married & set(statuses):
        extra.append(("additional per age-65+ or blind condition, married",
                      "additional-deduction", "married"))
    if set(statuses) - married:
        extra.append(("additional per age-65+ or blind condition, unmarried",
                      "additional-deduction", "unmarried"))
    return "additional standard deduction", extra + base


def _topic(words: set[str]) -> tuple[str, Parts] | None:
    found = []
    if words & {"401k", "403b"}:
        found.append(_retirement(words, "401k"))
    if words & {"ira", "iras"}:
        found.append(_ira(words))
    if words & {"hsa", "hsas"}:
        found.append(_hsa(words))
    if words & {"fsa", "fsas"}:
        found.append(_fsa(words))
    if words & {"gift", "gifts"}:
        found.append(_gift(words))
    if {"standard"} <= words and words & {"deduction", "deductions"}:
        found.append(_deduction(words))
    return found[0] if len(found) == 1 else None


def records_for(question: str,
                today: date | None = None) -> list[dict[str, str]] | None:
    """The table record that answers the question, or None."""
    text = live.normalise(question)
    for pattern, replacement in _PHRASES:
        text = re.sub(pattern, replacement, text)
    words = set(re.split(r"[\s/-]+", text)) - {""}
    years = {w for w in words if re.fullmatch(r"20\d\d", w)}
    if len(years) > 1:
        return None
    year = years.pop() if years else str((today or date.today()).year)
    topic = _topic(words - {year})
    if topic is None:
        return None
    title, parts = topic
    table = _table()
    rows = [(label, table.get((year, item, variant)))
            for label, item, variant in parts]
    if any(value is None for _, value in rows):
        return None
    figures = "; ".join(f"{label}: {value.dollars}" for label, value in rows)
    first = rows[0][1]
    sources = list(dict.fromkeys(value.source for _, value in rows))
    also = f" Also: {' '.join(sources[1:])}" if sources[1:] else ""
    return [{
        "sub_query": question,
        "title": f"{year} {title} (IRS)",
        "url": first.source,
        "snippet": f"Tax year {year}. {figures}. Checked on "
                   f"{first.checked_on}.{also}",
    }]


def lookup(question: str) -> dict[str, Any] | None:
    """Answer from the official table, or None to leave it to web search."""
    started = time.perf_counter()
    records = records_for(question)
    if records is None:
        return None
    return live.result(question, records, mode="table", engine="irs-table",
                       cache_hit=False, started=started)
