"""Daily view of the request log as one self-contained, offline HTML file.

Run `python -m thrifty_search.report --open`. The page holds your queries, so
it is written owner-only and never inside a git work tree on request. It has
no scripts or external assets, and its Content-Security-Policy blocks both.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import webbrowser
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from html import escape
from itertools import groupby
from pathlib import Path

from . import (log_retention, private_files, report_answers, request_log,
               reset)

CSP = ("default-src 'none'; style-src 'unsafe-inline'; "
       "base-uri 'none'; form-action 'none'")
# larger values are not token counts, and would distort the totals
_MAX_TOKENS = 10**12
# the newest queries listed one by one; day and total figures cover all
MAX_ROWS = 200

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


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if 0 <= value <= _MAX_TOKENS else None


def parse_line(line: str) -> Call | None:
    """A Call, or None if the line is not a usable log entry."""
    try:
        entry = json.loads(line)
        query = entry["query"]
        at = datetime.fromisoformat(entry["timestamp"])
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        at = at.astimezone()
    except (ValueError, KeyError, TypeError, OverflowError, OSError,
            RecursionError):
        return None
    if not isinstance(query, str):
        return None
    tokens = _count(entry.get("approx_tokens"))
    saved = _count(entry.get("saved_tokens_est"))
    if saved is None and tokens is not None:
        saved = request_log.saved_tokens_est(tokens)
    tool = entry.get("tool")
    return Call(at=at, query=query,
                tool=tool if isinstance(tool, str) else "web_search",
                tokens=tokens, saved=saved,
                cache_hit=entry.get("cache_hit") is True,
                response=entry.get("response"))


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


def _row(call: Call) -> str:
    cached = " (cache)" if call.cache_hit else ""
    return (f"<tr><td>{call.at:%H:%M:%S}</td>"
            f'<td class="q">{escape(call.query)}'
            f"{report_answers.answer_block(call.tool, call.response)}</td>"
            f"<td>{escape(call.tool)}{cached}</td>"
            f'<td class="n">{_number(call.tokens)}</td>'
            f'<td class="n">{_number(call.saved)}</td></tr>')


def _day(day: date, calls: Sequence[Call], most_saved: int,
         shown: Sequence[Call]) -> str:
    saved = _sum_saved(calls)
    web = sum(c.tool == "web_search" for c in calls)
    product = sum(c.tool == "product_search" for c in calls)
    tokens = sum(c.tokens or 0 for c in calls)
    width = 100 * saved / most_saved if most_saved else 0
    return (
        f"<details><summary><strong>{day:%a %d %b %Y}</strong>"
        f'<span class="figures">Queries: {len(calls):,} '
        f"(web {web:,}, product {product:,}) &middot; "
        f"tokens returned: {tokens:,} &middot; "
        f"estimated tokens saved: {saved:,}</span>"
        f'<span class="track"><span class="bar" style="width:{width:.1f}%">'
        "</span></span></summary>"
        + (f'<p class="note">{len(calls) - len(shown):,} older queries not '
           "listed.</p>" if len(shown) < len(calls) else "")
        + '<div class="scroll"><table><thead><tr><th>Time</th><th>Query</th>'
        '<th>Tool</th><th class="n">Tokens returned</th>'
        '<th class="n">Est. saved</th></tr></thead><tbody>'
        + "".join(map(_row, shown))
        + "</tbody></table></div></details>"
    )


def render_html(calls: Sequence[Call], skipped: int = 0) -> str:
    """The whole page. `calls` must be newest first."""
    days = [(day, list(group))
            for day, group in groupby(calls, key=lambda c: c.at.date())]
    most_saved = max((_sum_saved(group) for _, group in days), default=0)
    totals = (
        ("Queries", len(calls)),
        ("Estimated tokens saved", _sum_saved(calls)),
        ("Tokens returned", sum(c.tokens or 0 for c in calls)),
        ("Cache hits", sum(c.cache_hit for c in calls)),
    )
    sections = []
    room = MAX_ROWS
    for day, group in days:
        sections.append(_day(day, group, most_saved, group[:room]))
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
        f"{reset.REPORT_MARK}<style>{_STYLE}</style></head>"
        "<body><h1>thrifty-search: tokens saved by day</h1><dl>"
        + "".join(f"<div><dt>{label}</dt><dd>{value:,}</dd></div>"
                  for label, value in totals)
        + '</dl><p class="note">"Saved" is an estimate, not a measurement of '
        "your queries. Each call counts as a fixed assumed baseline of "
        f"{request_log.BASELINE_TOKENS:,} tokens, taken from one early "
        "measurement of sequential browsing, minus the tokens returned (never "
        "below zero). Cache hits, refusals and failed searches count too. "
        "Days use this computer's local time. This file contains your "
        "queries and their answers. Answers are untrusted third-party "
        "text; opening a link visits that site.</p>"
        f'<p class="note">The log keeps at most {log_retention.max_days()} '
        f"days and {log_retention.max_bytes() / 1e6:g} MB; older entries are "
        "deleted and leave these totals. The newest "
        f"{MAX_ROWS} queries are listed.</p>"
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
        prog="thrifty-search-report",
        description="Write a local HTML page of searches and estimated "
                    "tokens saved, by day.")
    parser.add_argument("--log", action="append", type=Path, metavar="PATH",
                        help="request log to read; repeat for several")
    parser.add_argument("--out", type=Path, metavar="PATH",
                        help="HTML file to write (default: report.html in "
                             "the state directory)")
    parser.add_argument("--open", action="store_true",
                        help="open the report in your browser")
    parser.add_argument("--reset", action="store_true",
                        help="delete the request log and the report")
    parser.add_argument("--cache", action="store_true",
                        help="with --reset, delete cached responses too")
    parser.add_argument("--yes", action="store_true",
                        help="with --reset, do not ask")
    args = parser.parse_args(argv)
    if args.reset:
        if args.log or args.out or args.open:
            parser.error("--reset takes only --cache and --yes")
        return reset.run(args.cache, args.yes)
    if args.cache or args.yes:
        parser.error("--cache and --yes need --reset")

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
    print(f"{len(calls)} queries, {skipped} lines skipped: {out.resolve()}")
    if args.open:
        webbrowser.open(out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
