"""Daily view of the request log as one self-contained, offline HTML file.

Run `thrifty-search report`. The page holds your queries, so
it is written owner-only and never inside a git work tree on request. It has
no scripts or external assets, and its Content-Security-Policy blocks both.
Its feedback links send nothing until one is clicked; see feedback.py.

Searches made for one question are listed under it, with a timeline of the
calls and, when the Claude Code hook logged it, the final answer. That line
names the searches it was written from (see replies.py), so sessions that
search at the same time are kept apart. The heading is the user's exact
message from it, else the short user_question the caller passed. Calls with
neither are grouped when they ran close together.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import webbrowser
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import escape
from itertools import groupby
from pathlib import Path

from . import (localdata, log_retention, private_files, replies,
               report_answers, report_trace, request_log)

CSP = ("default-src 'none'; style-src 'unsafe-inline'; "
       "base-uri 'none'; form-action 'none'")
# larger values are not token counts, and would distort the totals
_MAX_TOKENS = 10**12
# the newest queries listed one by one; day and total figures cover all
MAX_ROWS = 200
# calls with no question named, this close together, were made for one
GROUP_GAP_S = 90
# and a run of them is cut here, or a busy hour would be one question
GROUP_MAX_S = 10 * 60
# the same question asked again after this long is asked anew
QUESTION_GAP_S = 30 * 60
# the transcript's clock and the log's are read at slightly different moments
_CLOCK_SLACK = timedelta(seconds=2)
_SECURITY_URL = ("https://github.com/krishnarohitreddy/thrifty-search/"
                 "security/advisories/new")

_STYLE = """
:root{color-scheme:light dark;--bg:#f1f5f9;--card:#fff;--ink:#0f172a;
--soft:#475569;--line:#cbd5e1;--bar:#2563eb}
@media (prefers-color-scheme:dark){:root{--bg:#0f172a;--card:#1e293b;
--ink:#f1f5f9;--soft:#94a3b8;--line:#334155;--bar:#60a5fa}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:60rem;padding:1rem;background:var(--bg);
color:var(--ink);font:15px/1.5 system-ui,sans-serif}
h1{font-size:1.4rem}
.note,dt,.figures{color:var(--soft);font-size:.875rem}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(10rem,1fr));
gap:.75rem;margin:0}
dl div,details{background:var(--card);border:1px solid var(--line);
border-radius:.5rem;padding:.75rem}
dd{margin:0;font-size:1.5rem;font-weight:700}
details{margin:.5rem 0}
summary{cursor:pointer}
.figures{display:block}
.track{display:block;height:.5rem;margin-top:.35rem;background:var(--line);
border-radius:.25rem}
.bar{display:block;height:100%;background:var(--bar);border-radius:.25rem}
.scroll{overflow-x:auto;margin-top:.5rem}
table{width:100%;min-width:32rem;border-collapse:collapse}
th,td{text-align:left;padding:.3rem .5rem;border-top:1px solid var(--line);
vertical-align:top}
.n{text-align:right;white-space:nowrap}
td.q{overflow-wrap:anywhere}
details.a{margin:.25rem 0;padding:0;border:0;background:none}
details.a ol,details.a ul{padding-left:1.25rem}
a{color:var(--bar)}
tr.g td{border-top:2px solid var(--line)}
tr.t td{border-top:0;padding-top:0}
.reply{white-space:pre-wrap;overflow-wrap:anywhere;max-width:70ch;margin:.25rem 0 .5rem}
tr.sub td:first-child{padding-left:1.25rem}
@media (max-width:40rem){thead{display:none}
table,tbody,tr,td{display:block}table{min-width:0}
td,tr.g td,tr.t td{border:0;padding:.1rem 0}td:empty{display:none}
tr{border-top:1px solid var(--line);padding:.3rem 0}
tr.g{border-top-width:2px}tr.t{border:0}tr.sub,tr.t{padding-left:.75rem}
tr.sub td:first-child{padding-left:0}
td.n{display:inline-block;margin-right:1rem;color:var(--soft)}
td.n:nth-child(4)::before{content:"Tokens returned: "}
td.n:nth-child(5)::before{content:"Est. saved: "}}
.send{display:inline-block;padding:.4rem .9rem;border-radius:.5rem;
background:var(--card);border:1px solid var(--bar);font-weight:700}
"""


@dataclass(frozen=True)
class Call:
    """One logged search call, with its time in the local zone."""

    at: datetime
    query: str
    tool: str
    tokens: int | None
    saved: int | None
    cache_hit: bool
    response: object = None
    trace: object = None
    user_question: str | None = None
    # how long the call took, when the line says
    ms: float | None = None
    # final answers only: when the message was sent, and the (tool, query)
    # of each search made for it; None on lines that do not say
    asked: datetime | None = None
    made: tuple[tuple[str, str], ...] | None = None

    @property
    def started(self) -> datetime:
        """When the call began: lines are logged as it ends."""
        return self.at - timedelta(milliseconds=self.ms or 0)


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if 0 <= value <= _MAX_TOKENS else None


def _time(value: object) -> datetime:
    """A logged time in the local zone; raises if it is not one."""
    at = datetime.fromisoformat(value)  # type: ignore[arg-type]
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at.astimezone()


def _asked(entry: dict) -> datetime | None:
    try:
        return _time(entry.get("asked_at"))
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _made(value: object) -> tuple[tuple[str, str], ...] | None:
    if not isinstance(value, list):
        return None
    return tuple((c[0], c[1]) for c in value
                 if isinstance(c, list) and len(c) == 2
                 and all(isinstance(part, str) for part in c))


def parse_line(line: str) -> Call | None:
    """A Call, or None if the line is not a usable log entry."""
    try:
        entry = json.loads(line)
        query = entry["query"]
        at = _time(entry["timestamp"])
    except (ValueError, KeyError, TypeError, OverflowError, OSError,
            RecursionError):
        return None
    if not isinstance(query, str):
        return None
    tokens = _count(entry.get("approx_tokens"))
    # older lines compared every call with one fixed figure: not counted
    saved = (_count(entry.get("saved_tokens_est"))
             if _count(entry.get("browsing_tokens")) else None)
    tool = entry.get("tool")
    asked = entry.get("user_question")
    trace = entry.get("trace")
    took = trace.get("ms") if isinstance(trace, dict) else None
    if report_trace.ms(took) is None:
        took = entry.get("latency_ms")
    return Call(at=at, query=query,
                tool=tool if isinstance(tool, str) else "web_search",
                tokens=tokens, saved=saved,
                cache_hit=entry.get("cache_hit") is True,
                response=entry.get("response"), trace=trace,
                user_question=(asked.strip() or None
                               if isinstance(asked, str) else None),
                ms=report_trace.ms(took),
                asked=_asked(entry), made=_made(entry.get("calls")))


def read_logs(paths: Iterable[Path]) -> tuple[list[Call], int]:
    """All calls in `paths`, newest first, and the number of lines skipped.

    A missing file has no calls. Raises OSError if one cannot be read.
    """
    calls: list[Call] = []
    skipped = 0
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    call = parse_line(line)
                    if call is None:
                        skipped += 1
                    else:
                        calls.append(call)
        except FileNotFoundError:
            continue
    calls.sort(key=lambda c: c.at, reverse=True)
    return calls, skipped


def _number(value: int | None) -> str:
    return "-" if value is None else f"{value:,}"


def _sum_saved(calls: Sequence[Call]) -> int:
    return sum(c.saved or 0 for c in calls)


def _feedback_link(label: str, call: Call | None = None,
                   include_text: bool = False, style: str = "") -> str:
    from . import feedback  # it imports this module

    return (f'<a{style} href="{escape(feedback.page_link(call, include_text))}" '
            'target="_blank" rel="noopener noreferrer" '
            f'referrerpolicy="no-referrer">{label}</a>')


def _wide(block: str) -> str:
    """`block` in a row of its own under the time, as wide as the table."""
    return (f'<tr class="t"><td></td><td colspan="4">{block}</td></tr>'
            if block else "")


def _row(call: Call) -> str:
    """The call's row, and under it, as wide as the table, its answer and
    how the search went."""
    cached = " (cache)" if call.cache_hit else ""
    return (f"<tr><td>{call.at:%H:%M:%S}</td>"
            f'<td class="q">{escape(call.query)}<br>'
            f'<span class="figures">{_feedback_link("Report this search", call)}'
            " &middot; "
            f'{_feedback_link("Report with question and answer", call, True)}'
            " (both public)</span></td>"
            f"<td>{escape(call.tool)}{cached}</td>"
            f'<td class="n">{_number(call.tokens)}</td>'
            f'<td class="n">{_number(call.saved)}</td></tr>'
            + _wide(report_answers.answer_block(
                call.tool, call.response,
                report_trace.steps_block(call.trace))))


@dataclass
class Question:
    """One question: its searches, earliest start first, and the final
    answer when one was logged."""

    calls: list[Call]
    answer: Call | None = None

    @property
    def started(self) -> datetime:
        return self.calls[0].started

    @property
    def ended(self) -> datetime:
        return max(c.at for c in self.calls)


def split_replies(calls: Sequence[Call]) -> tuple[list[Call], list[Call]]:
    """(searches, final answers), each in the order given; an answer logged
    twice is kept once."""
    searches = [c for c in calls if c.tool != replies.TOOL]
    seen, answers = set(), []
    for c in calls:
        if c.tool == replies.TOOL and (c.at, c.query) not in seen:
            seen.add((c.at, c.query))
            answers.append(c)
    return searches, answers


def _claimed(calls: Sequence[Call], answers: Iterable[Call],
             ) -> tuple[list[Question], list[Call]]:
    """A question for each answer that names its searches, and the calls no
    answer names. `calls` must be in the order they started."""
    unclaimed = defaultdict(list)
    for c in calls:
        unclaimed[c.tool, c.query].append(c)
    found, taken = [], set()
    # newest first: a turn logged twice keeps its last, complete answer, and
    # a search repeated for a later question belongs to the later one
    for a in sorted(answers, key=lambda c: c.at, reverse=True):
        since = (a.asked or a.at - timedelta(seconds=QUESTION_GAP_S))
        mine = []
        for key in a.made or ():
            for i in range(len(unclaimed[key]) - 1, -1, -1):
                c = unclaimed[key][i]
                if since - _CLOCK_SLACK <= c.started \
                        and c.at <= a.at + _CLOCK_SLACK:
                    mine.append(unclaimed[key].pop(i))
                    break
        if mine:
            taken.update(map(id, mine))
            found.append(Question(sorted(mine, key=lambda c: c.started), a))
    return found, [c for c in calls if id(c) not in taken]


def _label(call: Call) -> str:
    return " ".join((call.user_question or "").lower().split())


def questions(calls: Sequence[Call],
              answers: Sequence[Call] = ()) -> list[Question]:
    """The calls made for each question, newest question first."""
    ordered = sorted(calls, key=lambda c: c.started)
    found, rest = _claimed(ordered, [a for a in answers
                                     if a.made is not None])
    # lines from before answers named their searches: matched by time alone
    unnamed = sorted((a for a in answers if a.made is None),
                     key=lambda c: c.at)

    def joins(q: Question, call: Call, gap_s: float) -> bool:
        if q.answer and call.started > q.answer.at:
            return False
        return ((call.started - q.ended).total_seconds() <= gap_s
                and not any(q.ended <= a.at <= call.started for a in unnamed))

    labelled: dict[str, list[Question]] = defaultdict(list)
    for q in sorted(found, key=lambda q: q.started):
        for label in {_label(c) for c in q.calls} - {""}:
            labelled[label].append(q)
    plain: Question | None = None  # the last one without a label
    for call in rest:
        if label := _label(call):
            # other questions may have been searched in between
            q = next((q for q in reversed(labelled[label])
                      if q.started <= call.started
                      and joins(q, call, QUESTION_GAP_S)), None)
        else:
            q = plain if (plain and joins(plain, call, GROUP_GAP_S)
                          and (call.started - plain.started).total_seconds()
                          <= GROUP_MAX_S) else None
        if q:
            q.calls.append(call)
            continue
        q = Question([call])
        found.append(q)
        if label:
            labelled[label].append(q)
        else:
            plain = q
    for q in found:
        q.calls.sort(key=lambda c: c.started)
    for a in unnamed:
        waiting = [q for q in found if not q.answer
                   and 0 <= (a.at - q.ended).total_seconds()
                   <= QUESTION_GAP_S]
        if waiting:
            max(waiting, key=lambda q: q.ended).answer = a
    return sorted(found, key=lambda q: q.started, reverse=True)


def group_calls(calls: Sequence[Call],
                answers: Sequence[Call] = ()) -> list[list[Call]]:
    """Just the calls of each question."""
    return [q.calls for q in questions(calls, answers)]


def _saved_total(calls: Sequence[Call]) -> int | None:
    """Saved over the calls; None when none of them made a claim."""
    claimed = [c.saved for c in calls if c.saved is not None]
    return sum(claimed) if claimed else None


def _timeline(q: Question) -> str:
    """The question's calls on one time axis, each with its steps (query
    rewrites, searches, page reads, filters) under it."""
    spans, untimed = [], False
    for c in q.calls:
        offset = (c.started - q.started).total_seconds() * 1000
        label = f"{c.tool}: {c.query}"
        spans.append(("", label, offset, c.ms, label, 0))
        steps, timed = report_trace.step_spans(c.trace)
        untimed = untimed or (bool(steps) and not timed)
        spans += [(kind, name, offset + (at if timed else 0.0), took,
                   detail, 1)
                  for kind, name, at, took, detail in steps]
    took = (q.ended - q.started).total_seconds() * 1000
    note = ('<p class="figures">Some calls were logged before steps had start '
            "times; their steps are drawn from the start of the call.</p>"
            if untimed else "")
    return ('<details class="a"><summary>Timeline</summary>' + note
            + report_trace.waterfall(spans) + "</details>"
            if took > 0 else "")


def _final_answer(answer: Call | None) -> str:
    response = answer.response if answer else None
    text = response.get("text") if isinstance(response, dict) else None
    if not isinstance(text, str) or not text:
        return ""
    return ('<details class="a" open><summary>Final answer</summary>'
            f'<div class="reply">{escape(text)}</div></details>')


def _group(q: Question, room: int) -> str:
    """One question: a heading row, then a row for each of its newest `room`
    calls. The heading's figures cover them all."""
    group, answer = q.calls, q.answer
    if len(group) == 1 and not group[0].user_question and not answer:
        return _row(group[0])
    title = ((answer.query if answer else "")
             or next((c.user_question for c in group if c.user_question), "")
             or f"{len(group)} searches close together")
    noun = "search" if len(group) == 1 else "searches"
    return (f'<tr class="g"><td>{q.started:%H:%M:%S}</td>'
            f'<td class="q"><strong>{escape(title)}</strong></td>'
            f"<td>{len(group):,} {noun}</td>"
            f'<td class="n">{_number(sum(c.tokens or 0 for c in group))}</td>'
            f'<td class="n">{_number(_saved_total(group))}</td></tr>'
            + _wide(_final_answer(answer) + _timeline(q))
            + "".join(_row(c).replace("<tr>", '<tr class="sub">', 1)
                      for c in group[-room:]))


