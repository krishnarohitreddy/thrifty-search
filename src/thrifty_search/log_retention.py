"""Keep the request log small: a day limit, a size limit and a cap per entry.

Writers in several processes (one server per MCP client) share the log, so
appending and trimming happen under one lock file. A writer that cannot get
the lock appends anyway and leaves trimming to a later call, because a log
must never hold up a search.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import private_files

try:
    import fcntl
except ImportError:  # not on Windows
    fcntl = None

TRACE_ENV = "THRIFTY_SEARCH_TRACE"
DEFAULT_MAX_DAYS = 30
DEFAULT_MAX_MB = 5
MAX_RESPONSE_CHARS = 16_000
MAX_QUERY_CHARS = 2_000
_LOCK_WAIT_S = 1.0
# trimming below the limit avoids rewriting the file on every later call
_TRIM_TO = 0.8

logger = logging.getLogger(__name__)


def counts_only() -> bool:
    """Whether the user asked for a log without the text of what was asked
    beyond each search itself (THRIFTY_SEARCH_TRACE=counts)."""
    return os.environ.get(TRACE_ENV, "").strip().lower() in ("counts", "0")


def setting(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


def max_days() -> int:
    return min(setting("THRIFTY_SEARCH_LOG_MAX_DAYS", DEFAULT_MAX_DAYS),
               36_500)


def max_bytes() -> int:
    return setting("THRIFTY_SEARCH_LOG_MAX_MB", DEFAULT_MAX_MB) * 1_000_000


def _clip(value: object, key: str = "") -> object:
    if isinstance(value, str):
        limit = 2_000 if key == "url" else 500
        return value if len(value) <= limit else value[:limit] + "..."
    if isinstance(value, list):
        return [_clip(item) for item in value[:10]]
    if isinstance(value, dict):
        return {k: _clip(v, k) for k, v in value.items()}
    return value


def cap_response(response: object) -> object:
    """`response`, shortened if storing it whole would bloat the log."""
    try:
        if len(json.dumps(response)) <= MAX_RESPONSE_CHARS:
            return response
        clipped = _clip(response)
        if len(json.dumps(clipped)) <= MAX_RESPONSE_CHARS:
            return clipped
    except (TypeError, ValueError, RecursionError):
        return response  # unserialisable: left for the writer to reject
    message = "The answer was too large to store."
    return {"notice": message, "note": message}


@contextmanager
def _locked(path: Path) -> Iterator[bool]:
    """Yields whether the lock for the log at `path` is held."""
    if fcntl is None:
        yield False
        return
    lock = path.with_name(path.name + ".lock")
    with open(lock, "a", opener=private_files.opener) as fh:
        deadline = time.monotonic() + _LOCK_WAIT_S
        held = False
        while not held:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
            except BlockingIOError:
                if time.monotonic() > deadline:
                    break
                time.sleep(0.01)
        yield held  # closing the file releases the lock


def _day(line: bytes) -> date | None:
    """The local date of a log line, or None if it has none."""
    try:
        at = datetime.fromisoformat(json.loads(line)["timestamp"])
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return at.astimezone().date()
    except (ValueError, KeyError, TypeError, OverflowError, OSError,
            RecursionError):
        return None


def _oldest_kept() -> date:
    return date.today() - timedelta(days=max_days() - 1)


def _needs_trim(path: Path) -> bool:
    if path.stat().st_size > max_bytes():
        return True
    with open(path, "rb") as fh:
        first = fh.readline()
    day = _day(first)
    return bool(first) and (day is None or day < _oldest_kept())


def _trim(path: Path) -> None:
    """Atomically drop expired, unreadable and then the oldest lines."""
    oldest = _oldest_kept()
    limit = int(max_bytes() * _TRIM_TO)
    kept: deque[bytes] = deque()
    size = 0
    with open(path, "rb") as fh:
        for line in fh:
            day = _day(line)
            if day is None or day < oldest or not line.endswith(b"\n"):
                continue
            kept.append(line)
            size += len(line)
            while size > limit and len(kept) > 1:
                size -= len(kept.popleft())
    # mkstemp creates the file as 0600
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".",
                                suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.writelines(kept)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _trim_if_needed(path: Path) -> None:
    try:
        if _needs_trim(path):
            _trim(path)
    except OSError as exc:
        logger.warning("could not trim the request log: %s", exc)


def trim(path: Path) -> None:
    """Apply the limits now. Never raises."""
    try:
        target = path.resolve()  # replacing a symlink would orphan its target
        if target.is_file():
            with _locked(target) as held:
                if held:
                    _trim_if_needed(target)
    except (OSError, RuntimeError) as exc:
        logger.warning("could not trim the request log: %s", exc)


def append(path: Path, line: str) -> None:
    """Append one line, then apply the limits.

    Raises OSError if the line cannot be written.
    """
    target = path.resolve()
    private_files.ensure_dir(target.parent)
    if target.exists() and not target.is_file():  # /dev/null
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line)
        return
    with _locked(target) as held:
        with open(target, "a", encoding="utf-8",
                  opener=private_files.opener) as fh:
            fh.write(line)
        if held:
            _trim_if_needed(target)
