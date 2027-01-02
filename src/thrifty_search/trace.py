"""How one search went, step by step, for the request log.

A tool call opens a trace with begin(); whatever runs during the call adds
steps to it, and finish() returns the dict that is logged. Each step has a
kind (plan, search, fetch, filter, extract or verify) and only the fields that
apply: source, query, queries, url, in, kept, drops, tokens_in, tokens, ms,
cached and error, and `at`: when it started, in ms from the start of the
call, so the report can draw it on a timeline. The trace's own `ms` is how
long the whole call took. Page and result text is never recorded.

A filter step is added only when something was removed or shortened. `drops`
and `error` are short fixed labels. THRIFTY_SEARCH_TRACE=counts leaves out
queries and addresses.

Outside a traced call every function here does nothing, and none of them
raises: a trace must never break the search it describes.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from typing import Any, TypeVar

import httpx

from . import safefetch

logger = logging.getLogger(__name__)

TRACE_ENV = "THRIFTY_SEARCH_TRACE"
# one stored trace; a normal search needs well under half of this
MAX_CHARS = 8_000
MAX_STEPS = 500
MAX_TEXT_CHARS = 200
MAX_QUERIES = 10
# what THRIFTY_SEARCH_TRACE=counts leaves out
_DETAIL = ("query", "queries", "url")

Step = dict[str, Any]
T = TypeVar("T")


def _label(text: object) -> str:
    """`text` if it is a short plain label, so that no address, key or page
    text can get in through an error message."""
    text = str(text)
    return text if re.fullmatch(r"[\w ()/-]{1,60}", text) else "other"


def error_name(error: BaseException) -> str:
    """What went wrong: an HTTP status or the exception's type, never its
    message, which can quote the request."""
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    return type(error).__name__


def _without_detail(step: Step) -> Step:
    return {k: v for k, v in step.items() if k not in _DETAIL}


def _size(value: object) -> int:
    return len(json.dumps(value))


class Trace:
    """The steps of one call. Threads share it; adding after close() does
    nothing, so a search that outlives its call cannot reach the next one."""

    def __init__(self) -> None:
        self._steps: list[Step] = []
        self._decided: dict[str, str] | None = None
        self._open = True
        self._lock = threading.Lock()
        self.started = time.perf_counter()

    def add(self, step: Step) -> None:
        with self._lock:
            if self._open and len(self._steps) < MAX_STEPS:
                self._steps.append(step)

    def decide(self, step: str, reason: str) -> None:
        with self._lock:
            if self._open:
                self._decided = {"step": step, "reason": reason}

    def close(self, refused: bool) -> dict[str, Any]:
        with self._lock:
            self._open = False
        counts_only = os.environ.get(TRACE_ENV, "").strip().lower() in (
            "counts", "0")
        steps = self._steps
        if counts_only:
            steps = [_without_detail(s) for s in steps]
        out: dict[str, Any] = {
            "detail": "counts" if counts_only else "full",
            "ms": round((time.perf_counter() - self.started) * 1000, 1)}
        if refused and self._decided:
            out["decided_by"] = self._decided
        return {**out, **_fitted(steps)}


def _fitted(steps: list[Step]) -> dict[str, Any]:
    """The steps within MAX_CHARS: without their queries and addresses if
    need be, then without page fetches and the oldest steps."""
    if _size(steps) <= MAX_CHARS:
        return {"steps": steps}
    steps = [_without_detail(s) for s in steps]
    sizes = [_size(s) + 2 for s in steps]
    excess = sum(sizes) - MAX_CHARS
    omitted = set()
    for i in sorted(range(len(steps)),
                    key=lambda i: (steps[i]["kind"] != "fetch", i)):
        if excess <= 0:
            break
        omitted.add(i)
        excess -= sizes[i]
    out: dict[str, Any] = {
        "detail": "counts",
        "steps": [s for i, s in enumerate(steps) if i not in omitted]}
    if omitted:
        out["steps_omitted"] = len(omitted)
    return out


_CURRENT: ContextVar[Trace | None] = ContextVar("trace", default=None)


def begin() -> None:
    """Start the trace of a tool call."""
    _CURRENT.set(Trace())


def finish(*, refused: bool = False) -> dict[str, Any] | None:
    """End the trace and return it for the log. What decided a refusal is
    included only when the call was refused."""
    current = _CURRENT.get()
    _CURRENT.set(None)
    try:
        return current.close(refused) if current else None
    except Exception as e:
        logger.debug("trace not kept: %s", type(e).__name__)
        return None


def carry(function: Callable[..., T]) -> Callable[..., T]:
    """`function` for a worker thread, adding to this thread's trace."""
    current = _CURRENT.get()

    @functools.wraps(function)
    def run(*args: Any, **kwargs: Any) -> T:
        token = _CURRENT.set(current)
        try:
            return function(*args, **kwargs)
        finally:
            _CURRENT.reset(token)
    return run


