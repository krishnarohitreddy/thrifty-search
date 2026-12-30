"""
Shared plumbing for the live-data paths (news.py, instant.py).

Each path returns a result shaped like middleware.run(), or None so the
normal search takes over.
"""

from __future__ import annotations

import json
import re
import time
from urllib.parse import urlencode
from typing import Any

from . import middleware as mw
from . import tiers

USER_AGENT = "thrifty-search/0.2 (open-source)"
HEADERS = {"User-Agent": USER_AGENT}
TIMEOUT_S = 6.0

_VOLATILE = re.compile(
    r"\b(today|tonight|yesterday|now|current(?:ly)?|latest|live|breaking|"
    r"news|headlines?|score|stock price|share price|exchange rate|"
    r"this (?:week|month))\b", re.I)


def is_time_sensitive(question: str) -> bool:
    """True when a day-old cached search payload would likely be wrong."""
    return bool(_VOLATILE.search(question))


def normalise(question: str) -> str:
    """Lower-case, apostrophe- and punctuation-free form for intent regexes."""
    text = question.lower().replace("\u2019", "'")
    text = re.sub(r"\b(what|how|who|it|that)'?s\b", r"\1 is", text)
    text = re.sub(r"[?!;:\"(),]|\.(?=\s|$)", " ", text)
    return " ".join(text.split())


def search_link(question: str) -> str:
    """Where the user can look for themselves; a long question is cut."""
    words = question[:80]
    if len(question) > 80:
        words = words.rsplit(" ", 1)[0]
    return "https://duckduckgo.com/?" + urlencode({"q": words, "kp": "1"})


def result(question: str, records: list[dict[str, str]], *, mode: str,
           engine: str, cache_hit: bool,
           started: float) -> dict[str, Any]:
    """Wrap records in the middleware.run() result shape, within budget."""
    payload = {"question": question, "records": records}
    mw._enforce_budget(payload)
    total_ms = round((time.perf_counter() - started) * 1000, 1)
    return {
        "question": question,
        "cache_hit": cache_hit,
        "sub_queries": list(dict.fromkeys(r["sub_query"] for r in records)),
        "planner": {"mode": mode, "planner_ms": 0.0},
        "payload": payload,
        "payload_tokens_est": mw.est_tokens(json.dumps(payload)),
        "n_records": len(payload["records"]),
        "primary_engine": engine,
        "tier": tiers.current_tier(),
        "assist": None,
        "engine_served": {engine: 1},
        "source_stats": {},
        "timings": {"total_ms": total_ms},
    }
