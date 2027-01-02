"""The assistant's final answer, logged next to the searches made for it.

The server sees only the searches an assistant sends, never the user's
message or the answer written from the results. Claude Code keeps both in
the session's transcript, so a Stop hook runs `thrifty-search log-reply`
after every reply; it reads the transcript named on stdin and, if the turn
used a thrifty-search tool, appends one line to the request log:

    {timestamp, tool: "reply", query: <the user's message>,
     response: {text: <the final answer>}, asked_at: <when it was sent>,
     calls: [[<tool>, <query as the server logged it>], ...]}

`calls` names the searches the answer was written from, so the report can
put it over those and no others, even when several sessions search at once.

The final answer is the text written after the turn's last tool call. A
message the user sent while the assistant was working starts a new turn.
Turns that used no thrifty-search tool are not logged.
THRIFTY_SEARCH_REPLIES=0 turns it off, and so does
THRIFTY_SEARCH_TRACE=counts. The hook never fails a reply: every error is
swallowed and the exit status is always 0.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from . import log_retention, request_log
from .cleantext import clean

REPLIES_ENV = "THRIFTY_SEARCH_REPLIES"
TOOL_PREFIX = "mcp__thrifty-search__"
TOOL = "reply"
# the tools that are logged, and so can be found again in the log
_LOGGED = ("web_search", "product_search", "read_page")
MAX_CALLS = 200
# Claude Code writes the transcript in the background: how long to wait for
# the message it has just told the hook about
_WAIT_S = 1.0
_POLL_S = 0.1
# text Claude Code wraps in a tag of its own (command output, open files):
# those names have a hyphen or underscore, which HTML's do not
_INTERNAL = re.compile(r"\s*<[a-z]+(?:[-_][a-z]+)+[\s>]")
_COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.S)
_ARGUMENTS = re.compile(r"<command-args>(.*?)</command-args>", re.S)


@dataclass
class Turn:
    """One user message and what the assistant did with it."""

    question: str
    asked_at: str = ""
    searched: bool = False
    calls: list[tuple[str, dict]] = field(default_factory=list)
    answer: list[str] | None = None
    timestamp: str = ""


def _typed(text: str) -> str:
    """`text` if the user typed it, else "". A slash command counts when
    it was given something to work on."""
    if not _INTERNAL.match(text):
        return text.strip()
    name, given = _COMMAND.search(text), _ARGUMENTS.search(text)
    if name and given and given[1].strip():
        return f"{name[1].strip()} {given[1].strip()}"
    return ""


def _prompt(entry: dict) -> str | None:
    """The text the user typed, if `entry` starts a turn."""
    if entry.get("type") == "attachment":
        attached = entry.get("attachment") or {}
        if attached.get("type") == "queued_command":
            prompt = attached.get("prompt")
            return (_typed(prompt) or None) if isinstance(prompt, str) else None
        return None
    # a compacted session goes on with a summary in the user's place
    if entry.get("type") != "user" or entry.get("isMeta") \
            or entry.get("isSidechain") or entry.get("isCompactSummary"):
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return _typed(content) or None
    if not isinstance(content, list):
        return None
    blocks = [b for b in content if isinstance(b, dict)]
    if any(b.get("type") == "tool_result" for b in blocks):
        return None
    texts = [_typed(b["text"]) for b in blocks
             if b.get("type") == "text" and isinstance(b.get("text"), str)]
    return "\n".join(filter(None, texts)) or None


def turns(entries: Iterable[dict]) -> Iterator[Turn]:
    """Each turn of a transcript, oldest first."""
    turn: Turn | None = None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        prompt = _prompt(entry)
        if prompt is not None:
            if turn:
                yield turn
            turn = Turn(prompt, asked_at=entry.get("timestamp") or "")
            continue
        if turn is None or entry.get("type") != "assistant" \
                or entry.get("isSidechain"):
            continue
        content = (entry.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name = block.get("name")
                if isinstance(name, str) and name.startswith(TOOL_PREFIX):
                    turn.searched = True
                    given = block.get("input")
                    turn.calls.append((name.removeprefix(TOOL_PREFIX),
                                       given if isinstance(given, dict)
                                       else {}))
                turn.answer = []  # only what comes after the last call counts
            elif block.get("type") == "text" and block.get("text", "").strip():
                turn.answer = (turn.answer or []) + [block["text"].strip()]
                turn.timestamp = entry.get("timestamp") or turn.timestamp
    if turn:
        yield turn


def read_transcript(path: Path) -> list[dict]:
    entries = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
    return entries


def _logged_query(tool: str, given: dict) -> str | None:
    """The query the server logged for a call with this input."""
    if tool == "read_page":
        from . import safefetch  # only when needed: it loads the HTTP client
        url, question = given.get("url"), given.get("question") or ""
        if not isinstance(url, str) or not isinstance(question, str):
            return None
        query = request_log.page_query(safefetch.redact(url), question)
    else:
        query = given.get("query")
    return (clean(query)[:log_retention.MAX_QUERY_CHARS]
            if isinstance(query, str) else None)


def _fitted(text: str) -> dict:
    """The answer as a response the log keeps whole, shortened if need be."""
    response, limit = {"text": text}, len(text)
    while len(json.dumps(response)) > log_retention.MAX_RESPONSE_CHARS:
        limit = limit * 3 // 4
        response = {"text": text[:limit].rstrip() + " [shortened]"}
    return response


def entry(turn: Turn) -> dict:
    """The log line for a turn that searched and answered."""
    line = request_log.make_entry(
        turn.question, tool=TOOL,
        response=_fitted(clean("\n\n".join(turn.answer or []))))
    if turn.timestamp:
        line["timestamp"] = turn.timestamp
    line["asked_at"] = turn.asked_at or None
    line["calls"] = [
        [tool, query] for tool, given in turn.calls[-MAX_CALLS:]
        if tool in _LOGGED
        and (query := _logged_query(tool, given)) is not None]
    return line


def _last_turn(transcript: Path, message: str) -> Turn | None:
    """The transcript's last turn, ending with `message` when it is given.
    The file may lag behind, so it is read again for a moment; after that
    the message itself is the answer."""
    deadline = time.monotonic() + _WAIT_S
    while True:
        last = None
        for last in turns(read_transcript(transcript)):
            pass
        if not message or last and message in "\n\n".join(last.answer or []):
            return last
        if time.monotonic() >= deadline:
            break
        time.sleep(_POLL_S)
    if last:
        last.answer, last.timestamp = [message], ""
    return last


def log_last(transcript: Path, message: str = "") -> bool:
    """Log the transcript's last turn if it searched; `message` is the
    assistant's last one, when the hook was told it. Never raises."""
    try:
        last = _last_turn(transcript, message.strip())
        if not last or not last.searched or not last.answer:
            return False
        return request_log.append_entry(entry(last))
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    """The Stop hook: the hook's JSON input on stdin names the transcript."""
    try:
        if os.environ.get(REPLIES_ENV, "").strip().lower() in ("0", "off") \
                or log_retention.counts_only():
            return 0
        given = json.load(sys.stdin)
        given = given if isinstance(given, dict) else {}
        path = given.get("transcript_path")
        message = given.get("last_assistant_message")
        if isinstance(path, str) and path:
            log_last(Path(path).expanduser(),
                     message if isinstance(message, str) else "")
    except Exception:
        pass
    return 0