def decide(step: str, reason: str) -> None:
    """Name the kind of step that left the call without an answer, and the
    reason the caller is given. The last one named counts."""
    if current := _CURRENT.get():
        current.decide(step, _label(reason))


def step(kind: str, source: str = "", *, query: str = "",
         queries: Iterable[str] = (), url: str = "", seen: int | None = None,
         kept: int | None = None, drops: Mapping[str, int] | None = None,
         tokens_in: int | None = None, tokens: int | None = None,
         started: float | None = None, ms: float | None = None,
         cached: bool = False, error: str = "") -> None:
    """Add one step. `started` is a time.perf_counter() value; `seen` is
    logged as "in"."""
    current = _CURRENT.get()
    if current is None:
        return
    try:
        now = time.perf_counter()
        if started is not None:
            ms = (now - started) * 1000
        # a step reported when it ended began `ms` earlier
        at = max(0.0, (now - current.started) * 1000 - (ms or 0))
        drops = {_label(k): n for k, n in (drops or {}).items() if n}
        fields = {
            "source": source,
            "query": query[:MAX_TEXT_CHARS],
            "queries": [q[:MAX_TEXT_CHARS] for q in queries][:MAX_QUERIES],
            "url": safefetch.redact(url)[:MAX_TEXT_CHARS] if url else "",
            "in": seen, "kept": kept, "drops": drops,
            "tokens_in": tokens_in, "tokens": tokens,
            "at": round(at, 1),
            "ms": None if ms is None else round(ms, 1),
            "cached": cached or None,
            "error": _label(error) if error else "",
        }
        current.add({"kind": kind, **{k: v for k, v in fields.items()
                                      if v not in (None, "", [], {})}})
    except Exception as e:
        logger.debug("trace step not kept: %s", type(e).__name__)


def searched(source: str, query: str, results: list[dict] | None = None, *,
             started: float | None = None, cached: bool = False,
             error: str = "") -> None:
    """Add a search step for the results one source gave."""
    if _CURRENT.get() is None:
        return
    found = results or []
    chars = sum(len(str(r.get(k) or "")) for r in found
                for k in ("title", "snippet"))
    step("search", source, query=query, kept=len(found), tokens=chars // 4,
         started=started, cached=cached, error=error)


def searches(source: str) -> Callable[[Callable[..., list]],
                                      Callable[..., list]]:
    """Decorator for a function that asks one source: f(query, ...) -> list.
    A raised error is recorded and passed on."""
    def decorate(function: Callable[..., list]) -> Callable[..., list]:
        @functools.wraps(function)
        def run(query: str, *args: Any, **kwargs: Any) -> list:
            started = time.perf_counter()
            try:
                found = function(query, *args, **kwargs)
            except Exception as e:
                searched(source, query, started=started, error=error_name(e))
                raise
            searched(source, query, found, started=started)
            return found
        return run
    return decorate


def filtered(source: str, reason: str, before: Iterable[dict],
             after: Iterable[dict]) -> None:
    """Add a filter step if `after` lacks addresses that `before` had."""
    if _CURRENT.get() is None:
        return
    had = {r.get("url") for r in before}
    lost = had - {r.get("url") for r in after}
    if lost:
        step("filter", source, seen=len(had), kept=len(had) - len(lost),
             drops={reason: len(lost)})
