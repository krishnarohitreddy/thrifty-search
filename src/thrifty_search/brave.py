"""Brave Search API source adapter. Used only when BRAVE_API_KEY (or
THRIFTY_SEARCH_BRAVE_API_KEY) is set and [sources.brave] is enabled.

Its results are added to the free engines' results. Listing "brave" in
sources.rotation_order makes it a rotation engine when rotation is on.

API shape (Brave Web Search API):
  GET https://api.search.brave.com/res/v1/web/search?q=...&count=N
  header: X-Subscription-Token: <key>, Accept: application/json
  -> {"web": {"results": [{"title", "url", "description", ...}]}}
Result records use the engine's shared shape {title, url, snippet},
same as search_bing / the Wikipedia searches in middleware.py.
"""
import httpx

from . import trace

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
TIMEOUT = 12.0


def parse_brave_response(data: dict, n: int = 6) -> list[dict]:
    """Brave JSON payload -> engine result records. Pure function —
    the unit tests exercise the adapter through this and a faked
    transport, never the live API."""
    if not isinstance(data, dict):
        return []
    web = data.get("web")
    if not isinstance(web, dict):
        return []
    out = []
    for item in web.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or ""
        if not url:
            continue
        out.append({"title": item.get("title") or "",
                    "url": url,
                    "snippet": item.get("description") or ""})
        if len(out) >= n:
            break
    return out


@trace.searches("brave")
def search_brave(query: str, api_key: str, n: int = 6,
                 client=None) -> list[dict]:
    """One Brave web search. Raises on HTTP/transport errors — the
    engine wrapper (middleware._brave_cached) treats a raise as an
    engine 'error' outcome for the circuit breaker, mirroring how a
    Bing exception is handled. `client` is injectable for tests."""
    headers = {"Accept": "application/json",
               "Accept-Encoding": "gzip",
               "X-Subscription-Token": api_key}
    params = {"q": query, "count": n}
    if client is not None:
        r = client.get(BRAVE_URL, params=params, headers=headers,
                       timeout=TIMEOUT)
    else:
        r = httpx.get(BRAVE_URL, params=params, headers=headers,
                      timeout=TIMEOUT)
    r.raise_for_status()
    return parse_brave_response(r.json(), n)