def _day(day: date, calls: Sequence[Call], most_saved: int,
         asked: Sequence[Question], room: int) -> str:
    """One day; only its newest `room` calls are listed one by one."""
    rows, left = [], room
    for q in asked:
        if left <= 0:
            break
        rows.append(_group(q, left))
        left -= len(q.calls)
    hidden = len(calls) - (room - max(0, left))
    saved = _sum_saved(calls)
    web = sum(c.tool == "web_search" for c in calls)
    product = sum(c.tool == "product_search" for c in calls)
    pages = sum(c.tool == "read_page" for c in calls)
    tokens = sum(c.tokens or 0 for c in calls)
    width = 100 * saved / most_saved if most_saved else 0
    return (
        f"<details><summary><strong>{day:%a %d %b %Y}</strong>"
        f'<span class="figures">Questions: '
        f"{len(asked):,} "
        f"&middot; searches: {len(calls):,} "
        f"(web {web:,}, product {product:,}, pages {pages:,}) &middot; "
        f"tokens returned: {tokens:,} &middot; "
        f"estimated tokens saved: {saved:,}</span>"
        f'<span class="track"><span class="bar" style="width:{width:.1f}%">'
        "</span></span></summary>"
        + (f'<p class="note">{hidden:,} older searches not '
           "listed.</p>" if hidden else "")
        + '<div class="scroll"><table><thead><tr><th>Time</th>'
        '<th>Question / search</th><th>Tool</th>'
        '<th class="n">Tokens returned</th>'
        '<th class="n">Est. saved</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table></div></details>"
    )


