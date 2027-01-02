"""Reports to the maintainer that the user reviews and sends themselves.

There are two ways out, both a browser opened on a prefilled GitHub issue:
`thrifty-search feedback`, after the user has seen the text and typed "send" at
a terminal, and a link the user clicks on the usage report page. It is
deliberately not an MCP tool, so a model cannot send anything.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import tempfile
import webbrowser
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from . import __version__, report, request_log, tiers

ISSUE_URL = "https://github.com/krishnarohitreddy/thrifty-search/issues/new"
# GitHub rejects longer addresses; truncating would send unreviewed text
MAX_URL_CHARS = 7500
SUMMARY_DAYS = 7
RECENT_CHOICES = 5
_MAX_QUERY_CHARS = 1000
_MAX_ANSWER_CHARS = 4000
PROMPT = "(Write here what went wrong, or what you wish it did.)"
_TOOLS = ("web_search", "product_search", "read_page")

_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD", re.IGNORECASE)
# control, zero-width and bidi characters would make the preview misleading
_INVISIBLE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")
_NAMED_SECRET = re.compile(
    r"((?:api[_-]?key|token|secret|password|passwd|authorization)\s*[=:]|key=)"
    r"(\s*[\"']?(?:(?:bearer|basic)\s+)?)[^\s&\"',\[]+", re.IGNORECASE)
_KEY_SHAPES = re.compile(
    r"(?i:bearer)\s+[A-Za-z0-9._~+/=-]{16,}"
    r"|\b(?:sk|tvly|ghp|gho|ghs|ghu|github_pat|xox[abp])[-_][A-Za-z0-9_-]{8,}"
    r"|\b(?:AIza|AKIA|BSA)[A-Za-z0-9_-]{12,}"
    r"|\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b"
    # any other long run mixing letters and digits
    r"|\b(?=[A-Za-z_-]*\d)(?=[\d_-]*[A-Za-z])[A-Za-z0-9_-]{32,}")
_USERINFO = re.compile(r"(://)[^/\s@]+@")
# a folder name may hold spaces only when another "/" follows it
_SEGMENT = r"(?:[^/\\\n\"'<>|]{1,60}[/\\])*[^\s/\\\"'<>|]*"
_PATHS = re.compile(
    r"file://[^\s\"'<>]+"
    r"|(?<![\w.~/\\-])(?:~|\$HOME)[/\\]" + _SEGMENT
    + r"|(?<![\w.~/\\-])/(?=[^/\s]+/|(?:Users|home|tmp|var|etc|opt|private)\b)"
    + _SEGMENT
    + r"|\b[A-Za-z]:\\" + _SEGMENT
    + r"|\\\\[\w.-]+\\" + _SEGMENT)


@dataclass(frozen=True)
class Draft:
    """Exactly what would be put in the issue."""

    title: str
    body: str

    def url(self) -> str:
        fields = {"title": self.title, "body": self.body}
        return f"{ISSUE_URL}?{urlencode(fields, errors='replace')}"


def redact(text: str) -> str:
    """`text` without things that look like keys or file paths (best effort)."""
    text = _INVISIBLE.sub("", text)
    for name, value in os.environ.items():
        if _SECRET_NAME.search(name) and len(value.strip()) >= 8:
            text = text.replace(value.strip(), "[key removed]")
    text = _USERINFO.sub(r"\1[removed]@", text)
    text = _NAMED_SECRET.sub(r"\1\2[key removed]", text)
    # paths before key shapes, so a long file name cannot split a path
    text = _PATHS.sub("[path removed]", text)
    return _KEY_SHAPES.sub("[key removed]", text)


def _recent_calls() -> list[report.Call] | None:
    """Logged searches, newest first; None if the log cannot be read."""
    try:
        calls = report.read_logs([request_log.log_path()])[0]
    except OSError:
        return None
    # final answers hold the user's own message: never offered for an issue
    return report.split_replies(calls)[0]


def usage_summary(calls: Sequence[report.Call] | None,
                  now: datetime | None = None) -> str:
    """Counts only: no query, address or answer."""
    if calls is None:
        return "not available (the log could not be read)"
    since = (now or datetime.now(timezone.utc)) - timedelta(days=SUMMARY_DAYS)
    recent = [c for c in calls if c.at >= since]
    tools = Counter(c.tool for c in recent)
    return "\n".join([
        *(f"- {tool} calls: {tools[tool]}" for tool in _TOOLS),
        f"- cache hits: {sum(c.cache_hit for c in recent)}",
        f"- tokens returned: {sum(c.tokens or 0 for c in recent)}",
    ])


def _code(value: object) -> str | None:
    """`value` if it is a short identifier such as "timeout", never free text."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value):
        return value
    return None


