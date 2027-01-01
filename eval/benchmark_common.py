"""What the web and product benchmarks share: a clean environment and a
"regular search, then read the pages" baseline that obeys robots.txt."""

from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "eval"))

PAGE_CAP = 20_000
PAGE_TIMEOUT_S = 20.0


def isolate(state_dir: str, keyless: bool = False) -> None:
    """Shipped defaults, a fresh cache, and no traffic besides searching.

    Call before importing thrifty_search: the state directory is read at import.
    Blocklist downloads and Quad9 lookups are off because they are not searches.
    """
    for name in ("THRIFTY_SEARCH_CACHE_DIR", "THRIFTY_SEARCH_LOG",
                 "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "LLM_PLANNER_API_KEY",
                 "LLM_ASSIST", "URLHAUS_AUTH_KEY"):
        os.environ.pop(name, None)
    if keyless:
        for name in ("SERPER_API_KEY", "BRAVE_API_KEY", "TAVILY_API_KEY",
                     "EXA_API_KEY", "THRIFTY_SEARCH_BRAVE_API_KEY"):
            os.environ.pop(name, None)
    os.environ.update(
        THRIFTY_SEARCH_HOME=state_dir,
        THRIFTY_SEARCH_CONFIG=str(ROOT / "config.example.toml"),
        THRIFTY_SEARCH_TIER="core",
        THRIFTY_SEARCH_QUAD9="0",
        THRIFTY_SEARCH_BLOCKLISTS="0",
        LLM_PLANNER_MODE="rules",
    )


def read_allowed_page(url: str) -> str:
    """The page's text, or "" if robots.txt or the site does not allow it."""
    from thrifty_search import live, safefetch, scrape
    from thrifty_search import middleware as mw

    expires = time.monotonic() + PAGE_TIMEOUT_S
    try:
        page = safefetch.fetch(
            url, live.HEADERS, scrape.PAGE_TIMEOUT_S,
            allowed=lambda u: scrape.robots_check(u, expires), expires=expires)
        if page.status != 200 or mw._looks_blocked(page.text[:2000]):
            return ""
        return mw.extract_text(page.text)[:PAGE_CAP]
    except Exception:  # any refusal or failure means the page was not read
        return ""


def regular_search(question: str) -> tuple[str, int]:
    """One search as asked, then the top 3 pages: (all text, pages read).

    With SERPER_API_KEY the search is Google through Serper, else Bing (and
    Wikipedia if Bing gives nothing).
    """
    from thrifty_search import middleware as mw
    from thrifty_search import serper

    key = os.environ.get("SERPER_API_KEY")
    results = (serper.search_serper(question, key, n=10) if key
               else mw.search(question, 10))
    found = "\n".join(f"{r['title']}\n{r['url']}\n{r['snippet']}"
                      for r in results)
    urls = [r["url"] for r in results if not r.get("direct")][:3]
    with ThreadPoolExecutor(max_workers=3) as pool:
        pages = list(pool.map(read_allowed_page, urls))
    return "\n".join([found, *pages]), sum(bool(p) for p in pages)
