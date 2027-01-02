"""The "How the search went" part of the usage report, from a logged trace.

Steps logged with their start (`at`) are drawn as a waterfall, as in an APM
trace view: one bar per step on the call's own time axis, so searches that
ran side by side overlap. The numbered list under it is the same steps as
text. Queries, addresses and everything else read from the log are escaped.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from html import escape


# the kinds trace.step() records, each with a fixed color in the report
KINDS = ("plan", "search", "fetch", "filter", "extract", "verify")

# light and dark: the first six categorical slots of the report palette,
# checked for color-blind separation on both card colors
STYLE = """
:root{--k1:#2a78d6;--k2:#eb6834;--k3:#1baf7a;--k4:#eda100;--k5:#e87ba4;
--k6:#008300}
@media (prefers-color-scheme:dark){:root{--k1:#3987e5;--k2:#d95926;
--k3:#199e70;--k4:#c98500;--k5:#d55181;--k6:#008300}}
.wf{display:grid;grid-template-columns:min(16rem,38%) minmax(0,1fr) 4.5rem;
gap:.2rem .5rem;align-items:center;margin:.5rem 0;font-size:.8rem}
.wf-l{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.wf-l.child{padding-left:2.2rem}
.wf-l.parent{font-weight:600}
.wf-t .wf{margin:0}
.wf-t{margin:.5rem 0}
details.wf-g{margin:0;padding:0;border:0;border-radius:0;background:none}
details.wf-g>summary{cursor:pointer;list-style:none;padding:.1rem 0}
details.wf-g>summary::-webkit-details-marker{display:none}
details.wf-g>summary .wf-l::before{content:"▸";display:inline-block;
width:.9rem;color:var(--soft)}
details.wf-g[open]>summary .wf-l::before{content:"▾"}
details.wf-g>summary:focus-visible{outline:2px solid var(--bar)}
div.wf-one .wf-l.parent{padding-left:.9rem}
.wf-lane{position:relative;height:.75rem;border-left:1px solid var(--line);
border-right:1px solid var(--line)}
.wf-bar{position:absolute;top:0;bottom:0;min-width:2px;border-radius:2px;
background:var(--k1)}
.wf-key{display:inline-block;width:.6rem;height:.6rem;margin-right:.3rem;
border-radius:2px;background:var(--k1)}
.wf-axis{display:flex;justify-content:space-between;gap:.5rem;
color:var(--soft);white-space:nowrap}
@media (max-width:40rem){.wf{grid-template-columns:min(9rem,38%) minmax(0,1fr) 3.5rem}
.wf-l.child{padding-left:1.4rem}
.wf-axis span:nth-child(2){display:none}}
.k-search{background:var(--k2)}.k-fetch{background:var(--k3)}
.k-filter{background:var(--k4)}.k-extract{background:var(--k5)}
.k-verify{background:var(--k6)}
"""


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


def ms(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value < 10**9 else None


Span = tuple  # (kind, label, start ms, length ms or None, hover text[, depth])


def waterfall(spans: list[Span], total: float | None = None) -> str:
    """Bars on one time axis. Each span is (kind, label, start ms, length
    ms or None, hover text), plus optionally its depth: 1 for a step under
    the call above it. The kind picks the color. Labels and hover text are
    escaped here."""
    if not spans:
        return ""
    end = max([total or 0.0] + [s[2] + (s[3] or 0) for s in spans])
    end = end or 1.0
    nested = any(s[5:6] == (1,) for s in spans)
    rows: list[tuple[int, str]] = []
    for kind, label, at, took, detail, *depth in spans:
        kind = f" k-{kind}" if kind in KINDS else ""
        left = 100 * at / end
        width = 100 * (took or 0) / end
        level = (" child" if depth == [1] else " parent") if nested else ""
        rows.append((depth[0] if depth else 0,
            f'<span class="wf-l{level}" title="{escape(label)}">'
            f'<span class="wf-key{kind}"></span>{escape(label)}</span>'
            f'<span class="wf-lane" title="{escape(detail)}">'
            f'<span class="wf-bar{kind}" style="left:{min(left, 99.5):.2f}%;'
            f'width:{min(width, 100 - left):.2f}%"></span></span>'
            f'<span class="n">{_number(took) + " ms" if took is not None else "-"}'
            "</span>"))
    axis = ('<span></span><span class="wf-axis"><span>0 ms'
            f"</span><span>{_number(end / 2)} ms</span><span>{_number(end)} "
            "ms</span></span><span></span>")
    if not nested:
        return f'<div class="wf">{axis}{"".join(r for _, r in rows)}</div>'
    # each call opens and closes with its steps; all share one axis
    blocks, i = [], 0
    while i < len(rows):
        head, i = rows[i][1], i + 1
        steps = []
        while i < len(rows) and rows[i][0] == 1:
            steps.append(rows[i][1])
            i += 1
        blocks.append(
            f'<details class="wf-g"><summary class="wf">{head}</summary>'
            f'<div class="wf">{"".join(steps)}</div></details>' if steps
            else f'<div class="wf wf-one">{head}</div>')
    return (f'<div class="wf-t"><div class="wf">{axis}</div>'
            + "".join(blocks) + "</div>")


def _step_label(step: dict) -> str:
    """What the step did, with the query or page it worked on."""
    kind, source = _text(step.get("kind")), _text(step.get("source"))
    asked = step.get("queries")
    asked = [q for q in asked if isinstance(q, str)] \
        if isinstance(asked, list) else []
    query, url = _text(step.get("query")), _text(step.get("url"))
    if kind == "plan" and (asked or query):
        return "rewrite: " + " | ".join(asked or [query])
    name = " ".join(filter(None, (kind, source)))
    if query:
        return f"{name}: {query}"
    return f"{name}: {url}" if url else name


def _step_span(step: dict) -> Span:
    kind = _text(step.get("kind"))
    label = _step_label(step)
    seen, kept = _number(step.get("in")), _number(step.get("kept"))
    detail = ", ".join(filter(None, (
        label,
        f"{kept} of {seen} kept" if seen and kept else kept and f"{kept} kept",
        "from cache" if step.get("cached") is True else "",
        _text(step.get("error")) and f"problem: {_text(step.get('error'))}",
    )))
    return kind, label, ms(step.get("at")) or 0.0, ms(step.get("ms")), detail


def step_spans(trace: object) -> tuple[list[Span], bool]:
    """The call's steps as spans, and whether they have start times (else
    each starts at 0)."""
    steps = trace.get("steps") if isinstance(trace, dict) else None
    steps = [s for s in steps if isinstance(s, dict)] \
        if isinstance(steps, list) else []
    timed = bool(steps) and all(ms(s.get("at")) is not None for s in steps)
    return list(map(_step_span, steps)), timed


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
    timed = steps and all(ms(s.get("at")) is not None for s in steps)
    spans = list(map(_step_span, steps))
    if timed:
        chart = waterfall(spans, ms(trace.get("ms")))
    elif any(length is not None for _, _, _, length, _ in spans):
        # older lines have lengths but no start times: bars from zero
        chart = ('<p class="figures">How long each step took. Start times '
                 "were not recorded, so steps that ran side by side are not "
                 "shown overlapping.</p>"
                 + waterfall([(k, lbl, 0.0, length, d)
                              for k, lbl, _, length, d in spans]))
    else:
        chart = ""
    total = ms(trace.get("ms"))
    took = f" &middot; {_number(total)} ms" if total else ""
    return ("<p><strong>How the search went</strong>"
            f"{took}</p>" + ended + chart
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
