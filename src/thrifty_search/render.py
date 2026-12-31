"""The compact form of web_search records that the caller sees."""

from __future__ import annotations

import json
from typing import Any

from . import middleware as mw
from .cleantext import clean

# a normal reply stays under this even when the budget allows more
TYPICAL_TOKENS = 600
MAX_RECORDS = 6
# (snippet, key_facts) characters: the first record carries the answer
_FIRST = (500, 600)
_OTHER = (200, 220)


def dumps(value: Any) -> str:
    return clean(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _trim(record: dict[str, str], limits: tuple[int, int]) -> dict[str, str]:
    snippet = record.get("snippet", "")[:limits[0]]
    facts = record.get("key_facts", "")[:limits[1]]
    # key_facts often repeats the snippet
    if facts and facts.rstrip(". ") in snippet:
        facts = ""
    out = {**record, "snippet": snippet, "key_facts": facts}
    out.pop("sub_query", None)
    return {k: v for k, v in out.items() if v}


def _pick(records: list[dict[str, str]]) -> list[dict[str, str]]:
    """Up to MAX_RECORDS, keeping the order and at least one record for
    every part of a multi-part question."""
    firsts: dict[str, int] = {}
    for i, record in enumerate(records):
        firsts.setdefault(record.get("sub_query", ""), i)
    keep = set(firsts.values())
    for i in range(len(records)):
        if len(keep) >= MAX_RECORDS:
            break
        keep.add(i)
    return [records[i] for i in sorted(keep)]


def compact(records: list[dict[str, str]], budget: int,
            first: tuple[int, int] = _FIRST,
            other: tuple[int, int] = _OTHER) -> list[dict[str, str]]:
    out = [t for i, r in enumerate(_pick(records))
           if (t := _trim(r, other if i else first))]
    while len(out) > 3 and mw.est_tokens(dumps(out)) > budget:
        out.pop()
    return out
