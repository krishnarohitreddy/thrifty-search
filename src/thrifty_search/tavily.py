"""Tavily source adapter. Used only when TAVILY_API_KEY is set.

API shape:
  POST https://api.tavily.com/search   header: Authorization: Bearer <key>
  body {"query": ..., "max_results": ...}
  -> {"results": [{"title", "url", "content", ...}]}
"""
from __future__ import annotations

import httpx

from . import trace

TAVILY_URL = "https://api.tavily.com/search"
TIMEOUT = 5.0
SNIPPET_CHARS = 600


def parse_tavily_response(data: object, n: int = 6) -> list[dict[str, str]]:
    """Tavily JSON payload -> engine result records."""
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return []
    out: list[dict[str, str]] = []
    for item in results:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str) \
                or not item["url"]:
            continue
        out.append({"title": str(item.get("title") or ""),
                    "url": item["url"],
                    "snippet": str(item.get("content") or "")[:SNIPPET_CHARS]})
        if len(out) >= n:
            break
    return out


@trace.searches("tavily")
def search_tavily(query: str, api_key: str, n: int = 6) -> list[dict[str, str]]:
    """One Tavily search. Raises on HTTP or transport errors."""
    r = httpx.post(TAVILY_URL, json={"query": query, "max_results": n},
                   headers={"Authorization": f"Bearer {api_key}"},
                   timeout=TIMEOUT)
    r.raise_for_status()
    return parse_tavily_response(r.json(), n)