def call_metadata(call: report.Call) -> str:
    """How one call went: fixed fields, without its query or answer."""
    response = call.response if isinstance(call.response, dict) else {}
    meta = response.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    fallback = meta.get("fallback")
    fallback = fallback if isinstance(fallback, dict) else {}
    fields: dict[str, object] = {
        "tool": _code(call.tool),
        "time (UTC)": f"{call.at.astimezone(timezone.utc):%Y-%m-%d %H:%M}",
        "tokens returned": call.tokens,
        "cache hit": call.cache_hit,
        "status": _code(response.get("status")),
        "read via": _code(response.get("via")),
        "fallback type": _code(fallback.get("type")),
        "fallback reason": _code(fallback.get("reason")),
        "fallback source": _code(fallback.get("source")),
    }
    for key in ("records", "picks", "products", "offers_passed_gate"):
        if isinstance(response.get(key), list):
            fields[f"{key} returned"] = len(response[key])
    for key in ("notice", "refusal", "serper_error", "blocked_sites"):
        if response.get(key) or meta.get(key):
            fields[f"had {key}"] = True
    return "\n".join(f"- {name}: {value}" for name, value in fields.items()
                     if value is not None)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + " [shortened]"


def _block(text: str) -> str:
    """`text` as a code block it cannot end: in one, GitHub shows markup and
    @names as plain text."""
    longest = max(map(len, re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _answer(call: report.Call) -> str:
    """The stored reply, without the bookkeeping that call_metadata covers."""
    response = call.response
    if response is None:
        return "(no answer was stored)"
    if isinstance(response, dict):
        response = {k: v for k, v in response.items()
                    if k not in ("meta", "question", "savings_line")}
    return json.dumps(response, ensure_ascii=False, indent=1, default=str)


def _call_sections(call: report.Call, include_text: bool) -> list[str]:
    """With `include_text`, the last section is left for _fit to fill in."""
    sections = [f"## One call\n\n{call_metadata(call)}"]
    if include_text:
        # redacted before it is cut, so that no half of a key is left behind
        query = _cut(redact(" ".join(call.query.split())), _MAX_QUERY_CHARS)
        sections += [f"## Question\n\n{_block(query)}", ""]
    return sections


def _environment() -> str:
    return ("## Environment\n\n"
            f"- thrifty-search: {__version__}\n"
            f"- OS: {platform.system()} {platform.release()} "
            f"({platform.machine()})\n"
            f"- Python: {platform.python_version()}\n"
            f"- tier: {tiers.current_tier()}")


def _fit(title: str, sections: list[str], call: report.Call | None,
         include_text: bool) -> Draft:
    """The draft, its answer shortened until the address is short enough."""
    def draft(last: list[str]) -> Draft:
        return Draft(redact(title), "\n\n".join(sections + last))

    if call is None:
        return draft([])
    extra = _call_sections(call, include_text)
    if not include_text:
        return draft(extra)
    answer = redact(_answer(call))
    limit = _MAX_ANSWER_CHARS
    while limit > 100:
        extra[-1] = f"## Answer\n\n{_block(_cut(answer, limit))}"
        if len(draft(extra).url()) <= MAX_URL_CHARS:
            return draft(extra)
        limit = limit * 3 // 4
    extra[-1] = "## Answer\n\n(too long to include)"
    return draft(extra)


def build_draft(message: str, calls: Sequence[report.Call] | None,
                call: report.Call | None = None,
                include_text: bool = False) -> Draft:
    """The terminal report. `include_text` adds the call's question and answer."""
    message = redact(message).strip()
    first = (message.splitlines() or [""])[0]
    return _fit(f"Feedback: {first[:60]}", [
        f"## Message\n\n{message}", _environment(),
        f"## Usage, last {SUMMARY_DAYS} days\n\n{usage_summary(calls)}",
    ], call, include_text)


def page_link(call: report.Call | None = None,
              include_text: bool = False) -> str:
    """The address behind a link on the usage report page. Nothing is sent
    until the user clicks it, and they write the message on GitHub."""
    tool = _code(call.tool) if call else None
    return _fit(f"Feedback: {tool or 'thrifty-search'}",
                [f"## Message\n\n{PROMPT}", _environment()],
                call, include_text).url()


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask(prompt: str) -> str:
    return input(prompt).strip()


def _yes(prompt: str) -> bool:
    return _ask(f"{prompt} [y/N] ").lower() in ("y", "yes")


def _read_message() -> str:
    print("What happened, or what do you wish it did? "
          "Finish with an empty line.")
    lines: list[str] = []
    while line := input("> ").rstrip():
        lines.append(line)
    return "\n".join(lines)


def _choose_call(calls: Sequence[report.Call]) -> tuple[report.Call | None, bool]:
    """The call to attach, and whether to add its question and answer."""
    if not calls or not _yes("Add details of one recent call?"):
        return None, False
    recent = calls[:RECENT_CHOICES]
    for number, call in enumerate(recent, 1):
        query = _INVISIBLE.sub("", " ".join(call.query.split()))
        print(f"  {number}. {call.tool}: {query[:70]}")
    answer = _ask("Which number? (empty for none) ")
    if answer not in [str(n) for n in range(1, len(recent) + 1)]:
        return None, False
    return (recent[int(answer) - 1],
            _yes("Also include its question and answer? They will be public."))


def edit(draft: Draft) -> Draft:
    """`draft` as changed in the user's editor, redacted again.

    Raises OSError or subprocess.SubprocessError if the editor fails, and
    ValueError if $EDITOR cannot be parsed.
    """
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "feedback.md"
        path.write_text(f"{draft.title}\n\n{draft.body}\n", encoding="utf-8",
                        errors="replace")
        subprocess.run([*shlex.split(editor), str(path)], check=True)
        text = path.read_text(encoding="utf-8", errors="replace")
    title, _, body = text.strip().partition("\n")
    return Draft(redact(title).strip(), redact(body).strip())


def _show(draft: Draft) -> None:
    print("\nThis is everything the issue will contain.\n"
          f"{'-' * 60}\nTitle: {draft.title}\n\n{draft.body}\n{'-' * 60}\n"
          "GitHub issues are PUBLIC: anyone can read this, under your GitHub "
          "name.\nKeys and file paths are removed automatically, but check for "
          "them and\nfor anything else private.\n\"send\" opens your browser "
          "with this text filled in, which already passes\nit to github.com. "
          "The issue is created only when you press Submit there.")


def review(draft: Draft) -> int:
    """Show, edit or cancel until the user decides. Returns the exit code."""
    while True:
        _show(draft)
        choice = _ask("Type send, e to edit, or anything else to cancel: ").lower()
        if choice == "e":
            try:
                draft = edit(draft)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                print(f"error: editor failed, text unchanged: {exc}",
                      file=sys.stderr)
            continue
        if choice != "send" or not draft.title:
            print("Cancelled. Nothing was sent.")
            return 0
        url = draft.url()
        if len(url) > MAX_URL_CHARS:
            print("Too long for a prefilled issue; press e and shorten it.")
            continue
        if not webbrowser.open(url):
            print(f"Could not open a browser. Open this address yourself:\n{url}")
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="thrifty-search feedback",
        description="Review a report, then send it to the maintainer as a "
                    "public GitHub issue. Nothing is sent without your say-so.")
    parser.add_argument("-m", "--message", help="what happened or what you want")
    args = parser.parse_args(argv)
    if not _interactive():
        print("error: feedback must be run by you in a terminal, so that you "
              "can review it. Nothing was sent.", file=sys.stderr)
        return 2
    try:
        message = args.message if args.message is not None else _read_message()
        if not message.strip():
            print("No message. Nothing was sent.")
            return 0
        calls = _recent_calls()
        call, include_text = _choose_call(calls or [])
        return review(build_draft(message, calls, call, include_text))
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled. Nothing was sent.")
        return 0
