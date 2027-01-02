"""The "How the search went" part of the usage report, from a logged trace.

Queries, addresses and everything else read from the log are escaped.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from html import escape


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    return f"{value:,.0f}"


def _decided(trace: object) -> tuple[str, str] | None:
    """(step, reason) that left a call without an answer, if one did."""
    found = trace.get("decided_by") if isinstance(trace, dict) else None
    if not isinstance(found, dict):
        return None
    return _text(found.get("step")), _text(found.get("reason"))


def _step(step: dict) -> str:
    asked = step.get("queries")
    asked = asked if isinstance(asked, list) else [step.get("query")]
    drops = step.get("drops")
    drops = drops if isinstance(drops, dict) else {}
    seen, kept = _number(step.get("in")), _number(step.get("kept"))
    tokens_in, tokens = (_number(step.get(k)) for k in ("tokens_in", "tokens"))
    ms = _number(step.get("ms"))
    figures = (
        f"{kept} of {seen} kept" if seen and kept else kept and f"{kept} kept",
        *(f"{_number(n)} dropped: {name}" for name, n in drops.items()),
        f"{tokens_in} to {tokens} tokens" if tokens_in and tokens
        else tokens and f"{tokens} tokens",
        ms and f"{ms} ms",
        "from cache" if step.get("cached") is True else "",
        _text(step.get("error")) and f"problem: {_text(step.get('error'))}",
    )
    parts = (
        f"<strong>{escape(_text(step.get('kind')))}</strong> "
        + escape(_text(step.get("source"))),
        escape("; ".join(filter(None, map(_text, asked)))),
        escape(_text(step.get("url"))),
        escape(", ".join(filter(None, figures))),
    )
    return "<li>" + "<br>".join(filter(None, parts)) + "</li>"


def steps_block(trace: object) -> str:
    """The steps of one call, or "" when its line has none."""
    steps = trace.get("steps") if isinstance(trace, dict) else None
    steps = [s for s in steps if isinstance(s, dict)] \
        if isinstance(steps, list) else []
    decided = _decided(trace)
    if not steps and not decided:
        return ""
    ended = (f"<p>No answer. Decided at: {escape(decided[0])} "
             f"({escape(decided[1])})</p>" if decided else "")
    omitted = _number(trace.get("steps_omitted"))
    return ("<p><strong>How the search went</strong></p>" + ended
            + f"<ol>{''.join(map(_step, steps))}</ol>"
            + (f"<p>{omitted} more steps were not stored.</p>"
               if omitted else ""))


def failures(traces: Iterable[object]) -> str:
    """One line counting the calls without an answer by deciding step."""
    counts = Counter(filter(None, map(_decided, traces)))
    if not counts:
        return ""
    listed = ", ".join(f"{step} ({reason}) {n:,}"
                       for (step, reason), n in counts.most_common(10))
    return ('<p class="note">Calls without an answer, by the step that '
            f"decided it: {escape(listed)}.</p>")
