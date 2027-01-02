"""Exa source adapter. Used only when EXA_API_KEY is set.

API shape (the response is parsed defensively):
  POST https://api.exa.ai/search   header: x-api-key: <key>
  body {"query": ..., "numResults": ..., "contents": {"highlights": true}}
  -> {"results": [{"title", "url", "highlights": [str, ...], ...}]}
"""
from __future__ import annotations

import httpx

from . import trace

EXA_URL = "https://api.exa.ai/search"
TIMEOUT = 5.0
SNIPPET_CHARS = 600


def parse_exa_response(data: object, n: int = 6) -> list[dict[str, str]]:
    """Exa JSON payload -> engine result records."""
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return []
    out: list[dict[str, str]] = []
    for item in results:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str) \
                or not item["url"]:
            continue
        highlights = item.get("highlights")
        if not isinstance(highlights, list):
            highlights = []
        snippet = " ".join(h for h in highlights if isinstance(h, str))
        out.append({"title": str(item.get("title") or ""),
                    "url": item["url"],
                    "snippet": snippet[:SNIPPET_CHARS]})
        if len(out) >= n:
            break
    return out


@trace.searches("exa")
def search_exa(query: str, api_key: str, n: int = 6) -> list[dict[str, str]]:
    """One Exa search. Raises on HTTP or transport errors."""
    r = httpx.post(EXA_URL,
                   json={"query": query, "numResults": n,
                         "contents": {"highlights": True}},
                   headers={"x-api-key": api_key}, timeout=TIMEOUT)
    r.raise_for_status()
    return parse_exa_response(r.json(), n)
