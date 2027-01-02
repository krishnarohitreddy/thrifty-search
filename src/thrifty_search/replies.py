"""The assistant's final answer, logged next to the searches made for it.

The server sees only the searches an assistant sends, never the user's
message or the answer written from the results. Claude Code keeps both in
the session's transcript, so a Stop hook runs `thrifty-search log-reply`
after every reply; it reads the transcript named on stdin and, if the turn
used a thrifty-search tool, appends one line to the request log:

    {timestamp, tool: "reply", query: <the user's message>,
     response: {text: <the final answer>}}

The report puts it under the searches that came just before it.

The final answer is the text written after the turn's last tool call. A
message the user sent while the assistant was working starts a new turn.
Turns that used no thrifty-search tool are not logged.
THRIFTY_SEARCH_REPLIES=0 turns it off. The hook never fails a reply: every
error is swallowed and the exit status is always 0.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from . import request_log

REPLIES_ENV = "THRIFTY_SEARCH_REPLIES"
TOOL_PREFIX = "mcp__thrifty-search__"
TOOL = "reply"


@dataclass
class Turn:
    """One user message and what the assistant did with it."""

    question: str
    searched: bool = False
    answer: list[str] | None = None
    timestamp: str = ""


def _prompt(entry: dict) -> str | None:
    """The text the user typed, if `entry` starts a turn."""
    if entry.get("type") == "attachment":
        attached = entry.get("attachment") or {}
        if attached.get("type") == "queued_command":
            prompt = attached.get("prompt")
            return prompt if isinstance(prompt, str) else None
        return None
    if entry.get("type") != "user" or entry.get("isMeta") \
            or entry.get("isSidechain"):
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result"
               for b in content):
            return None
        content = "\n".join(b.get("text", "") for b in content
                            if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(content, str) or not content.strip():
        return None
    # slash commands and their output are Claude Code's, not a question
    return None if content.lstrip().startswith("<") else content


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
            turn = Turn(prompt.strip())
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


def entry(turn: Turn) -> dict:
    """The log line for a turn that searched and answered."""
    line = request_log.make_entry(
        turn.question, tool=TOOL,
        response={"text": "\n\n".join(turn.answer or [])})
    if turn.timestamp:
        line["timestamp"] = turn.timestamp
    return line


def log_last(transcript: Path) -> bool:
    """Log the transcript's last turn if it searched. Never raises."""
    try:
        last = None
        for last in turns(read_transcript(transcript)):
            pass
        if not last or not last.searched or not last.answer:
            return False
        return request_log.append_entry(entry(last))
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    """The Stop hook: the hook's JSON input on stdin names the transcript."""
    try:
        if os.environ.get(REPLIES_ENV, "").strip().lower() in ("0", "off"):
            return 0
        given = json.load(sys.stdin)
        path = given.get("transcript_path") if isinstance(given, dict) else None
        if isinstance(path, str) and path:
            log_last(Path(path).expanduser())
    except Exception:
        pass
    return 0
