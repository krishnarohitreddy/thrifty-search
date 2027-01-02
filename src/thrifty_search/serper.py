"""Serper (Google results) source adapter. Used only when SERPER_API_KEY is set.

Each call spends one Serper credit, and web_search makes one call per
sub-query. Its results are added to the free engines' results; on any
failure the free ones serve alone.

API shape:
  POST https://google.serper.dev/search   header: X-API-KEY
  body {"q": ..., "num": ..., "safe": "active"}
  -> {"organic": [{"title", "link", "snippet", ...}]}
"""
import json
from urllib.parse import quote_plus

import httpx

from . import relevance
from . import trace
from .cleantext import clean

SERPER_URL = "https://google.serper.dev/search"
SERPER_BASE = "https://google.serper.dev/"
# short, so a hang still leaves the free sources time to answer
TIMEOUT = 5.0


def parse_serper_response(data: dict, n: int = 6) -> list[dict]:
    """Serper JSON payload -> engine result records."""
    if not isinstance(data, dict):
        return []
    out = []
    for item in data.get("organic") or []:
        if not isinstance(item, dict) or not item.get("link"):
            continue
        out.append({"title": item.get("title") or "",
                    "url": item["link"],
                    "snippet": item.get("snippet") or ""})
        if len(out) >= n:
            break
    return out


def _flat(value) -> str:
    """Compact text of a nested answer object (scores, standings)."""
    if isinstance(value, str):
        return value
    return clean(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def direct_answer(data: dict, query: str) -> dict | None:
    """Google's own answer (answer box, sports block or knowledge panel) as
    a result record, or None."""
    if not isinstance(data, dict):
        return None
    fallback_url = "https://www.google.com/search?q=" + quote_plus(query)
    box = data.get("answerBox") or {}
    if isinstance(box, dict):
        highlighted = box.get("snippetHighlighted")
        parts = [box.get("answer"), box.get("snippet"),
                 "; ".join(highlighted) if isinstance(highlighted, list)
                 else highlighted]
        text = " ".join(dict.fromkeys(str(p) for p in parts if p))
        if text:
            return {"title": box.get("title") or "Answer",
                    "url": box.get("link") or fallback_url,
                    "snippet": text[:500], "direct": True}
    if data.get("sportsResults"):
        return {"title": "Sports results", "url": fallback_url,
                "snippet": _flat(data["sportsResults"])[:600], "direct": True}
    panel = data.get("knowledgeGraph") or {}
    if isinstance(panel, dict):
        title = panel.get("title") or ""
        facts = [f"{k}: {v}" for k, v in
                 (panel.get("attributes") or {}).items()]
        facts.append(panel.get("description") or "")
        text = "; ".join(f for f in facts if f)
        words = relevance.terms(query)
        # panel descriptions are encyclopedia intros: use one only when it
        # is about the thing asked and covers every word of the question
        if (text and relevance.matched(words, title)
                and relevance.matched(words, f"{title} {text}") == len(words)):
            return {"title": title,
                    "url": panel.get("descriptionLink")
                           or panel.get("website") or fallback_url,
                    "snippet": text[:500], "direct": True}
    return None


def post(endpoint: str, body: dict, api_key: str) -> dict:
    """One Serper request. Raises on HTTP or transport errors, which covers
    a rejected key and exhausted credit."""
    url = SERPER_URL if endpoint == "search" else SERPER_BASE + endpoint
    r = httpx.post(url, json=body, headers={"X-API-KEY": api_key},
                   timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, dict) else {}


@trace.searches("serper")
def search_serper(query: str, api_key: str, n: int = 6) -> list[dict]:
    """One Serper search: Google's direct answer first, if it gave one."""
    data = post("search", {"q": query, "num": n, "safe": "active"}, api_key)
    organic = parse_serper_response(data, n)
    answer = direct_answer(data, query)
    if answer is None:
        return organic
    return [answer] + [r for r in organic if r["url"] != answer["url"]]
