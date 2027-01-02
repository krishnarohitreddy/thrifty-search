"""
The one place that decides who answers a web_search question.

Routes are tried in order; each returns None for questions that are not
its own (or when its source fails), and web search takes whatever is left.
Routing is rule-based, so it costs no LLM call.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from . import config
from . import instant
from . import intents
from . import live
from . import middleware as mw
from . import news
from . import trace
from . import verticals
from . import weather
from . import yearly_limits

logger = logging.getLogger(__name__)

Route = Callable[[str], "dict[str, Any] | None"]

# looked up at call time so that each path can be patched in tests
ROUTES: tuple[Route, ...] = (
    # exact matches only, so it may go first
    lambda q: yearly_limits.lookup(q),
    lambda q: weather.lookup(q) if config.route_enabled("weather") else None,
    lambda q: news.lookup(q) if config.route_enabled("news") else None,
    lambda q: instant.lookup(q),
    lambda q: verticals.lookup(q),
)


def is_volatile(question: str) -> bool:
    """True when a day-old cached page would likely be wrong."""
    return (weather.is_time_sensitive(question)
            or live.is_time_sensitive(question)
            or intents.kind(question) in ("quote", "sports", "crypto",
                                          "jobs", "local"))


def answer(question: str) -> dict[str, Any]:
    """Answer from the first live route that claims the question, else
    from web search. A route may leave a notice for whoever answers."""
    unmatched = ""
    for route in ROUTES:
        try:
            found = route(question)
        except Exception as e:  # a broken route must not fail the call
            logger.warning("live route failed: %s: %s", type(e).__name__, e)
            trace.step("search", "live route", kept=0,
                       error=trace.error_name(e))
            continue
        if found is None:
            continue
        if "unmatched" in found:
            unmatched = found["unmatched"]
            trace.step("search", "live route", kept=0, error="nothing_current")
            continue
        _traced(found)
        return _noted(found, unmatched)
    # a day-old cached page is wrong for "weather today"
    res = mw.run(question,
                 use_cache=not (unmatched or is_volatile(question)))
    return _noted(res, unmatched)


def _traced(found: dict[str, Any]) -> None:
    """Record a live route's answer, or that it knows there is none."""
    kept = len((found.get("payload") or {}).get("records") or [])
    trace.step("search", str(found.get("primary_engine") or "live route"),
               kept=kept, ms=(found.get("timings") or {}).get("total_ms"),
               cached=bool(found.get("cache_hit")))
    if not kept:
        trace.decide("search", "no_live_value")


def _noted(res: dict[str, Any], notice: str) -> dict[str, Any]:
    if notice:
        res["notice"] = " ".join(filter(None, (notice, res.get("notice"))))
    return res
