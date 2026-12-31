"""
request_log — append-only per-call observability log for searches.

Every web_search and product_search call appends one JSON line:

    {timestamp, tool, query, planner_mode, planner_ms, records_returned,
     approx_tokens, cache_hit, latency_ms, saved_tokens_est, fallback,
     response}

`tool` names the MCP tool; lines written before it existed are web_search.

`response` is the exact payload the server returned for the call
({question, records, meta}) so the observability board can show, per
call, precisely what the caller got back. Older log lines written
before this field existed simply have no `response` key.

saved_tokens_est compares the call's approx_tokens against the
project's measured sequential-browsing baseline of ~8,591 cumulative
tokens per task (POC round 1: a sequential browse loop averaged 8,591
cumulative tokens/task vs ~413 for this middleware). It is an
estimate against that one measured baseline, not a per-query
measurement of what browsing this exact query would have cost:

    saved_tokens_est = max(0, BASELINE_TOKENS - approx_tokens)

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

BASELINE_TOKENS = 8591
BASELINE_LABEL = ("sequential-browsing baseline (~8,591 cumulative "
                  "tokens/task, POC round-1 measurement)")

ENTRY_KEYS = ("timestamp", "tool", "query", "planner_mode", "planner_ms",
              "records_returned", "approx_tokens", "cache_hit",
              "latency_ms", "saved_tokens_est", "fallback", "response")


def log_path() -> Path:
    """Where the JSONL request log lives ($THRIFTY_SEARCH_LOG wins)."""
    env = os.environ.get("THRIFTY_SEARCH_LOG")
    if env:
        return Path(env)
    return config.state_dir() / "requests.jsonl"


def saved_tokens_est(approx_tokens) -> int:
    """Tokens saved vs the browsing baseline; never negative."""
    try:
        return max(0, BASELINE_TOKENS - int(approx_tokens))
    except (TypeError, ValueError):
        return 0


def make_entry(query, planner_mode=None, planner_ms=None,
               records_returned=0, approx_tokens=0, cache_hit=False,
               latency_ms=None, timestamp=None, response=None,
               fallback=None, tool="web_search") -> dict:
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
        "planner_mode": planner_mode,
        "planner_ms": planner_ms,
        "records_returned": records_returned,
        "approx_tokens": approx_tokens,
        "cache_hit": bool(cache_hit),
        "latency_ms": latency_ms,
        "saved_tokens_est": saved_tokens_est(approx_tokens),
        "fallback": fallback,
        "response": log_retention.cap_response(response),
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
                fallback=None, tool="web_search") -> bool:
    """Build + append one entry. Never raises."""
    try:
        entry = make_entry(query, planner_mode=planner_mode,
                           planner_ms=planner_ms,
                           records_returned=records_returned,
                           approx_tokens=approx_tokens,
                           cache_hit=cache_hit, latency_ms=latency_ms,
                           response=response, fallback=fallback,
                           tool=tool)
        return append_entry(entry, path=path)
    except Exception:
        return False