def count_questions(calls: Sequence[Call], answers: Sequence[Call]) -> int:
    """Questions over days; `calls` newest first."""
    return sum(len(questions(list(day), answers))
               for _, day in groupby(calls, key=lambda c: c.at.date()))


def render_html(calls: Sequence[Call], skipped: int = 0) -> str:
    """The whole page. `calls` must be newest first."""
    calls, answers = split_replies(calls)
    days = [(day, group, questions(group, answers)) for day, group in
            ((day, list(group))
             for day, group in groupby(calls, key=lambda c: c.at.date()))]
    most_saved = max((_sum_saved(group) for _, group, _ in days), default=0)
    totals = (
        ("Questions", sum(len(asked) for _, _, asked in days)),
        ("Searches", len(calls)),
        ("Estimated tokens saved", _sum_saved(calls)),
        ("Tokens returned", sum(c.tokens or 0 for c in calls)),
        ("Cache hits", sum(c.cache_hit for c in calls)),
    )
    sections = []
    room = MAX_ROWS
    for day, group, asked in days:
        sections.append(_day(day, group, most_saved, asked, room))
        room = max(0, room - len(group))
    body = "".join(sections) or (
        "<p>No searches logged yet. Use web_search or product_search, then "
        "run this report again. Nothing is logged while THRIFTY_SEARCH_LOG "
        "is /dev/null.</p>")
    corrupt = (f'<p class="note">Skipped {skipped:,} unreadable log '
               "line(s).</p>" if skipped else "")
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        f"{localdata.REPORT_MARK}<style>{_STYLE}{report_trace.STYLE}</style>"
        "</head>"
        "<body><h1>thrifty-search: tokens saved by day</h1><dl>"
        + "".join(f"<div><dt>{label}</dt><dd>{value:,}</dd></div>"
                  for label, value in totals)
        + "</dl><p>"
        + _feedback_link("Send feedback", style=' class="send"')
        + '</p><p class="note">Feedback links open a GitHub issue for you to '
        "edit and submit. Issues are public. Opening a link already passes its "
        "text to github.com: your version, system and, next to a search, how "
        "it went. Only the link that says so adds your question and the "
        "answer. Keys and file paths are removed where they are recognised, "
        "so check the text. For a security problem use "
        f'<a href="{_SECURITY_URL}" target="_blank" rel="noopener noreferrer" '
        'referrerpolicy="no-referrer">a private report</a> instead.</p>'
        '<p class="note">"Saved" is an estimate, not a measurement of '
        "what your assistant would have read. Each call counts the text of "
        "the first three pages it opened, minus the tokens "
        "returned (never below zero). A dash means no claim: no page was "
        "opened, the search failed or refused, or the line was logged by an "
        "older version that used a fixed figure. Cache hits count again. "
        "Days use this computer's local time. This file contains your "
        "queries and their answers. Answers are untrusted third-party "
        "text; opening a link visits that site.</p>"
        f'<p class="note">The log keeps at most {log_retention.max_days()} '
        f"days and {log_retention.max_bytes() / 1e6:g} MB; older entries are "
        "deleted and leave these totals. The newest "
        f"{MAX_ROWS} searches are listed.</p>"
        f"{report_trace.failures([c.trace for c in calls])}"
        f"{corrupt}{body}</body></html>\n"
    )


