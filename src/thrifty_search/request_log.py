"""
request_log — append-only per-call observability log for searches.

Every web_search and product_search call appends one JSON line:

    {timestamp, tool, query, user_question, planner_mode, planner_ms, records_returned,
     approx_tokens, cache_hit, latency_ms, browsing_tokens, saved_tokens_est,
     fallback, response, trace}

`tool` names the MCP tool; lines written before it existed are web_search.

`user_question` is a short label for the user's question that the call
was made to answer, as the caller passed it (at most
MAX_USER_QUESTION_CHARS), so the report can list every search made for
one question under it; null when the caller left it out or
THRIFTY_SEARCH_TRACE=counts is set. The user's exact
words come from the reply line (see replies.py).

`response` is the exact payload the server returned for the call
({question, records, meta}) so the observability board can show, per
call, precisely what the caller got back. Older log lines written
before this field existed simply have no `response` key.

`trace` is how the search went, step by step (see trace.py); null or
missing when nothing recorded one.

browsing_tokens is the text of the top pages the call itself opened, as
estimated tokens: what reading them in full would have cost. It is null
when no page was opened (a direct answer, a shopping listing) or when the
reply makes no claim (a failure, a refusal, a notice), and then
saved_tokens_est is null too:

    saved_tokens_est = max(0, browsing_tokens - approx_tokens)

Lines written before browsing_tokens existed compared every call with one
fixed figure.

Log path: $THRIFTY_SEARCH_LOG, default
requests.jsonl in the state directory ($THRIFTY_SEARCH_HOME, default
~/.cache/thrifty-search). It records queries and responses in plain
text, in an owner-only file; set THRIFTY_SEARCH_LOG=/dev/null to keep none.

The log is bounded in days and size (see log_retention).

Logging must NEVER break a search: append_entry swallows every
exception and returns False instead.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import config, log_retention
from .cleantext import clean

# a label, not the message: the caller repeats it on every call
MAX_USER_QUESTION_CHARS = 200

ENTRY_KEYS = ("timestamp", "tool", "query", "user_question", "planner_mode",
              "planner_ms", "records_returned", "approx_tokens", "cache_hit",
              "latency_ms", "browsing_tokens", "saved_tokens_est",
              "fallback", "response", "trace")


def log_path() -> Path:
    """Where the JSONL request log lives ($THRIFTY_SEARCH_LOG wins)."""
    env = os.environ.get("THRIFTY_SEARCH_LOG")
    if env:
        return Path(env)
    return config.state_dir() / "requests.jsonl"


def page_query(url: str, question: str) -> str:
    """What read_page logs as its query; `url` must be redacted already."""
    return f"{url} {question}".strip()


def saved_tokens_est(approx_tokens, browsing_tokens) -> int | None:
    """Tokens saved against the pages the call opened; never negative.
    None when nothing was measured to compare with."""
    try:
        browsed, returned = int(browsing_tokens), int(approx_tokens)
    except (TypeError, ValueError):
        return None
    return max(0, browsed - returned) if browsed > 0 else None


def make_entry(query, planner_mode=None, planner_ms=None,
               records_returned=0, approx_tokens=0, cache_hit=False,
               latency_ms=None, timestamp=None, response=None,
               fallback=None, tool="web_search",
               browsing_tokens=None, trace=None,
               user_question=None) -> dict:
    """Build one log line's dict, in ENTRY_KEYS order.

    `response` is the exact payload returned to the caller for this
    call ({question, records, meta}); None when the caller of this
    helper has no payload to store."""
    if timestamp is None:
        timestamp = datetime.now(timezone.utc).isoformat()
    return {
        "timestamp": timestamp,
        "tool": tool,
        "query": (query[:log_retention.MAX_QUERY_CHARS]
                  if isinstance(query, str) else query),
        "user_question": (user_question[:MAX_USER_QUESTION_CHARS]
                          if isinstance(user_question, str)
                          and user_question.strip()
                          and not log_retention.counts_only() else None),
        "planner_mode": planner_mode,
        "planner_ms": planner_ms,
        "records_returned": records_returned,
        "approx_tokens": approx_tokens,
        "cache_hit": bool(cache_hit),
        "latency_ms": latency_ms,
        "browsing_tokens": browsing_tokens or None,
        "saved_tokens_est": saved_tokens_est(approx_tokens,
                                             browsing_tokens),
        "fallback": fallback,
        "response": log_retention.cap_response(response),
        "trace": trace,
    }


def append_entry(entry: dict, path=None) -> bool:
    """Append entry as one JSON line. Returns True on success.

    Never raises: any failure (bad path, unwritable file, unserialisable
    entry) is swallowed and reported as False, so a logging problem can
    never break the search that produced the entry.
    """
    try:
        line = json.dumps(clean(entry)) + "\n"  # serialise before touching
        p = Path(path) if path is not None else log_path()   # the file,
        log_retention.append(p, line)       # so a bad entry can never
        return True                         # leave a partial line behind
    except Exception:
        return False


def log_request(query, planner_mode=None, planner_ms=None,
                records_returned=0, approx_tokens=0, cache_hit=False,
                latency_ms=None, path=None, response=None,
                fallback=None, tool="web_search",
                browsing_tokens=None, trace=None,
                user_question=None) -> bool:
    """Build + append one entry. Never raises."""
    try:
        entry = make_entry(query, planner_mode=planner_mode,
                           planner_ms=planner_ms,
                           records_returned=records_returned,
                           approx_tokens=approx_tokens,
                           cache_hit=cache_hit, latency_ms=latency_ms,
                           response=response, fallback=fallback,
                           tool=tool, browsing_tokens=browsing_tokens,
                           trace=trace, user_question=user_question)
        return append_entry(entry, path=path)
    except Exception:
        return False