def in_git_work_tree(path: Path) -> bool:
    return any((parent / ".git").exists() for parent in path.resolve().parents)


def write_private(path: Path, text: str) -> None:
    """Atomically replace `path` with an owner-only file.

    Raises OSError if `path` is not a regular file or cannot be written.
    """
    if path.exists() and not path.is_file():
        raise OSError(f"not a regular file: {path}")
    private_files.ensure_dir(path.parent)
    # mkstemp creates the file as 0600
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".",
                                suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as fh:
            fh.write(text)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="thrifty-search report",
        description="Open a local HTML page of searches and estimated "
                    "tokens saved, by day.")
    # for scripts and debugging, so kept out of --help
    parser.add_argument("--log", action="append", type=Path,
                        help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--no-open", action="store_true",
                        help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    default_log = request_log.log_path()
    logs = list({p.resolve(): p for p in args.log or [default_log]}.values())
    out = args.out or private_files.config.state_dir() / "report.html"

    if out.resolve() in {p.resolve() for p in logs}:
        parser.error("--out is one of the logs")
    if in_git_work_tree(out):
        if args.out:
            parser.error("--out is inside a git work tree; the report "
                         "contains your queries, so choose another place")
        print("warning: the state directory is inside a git work tree; do "
              "not commit the report", file=sys.stderr)
    for path in args.log or []:
        if not path.exists():
            parser.error(f"no such log: {path}")
    if not args.log:
        private_files.tighten_file(default_log)
        log_retention.trim(default_log)

    try:
        calls, skipped = read_logs(logs)
        write_private(out, render_html(calls, skipped))
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    calls, answers = split_replies(calls)
    questions = count_questions(calls, answers)
    print(f"{questions} question{'' if questions == 1 else 's'}, "
          f"{len(calls)} search{'' if len(calls) == 1 else 'es'}, "
          f"{skipped} lines skipped: {out.resolve()}")
    if not args.no_open:
        webbrowser.open(out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
