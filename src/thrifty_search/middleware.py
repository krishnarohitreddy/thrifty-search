"""
System D POC — fan-out search middleware with a shared cache.

Pipeline: question in
  -> planner (planner.py: improved rules, or an LLM when configured)
     splits it into 2-4 sub-queries
  -> sub-queries run IN PARALLEL (threads) against Bing (Wikipedia fallback)
  -> top pages fetched + extracted IN PARALLEL, shaped into small
     structured records under a hard token budget
  -> one compact payload out; repeat questions served from an on-disk cache.

Tokens are ESTIMATED as chars/4 (no tokenizer dependency) — labelled as such
in every report.
"""

import base64
import hashlib
import html
import json
import logging
import os
import re
import threading
import time

# httpx chokes on bracketed IPv6 entries ([::1]) in a no_proxy env
# var and raises InvalidURL before any request is sent. Strip the brackets.
for _k in ("no_proxy", "NO_PROXY"):
    if _k in os.environ:
        os.environ[_k] = os.environ[_k].replace("[", "").replace("]", "")
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import trafilatura
from bs4 import BeautifulSoup

from . import brave as _brave
from . import coding as _coding
from . import config as _config
from . import exa as _exa
from . import extract as _extract
from . import howto as _howto
from . import live as _live
from . import figures as _figures
from . import intents as _intents
from . import keyless as _keyless
from . import llm_assist as _assist
from . import planner as _planner
from . import private_files as _private_files
from . import relevance as _relevance
from . import safefetch as _safefetch
from . import serper as _serper
from . import tavily as _tavily
from . import tiers as _tiers
from . import trace as _trace
from .cleantext import clean as _clean

logger = logging.getLogger(__name__)

CACHE_DIR = _config.state_dir()
# hard cap on the answer payload, in est. tokens (config [budget],
# default 800 — server.py overrides per call from the tool argument)
TOKEN_BUDGET = _config.token_budget()
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
TIMEOUT = 12.0
EMPTY_RETRY_WAIT_S = 15
# .at = time.monotonic() by which this thread's caller stops waiting
# (set by fallback.py)
DEADLINE = threading.local()
# once a keyed source has answered, how much longer the free engines may take
FREE_GRACE_S = 3.0
# time kept back from page fetching to rank and assemble the reply
FINISH_MARGIN_S = 1.5
_KEYED = frozenset({"serper", "brave", "tavily", "exa"})


def est_tokens(text: str) -> int:
    """Rough token estimate: chars / 4. Good enough for comparisons."""
    return max(1, len(text) // 4)


# What regular browsing would have read, for the savings estimate: the text
# of the top pages this call opened, as eval/run_accuracy_eval.py measures it
BROWSED_PAGES = 3
BROWSED_PAGE_CHARS = 20_000   # the eval's cap per page


def browsing_tokens(page_chars: list[int]) -> int:
    """Estimated tokens in the first pages read; 0 when none was."""
    return sum([n for n in page_chars if n][:BROWSED_PAGES]) // 4


# ---------------------------------------------------------------- planner ---

STOP = set("what is the a an of in on at to for and or who whom whose when "
           "where why how many much did do does was were are".split())


def _keywords(q: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z0-9']+", q) if w.lower() not in STOP]
    return " ".join(words)


def plan(question: str) -> list[str]:
    """Back-compat shim: sub-query planning lives in planner.py now
    (improved rule planner + optional LLM mode, chosen by env). This
    returns the rule planner's sub-queries, as before."""
    return _planner.plan_rules(question)


# ----------------------------------------------------------------- search ---

def _decode_bing_url(href: str) -> str:
    if "bing.com/ck/" in href:
        u = parse_qs(urlparse(href).query).get("u", [""])[0]
        if u.startswith("a1"):
            try:
                return base64.urlsafe_b64decode(u[2:] + "==").decode()
            except Exception:
                pass
    return href


def search_bing(query: str, n: int = 6) -> list[dict]:
    started = time.perf_counter()
    try:
        r = httpx.get("https://www.bing.com/search",
                      # without strict SafeSearch the scraped page returned
                      # porn for "Berkshire Hathaway CEO"
                      params={"q": query, "count": n, "adlt": "strict"},
                      headers=UA, timeout=TIMEOUT)
    except Exception as e:
        _trace.searched("bing", query, started=started,
                        error=_trace.error_name(e))
        raise
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for li in soup.select("li.b_algo")[:n]:
        a = li.select_one("h2 a")
        if not a:
            continue
        snip = li.select_one(".b_caption p")
        out.append({"title": a.get_text(" ", strip=True),
                    "url": _decode_bing_url(a.get("href", "")),
                    "snippet": snip.get_text(" ", strip=True) if snip else ""})
    _trace.searched("bing", query, out, started=started,
                    error="" if r.status_code == 200
                    else f"HTTP {r.status_code}")
    return out


_WIKI_LOCK = threading.Lock()
_WIKI_LAST = [0.0]
_WIKI_MIN_INTERVAL = 0.25   # seconds between Wikimedia API call starts
                            # (round 6: raised 0.12 -> 0.25 — slower
                            # starts are the price of not being blocked)
_WIKI_FAILS = [0]           # consecutive 429s across all wiki calls
_WIKI_DOWN_UNTIL = [0.0]    # circuit-breaker: skip wiki until this time
_WIKI_FAIL_LIMIT = 6        # consecutive 429s that trip the breaker
_WIKI_COOLDOWN = 90.0       # seconds of Bing-only service per trip


class Paused(RuntimeError):
    """The circuit breaker is open: no request was made."""


class _Throttled:
    """Synthetic 429 returned while the circuit breaker is open, so
    callers take their normal failure path without any network call."""
    status_code = 429
    headers: dict = {}

    def raise_for_status(self):
        raise Paused("wikimedia circuit breaker open")

    def json(self):
        return {}


def _wiki_get(params: dict):
    """One Wikimedia API GET: start throttle, ONE gentle retry, and a
    circuit breaker (round 5; the round-4 version retried 3x and made
    things worse).

    Rounds 3–4 evidence: sustained 429s mean the upstream wants LESS
    traffic, not more attempts — round 4's retry storm turned a
    degradation into a 20-question zero-record collapse that aborted
    the run. Now: a 429 gets one retry after 2 s; six consecutive
    429s open the breaker for 90 s, during which wiki calls are
    skipped instantly and questions are served Bing-only (degraded,
    not empty). A success resets the failure count."""
    if time.monotonic() < _WIKI_DOWN_UNTIL[0]:
        return _Throttled()
    r = None
    for attempt in range(2):
        # one request at a time, as Wikimedia asks: overlapping calls
        # drew 429s for about 40% of them, serial ones for none
        with _WIKI_LOCK:
            wait = _WIKI_MIN_INTERVAL - (time.monotonic()
                                         - _WIKI_LAST[0])
            if wait > 0:
                time.sleep(wait)
            _WIKI_LAST[0] = time.monotonic()
            r = httpx.get("https://en.wikipedia.org/w/api.php",
                          params=params, headers=WIKI_UA, timeout=TIMEOUT)
        if r.status_code != 429:
            _WIKI_FAILS[0] = 0
            return r
        _WIKI_FAILS[0] += 1
        if _WIKI_FAILS[0] >= _WIKI_FAIL_LIMIT:
            _WIKI_DOWN_UNTIL[0] = time.monotonic() + _WIKI_COOLDOWN
            _WIKI_FAILS[0] = 0
            return r
        ra = r.headers.get("Retry-After", "")
        if ra.isdigit() and float(ra) > 10.0:
            # a long wait asked for: retrying sooner only costs time
            _WIKI_DOWN_UNTIL[0] = time.monotonic() + float(ra)
            return r
        if attempt == 0:
            time.sleep(min(float(ra), 10.0) if ra.isdigit() else 2.0)
    return r


# Wikimedia's robot policy throttles generic browser UAs from this
# Wikimedia's robot policy throttles generic browser UAs (HTTP 429)
# but serves a descriptive product UA fine. but serves a descriptive product UA fine — verified
# live in round 1. All Wikipedia API calls use it.
WIKI_UA = {"User-Agent": "thrifty-search/0.2 (open-source) python-httpx"}


# ------------------------------------------------------- source rotation ---
# Hammering the same two upstreams from one address gets both blocked, so
# the free indexes (Bing's web results, Wikipedia's own search) can take
# turns as primary. Probed free alternatives were unusable (bot
# challenges, 403/429 or robots.txt disallow).
#
# So rotation alternates the PRIMARY engine per question between the
# two independent indexes (Bing's web index, Wikipedia's own search),
# with the other engine as supplement/fallback:
#   * bing-primary: legacy shape — Bing pool + Wikipedia supplement.
#   * wiki-primary: Wikipedia pool only; Bing joins only if the pool
#     is thin (< 3 results), so a wiki-primary question normally costs
#     Bing ZERO requests.
# Each engine gets start pacing and a circuit breaker (5 consecutive
# empty/error outcomes -> 120 s down, rotation skips it), so a block
# on one source degrades questions to the other source instead of to
# zero records — the fail-soft property rounds 4–5 lacked. Outcomes
# are tallied in SOURCE_STATS and surfaced per question so a run can
# report which source served what share.
# Disable with THRIFTY_SEARCH_ROTATION=0 (legacy Bing-primary behaviour).
#
# The rotation switch, the per-source
# on/off flags and the rotation ORDER now live in the config file
# (config.py — [sources]); the env vars remain as overrides. Brave
# (brave.py) joins the rotation only when it is listed in
# rotation_order and a key is present (config.brave_usable()); the
# default order is ("bing", "wiki"). Engine state/stats entries are created lazily by
# _ensure_engine, so result payloads keep carrying exactly the
# bing/wiki source_stats keys until Brave actually serves.

_ROTATION_ENV = os.environ.get("THRIFTY_SEARCH_ROTATION")
_ROTATION_ON = (_ROTATION_ENV != "0") if _ROTATION_ENV is not None \
    else _config.rotation_enabled()
_ENGINE_MIN_INTERVAL = {
    "bing": float(os.environ.get("THRIFTY_SEARCH_BING_INTERVAL", "0.5")),
    "wiki": 0.0,   # Wikimedia calls are already paced inside _wiki_get
    "brave": float(os.environ.get("THRIFTY_SEARCH_BRAVE_INTERVAL", "0.5")),
}
_ENGINE_FAIL_LIMIT = 5
_ENGINE_COOLDOWN = 120.0
_ENGINE_LOCK = threading.Lock()
_ENGINE_LAST = {"bing": 0.0, "wiki": 0.0}
_ENGINE_STATE = {name: {"fails": 0, "down_until": 0.0}
                 for name in ("bing", "wiki")}
SOURCE_STATS = {name: {"calls": 0, "served": 0, "empty": 0,
                       "errors": 0, "blocks": 0}
                for name in ("bing", "wiki")}
_ROTATE_COUNTER = [0]
_CURRENT_PRIMARY = [None]   # set by run(); read by _run_once


def _ensure_engine(name: str) -> None:
    """Register an engine's breaker/stats entries on first use.
    Bing/Wikipedia are pre-registered above; Brave appears only
    once it actually serves, so default payloads are unchanged."""
    if name not in _ENGINE_STATE:
        _ENGINE_STATE[name] = {"fails": 0, "down_until": 0.0}
        _ENGINE_LAST.setdefault(name, 0.0)
        SOURCE_STATS[name] = {"calls": 0, "served": 0, "empty": 0,
                              "errors": 0, "blocks": 0}


_BRAVE_KEYLESS_WARNED = [False]


def _engine_usable(name: str) -> bool:
    """Config-level availability: the source's on/off flag, plus —
    for Brave — a configured API key. Enabled-but-keyless Brave
    degrades to the other sources with one logged warning."""
    if name == "brave":
        if not _config.source_enabled("brave"):
            return False
        if not _config.brave_api_key():
            if not _BRAVE_KEYLESS_WARNED[0]:
                _BRAVE_KEYLESS_WARNED[0] = True
                logger.warning(
                    "brave source is enabled but no API key is "
                    "configured ($BRAVE_API_KEY); serving without it")
            return False
        return True
    return _config.source_enabled(name)


def _active_engines() -> list[str]:
    """The rotation order after config filtering: disabled (or
    keyless-Brave) engines drop out. Fail-safe: if filtering would
    leave nothing, the default pair serves."""
    order = [e for e in _config.rotation_order() if _engine_usable(e)]
    if not order:
        order = [e for e in ("bing", "wiki")
                 if _config.source_enabled(e)] or ["bing", "wiki"]
    for e in order:
        _ensure_engine(e)
    return order


def _next_engine(name: str) -> str:
    """The engine after `name` in the active rotation order (the
    whole-question retry's primary swap). With the default pair
    this is exactly the old bing<->wiki swap."""
    order = _active_engines()
    if name not in order:
        return order[0]
    return order[(order.index(name) + 1) % len(order)]


def _engine_down(name: str) -> bool:
    _ensure_engine(name)
    return time.monotonic() < _ENGINE_STATE[name]["down_until"]


def _engine_gate(name: str) -> bool:
    """Pacing + availability for one live engine call. Returns False
    when the engine's breaker is open — the caller should fall back
    to another engine rather than retry this one harder."""
    _ensure_engine(name)
    if _engine_down(name):
        return False
    interval = _ENGINE_MIN_INTERVAL.get(name, 0.0)
    if interval > 0:
        with _ENGINE_LOCK:
            wait = interval - (time.monotonic() - _ENGINE_LAST[name])
            if wait > 0:
                time.sleep(wait)
            _ENGINE_LAST[name] = time.monotonic()
    return True


def _engine_note(name: str, outcome: str) -> None:
    """Record one live engine call's outcome ('ok' | 'empty' |
    'error'). Consecutive non-ok outcomes trip the breaker."""
    _ensure_engine(name)
    st = SOURCE_STATS[name]
    st["calls"] += 1
    if outcome == "ok":
        st["served"] += 1
        _ENGINE_STATE[name]["fails"] = 0
        return
    st["empty" if outcome == "empty" else "errors"] += 1
    _ENGINE_STATE[name]["fails"] += 1
    if _ENGINE_STATE[name]["fails"] >= _ENGINE_FAIL_LIMIT:
        _ENGINE_STATE[name]["down_until"] = \
            time.monotonic() + _ENGINE_COOLDOWN
        _ENGINE_STATE[name]["fails"] = 0
        st["blocks"] += 1


def _pick_primary() -> str:
    """Round-robin primary engine for the next question over the
    active rotation order, skipping an engine whose breaker is
    open. With the default order (bing, wiki) the sequence is the
    original alternation: bing, wiki, bing, ..."""
    with _ENGINE_LOCK:
        idx = _ROTATE_COUNTER[0]
        _ROTATE_COUNTER[0] += 1
    order = _active_engines()
    start = idx % len(order)
    for k in range(len(order)):
        name = order[(start + k) % len(order)]
        if not _engine_down(name):
            return name
    return order[start]


def _bing_cached(query: str) -> list[dict]:
    """Bing-only results for a sub-query: cached, paced, and with the
    outcome recorded against the bing engine. Unlike _search_cached
    (via search()) it does NOT silently fall back to Wikipedia — under
    rotation the caller picks the fallback explicitly, so a Bing
    block is attributed to Bing."""
    key = "bing:" + query
    hit = _cache_get("sq", key)
    if hit is not None:
        _trace.searched("bing", query, hit, cached=True)
        return hit
    if not _engine_gate("bing"):
        _trace.searched("bing", query, error="paused")
        return []
    try:
        res = search_bing(query)
    except Exception:
        _engine_note("bing", "error")
        return []
    _engine_note("bing", "ok" if res else "empty")
    _cache_put("sq", key, res)
    return res


def _wiki_primary(query: str) -> list[dict]:
    """Wikipedia full-text + title results (via _wiki_cached) with
    the outcome recorded against the wiki engine. Cache hits are not
    counted as live calls."""
    if _cache_get("sq", "wiki:" + query) is not None:
        return _wiki_cached(query)
    if not _engine_gate("wiki"):
        _trace.searched("wikipedia", query, error="paused")
        return []
    res = _wiki_cached(query)
    _engine_note("wiki", "ok" if res else "empty")
    return res


def _brave_cached(query: str) -> list[dict]:
    """Brave results for a sub-query: cached, paced, and with the
    outcome recorded against the brave engine — _bing_cached's
    shape, for the adapter in brave.py. Only reached when Brave is
    enabled AND a key is configured (config.brave_usable()); the
    key check is repeated here so no code path can ever call Brave
    keyless."""
    key = "brave:" + query
    hit = _cache_get("sq", key)
    if hit is not None:
        _trace.searched("brave", query, hit, cached=True)
        return hit
    api_key = _config.brave_api_key()
    if not _config.source_enabled("brave") or not api_key:
        return []
    _ensure_engine("brave")
    if not _engine_gate("brave"):
        _trace.searched("brave", query, error="paused")
        return []
    try:
        res = _brave.search_brave(query, api_key)
    except Exception:
        _engine_note("brave", "error")
        return []
    _engine_note("brave", "ok" if res else "empty")
    for r in res:
        r["source"] = "brave"
    _cache_put("sq", key, res)
    return res


def _keyed_cached(name: str, query: str) -> list[dict]:
    """Results for a sub-query from one keyed source, or [] when it
    fails. Empty and failed calls are not cached."""
    key = f"{name}:{query}"
    hit = _cache_get("sq", key)
    if hit is not None:
        _trace.searched(name, query, hit, cached=True)
        return hit
    if not _engine_gate(name):
        _trace.searched(name, query, error="paused")
        return []
    search_fn, api_key = {
        "serper": (_serper.search_serper, _config.serper_api_key),
        "tavily": (_tavily.search_tavily, _config.tavily_api_key),
        "exa": (_exa.search_exa, _config.exa_api_key),
    }[name]
    try:
        res = search_fn(query, api_key())
    except Exception as e:
        _engine_note(name, "error")
        # the type only: nothing from the request belongs in a log
        logger.warning("%s search failed: %s", name, type(e).__name__)
        return []
    _engine_note(name, "ok" if res else "empty")
    if res:
        for r in res:
            r["source"] = name
        _cache_put("sq", key, res)
    return res


def _keyed_sources(primary: str | None) -> list[str]:
    """Keyed sources that supplement this sub-query's free pool."""
    names = []
    if _config.serper_usable():
        names.append("serper")
    # a Brave that takes turns as a rotation engine is not also a supplement
    rotating = (primary is not None and _ROTATION_ON
                and "brave" in _active_engines())
    if _config.brave_usable() and not rotating:
        names.append("brave")
    if _config.tavily_usable():
        names.append("tavily")
    if _config.exa_usable():
        names.append("exa")
    return names


@_trace.searches("wikipedia titles")
def search_wikipedia(query: str, n: int = 4) -> list[dict]:
    r = _wiki_get({"action": "opensearch", "search": query,
                   "limit": n, "format": "json"})
    r.raise_for_status()
    _, titles, descs, urls = r.json()
    return [{"title": t, "url": u, "snippet": d}
            for t, d, u in zip(titles, descs, urls)]


def search(query: str, n: int = 6) -> list[dict]:
    """Bing first; Wikipedia OpenSearch if Bing returns nothing.
    Pool depth 6 (round 3 raised it 4 -> 8 for pool coverage; round 5
    trims to 6 as part of the load reduction). Config [sources]
    on/off flags gate each leg and the engine gate paces each live
    call (False while the engine's breaker is open); with both
    sources on (the default) and the gate open this is exactly the
    historical behaviour."""
    if _config.source_enabled("bing"):
        if _engine_gate("bing"):
            try:
                res = search_bing(query, n)
                if res:
                    return res
            except Exception:
                pass
        else:
            _trace.searched("bing", query, error="paused")
    if not _config.source_enabled("wiki"):
        return []
    try:
        return search_wikipedia(query, n)
    except Exception:
        return []


def search_wikipedia_fulltext(query: str, n: int = 3) -> list[dict]:
    """Wikipedia FULL-TEXT search (MediaWiki list=search) — round 1.

    Bing's web ranking keeps serving the generic article for a
    question's first content word ('River', 'Year', 'Country') or
    brand junk for its lead word, and the specific article never
    enters the pool. Wikipedia's own full-text search ranks the
    specific article first for the same phrases ('river flows through
    Egypt' -> Nile; 'current Pope Catholic Church' -> Pope Leo XIV),
    and its snippets often carry the answer sentence itself. Used as a
    parallel supplement for fact questions, never a replacement."""
    import html as _html
    r = _wiki_get({"action": "query", "list": "search",
                   "srsearch": query, "srlimit": n, "format": "json"})
    r.raise_for_status()
    out = []
    for hit in r.json().get("query", {}).get("search", [])[:n]:
        title = hit.get("title", "")
        snip = re.sub(r"<[^>]+>", "", hit.get("snippet", ""))
        out.append({"title": title,
                    "url": "https://en.wikipedia.org/wiki/" +
                           title.replace(" ", "_"),
                    "snippet": _html.unescape(snip)})
    return out


# ------------------------------------------------------- fetch + extraction ---

def fetch_extract(url: str, max_chars: int = 6000) -> str:
    """Fetch a page and return readable main text (trafilatura).

    Round 7: Wikimedia hosts get the descriptive product UA, not the
    browser UA — round 6's log showed Wikipedia PAGE fetches (not
    just API calls) drawing robot-policy 429s under the browser UA,
    so article page text was lost and only the lead extract and
    snippet survived for those records."""
    headers = WIKI_UA if ("wikipedia.org" in url
                          or "wikimedia.org" in url) else UA
    started = time.perf_counter()
    text = error = ""
    try:
        page = _safefetch.fetch(url, headers, TIMEOUT)
        # an error page's text is not the article
        if page.status == 200:
            text = extract_text(page.text)[:max_chars]
            error = ("no_text" if not text else
                     "bot_check" if _looks_blocked(text) else "")
        else:
            error = f"HTTP {page.status}"
    except Exception as e:
        error = _trace.error_name(e)
    _trace.step("fetch", "page", url=url, kept=int(not error),
                tokens=len(text) // 4, started=started, error=error)
    return text


def extract_text(markup: str) -> str:
    """The readable main text of an HTML page."""
    text = trafilatura.extract(markup) or ""
    if not text:  # fallback: crude tag strip
        soup = BeautifulSoup(markup, "html.parser")
        for t in soup(["script", "style", "nav", "footer", "header"]):
            t.decompose()
        text = soup.get_text(" ", strip=True)
    # declared steps go first, ahead of any length cut
    steps = _howto.marked_up_steps(markup)
    return f"{steps}\n{text}" if steps else text


BLOCK_MARKERS = ("suspect this request is automated", "robot policy",
                 "are you a robot", "complete the captcha", "access denied")


def _looks_blocked(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in BLOCK_MARKERS)


def _key_facts(text: str, query: str = "", limit: int = 420) -> str:
    """Back-compat shim: answer-sentence extraction lives in extract.py
    now (value-type-aware scoring over page text and/or snippets). With
    no question given it degrades to the old keyword+digit scoring."""
    return _extract.answer_sentences(text, "", query, limit=limit)


# ------------------------------------------------------------------ cache ---

def _cache_path(kind: str, key: str) -> Path:
    h = hashlib.sha256(key.strip().lower().encode()).hexdigest()[:24]
    return CACHE_DIR / f"{kind}_{h}.json"


def _cache_get(kind: str, key: str):
    p = _cache_path(kind, key)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return None
    return None


def _cache_put(kind: str, key: str, value) -> None:
    text = json.dumps(_clean(value))
    _private_files.ensure_dir(CACHE_DIR)
    with open(_cache_path(kind, key), "w", encoding="utf-8",
              opener=_private_files.opener) as fh:
        fh.write(text)


# ---------------------------------------------------------------- pipeline ---

def _search_cached(query: str) -> list[dict]:
    hit = _cache_get("sq", query)
    if hit is not None:
        # Bing, or the Wikipedia titles search() tried after it
        _trace.searched("web", query, hit, cached=True)
        return hit
    res = search(query)
    _cache_put("sq", query, res)
    return res


def search_wikipedia_titles(query: str, n: int = 3) -> list[dict]:
    """Wikipedia TITLE search (OpenSearch) for a sub-query (round 2).

    Full-text search ranks by body text and can bury the entity's own
    article under its universe ('Mr. Darcy', 'Bridget Jones' above
    'Jane Austen' for a Pride and Prejudice question). Title search
    matches article titles directly, so the entity article itself —
    whose lead usually answers the question — joins the pool."""
    r = _wiki_get({"action": "opensearch", "search": query,
                   "limit": n, "namespace": 0, "format": "json"})
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list) or len(data) < 4:
        return []
    titles, descs, urls = data[1], data[2], data[3]
    return [{"title": t, "url": u, "snippet": d}
            for t, d, u in zip(titles, descs, urls) if u]


@_trace.searches("wikipedia")
def search_wikipedia_intros(query: str, n: int = 4) -> list[dict]:
    """Full-text search that returns each hit's lead section, in ONE request.

    Wikimedia allows an anonymous client only about 15 requests before it
    asks for a minute's pause, so search and lead extracts share a call.
    The extracts are cached under the key the fetch step reads."""
    r = _wiki_get({"action": "query", "generator": "search",
                   "gsrsearch": query, "gsrlimit": n, "prop": "extracts",
                   "exintro": "1", "explaintext": "1", "exlimit": "max",
                   "format": "json"})
    r.raise_for_status()
    pages = r.json().get("query", {}).get("pages", {}).values()
    out = []
    for page in sorted(pages, key=lambda p: p.get("index", 0)):
        title = page.get("title", "")
        intro = html.unescape(page.get("extract", ""))
        if intro:
            _cache_put("sq", "extract:" + title, intro)
        out.append({"title": title,
                    "url": "https://en.wikipedia.org/wiki/" +
                           title.replace(" ", "_"),
                    "snippet": " ".join(intro.split())[:600]})
    return out


def keyless_mode() -> bool:
    """True when no keyed search source is usable."""
    return not _keyed_sources(None)


def _wiki_cached(query: str) -> list[dict]:
    """Wikipedia results for a sub-query, cached under the same 'sq' kind
    (1 h TTL in server.py) with a 'wiki:' key prefix. A failed call is not
    cached: a throttle must not stand as "nothing found" for an hour."""
    key = "wiki:" + query
    hit = _cache_get("sq", key)
    if hit is not None:
        _trace.searched("wikipedia", query, hit, cached=True)
        return hit
    try:
        res = search_wikipedia_intros(
            query, _keyless.WIKI_RESULTS if keyless_mode() else 4)
    except Exception as e:
        logger.warning("Wikipedia search failed: %s: %s", type(e).__name__, e)
        return []
    for i, r in enumerate(res):
        r["source"] = "wiki"
        r["wiki_rank"] = i
    _cache_put("sq", key, res)
    return res


def wiki_extract(title: str) -> str:
    """The LEAD extract of a Wikipedia article (round 2).

    Round 1's dominant failure: the right article was in the pool but
    its answer sentence never survived — trafilatura strips infoboxes
    (where heights/incumbents live) and page text is long. The lead
    extract is short and answer-dense: spot-checked live, it carried
    the wanted value for Chancellor of Germany (Merz), Jane Austen
    (English), Mount Everest (8,848), George Washington (Virginia),
    Alexander Fleming (Scottish)."""
    import html as _html
    r = _wiki_get({"action": "query", "prop": "extracts",
                   "exintro": "1", "explaintext": "1",
                   "titles": title, "format": "json"})
    r.raise_for_status()
    pages = r.json().get("query", {}).get("pages", {})
    for page in pages.values():
        if page.get("extract"):
            return _html.unescape(page["extract"])
    return ""


def _extract_cached(title: str) -> str:
    key = "extract:" + title
    hit = _cache_get("sq", key)
    if hit is not None:
        return hit
    try:
        text = wiki_extract(title)
    except Exception:
        return ""
    _cache_put("sq", key, text)
    return text


def _prefetch_extracts(titles: list[str]) -> None:
    """Fetch several lead extracts in ONE request and cache them.

    One call per article drew 429s for more than a third of Wikipedia
    requests, which lost the answer article altogether."""
    missing = [t for t in dict.fromkeys(titles)
               if _cache_get("sq", "extract:" + t) is None]
    if len(missing) < 2:
        return
    started = time.perf_counter()
    found: dict = {}
    try:
        r = _wiki_get({"action": "query", "prop": "extracts",
                       "exintro": "1", "explaintext": "1",
                       "exlimit": "max", "titles": "|".join(missing),
                       "format": "json"})
        r.raise_for_status()
        query = r.json().get("query", {})
        asked = {n["to"]: n["from"] for n in query.get("normalized", [])}
        for page in query.get("pages", {}).values():
            if page.get("extract"):
                title = page.get("title", "")
                found[asked.get(title, title)] = html.unescape(page["extract"])
    except Exception as e:
        logger.warning("Wikipedia extracts failed: %s: %s",
                       type(e).__name__, e)
        _trace.step("fetch", "wikipedia leads", seen=len(missing), kept=0,
                    started=started, error=_trace.error_name(e))
        return
    _trace.step("fetch", "wikipedia leads", seen=len(missing),
                kept=len(found), started=started)
    for title in missing:
        _cache_put("sq", "extract:" + title, found.get(title, ""))


def _wiki_title(url: str) -> str:
    """'https://en.wikipedia.org/wiki/Mona_Lisa' -> 'Mona Lisa'."""
    from urllib.parse import unquote
    if "wikipedia.org/wiki/" not in url:
        return ""
    return unquote(url.rsplit("/wiki/", 1)[-1]).replace("_", " ")


def _pool_is_junk(words: list[str], per_sub: list[list[dict]]) -> bool:
    """True when almost nothing retrieved covers half of the question's
    words: the engine matched one of them and ignored the rest."""
    if len(words) < 3:
        return False
    need = max(2, (len(words) + 1) // 2)
    strong = {r["url"] for results in per_sub for r in results
              if _relevance.matched(words, _relevance.text_of(r)) >= need}
    return len(strong) < 2


def _enforce_budget(payload: dict) -> None:
    """Trim payload['records'] in place to the TOKEN_BUDGET cap:
    drop lowest-priority records first, then shave the last record's
    key_facts/snippet.

    Round 7 — per-sub floor: while any sub-query still has MORE than
    2 records in the payload, drops come from those surplus subs
    (lowest priority first), never from a sub sitting at the floor.
    Round 6's payloads showed whole sub-queries trimmed out (e.g.
    'Turkey currency' contributed zero records to a capital+currency
    question), taking the second half of multi-part answers with
    them. Only when every sub is at the floor does the trim revert
    to plain lowest-priority drops.

    Phase 3, batch 10 — balanced trim: the floor still failed when
    the payload was fattest. #552 (capital + currency of New
    Zealand) ended with records from only 2 of its 4 subs: once
    every sub sat at the floor of 2, plain end-pops ate the
    globally-last sub (currency) down to ZERO while other subs
    kept 2 each. Drops now always come from a sub holding the
    MAXIMUM count (lowest priority within it), so sub counts stay
    balanced and no sub reaches zero while another holds more."""
    records = payload["records"]
    seen, tokens_in = len(records), est_tokens(json.dumps(payload))
    while est_tokens(json.dumps(payload)) > TOKEN_BUDGET \
            and len(records) > 1:
        counts: dict = {}
        for r in records:
            counts[r["sub_query"]] = counts.get(r["sub_query"], 0) + 1
        top = max(counts.values())
        idx = next(i for i in range(len(records) - 1, -1, -1)
                   if counts[records[i]["sub_query"]] == top)
        records.pop(idx)
    while est_tokens(json.dumps(payload)) > TOKEN_BUDGET and records:
        last = records[-1]
        if len(last.get("key_facts", "")) > 80:
            last["key_facts"] = last["key_facts"][:80]
        elif len(last["snippet"]) > 60:
            last["snippet"] = last["snippet"][:60]
        else:
            break
    tokens = est_tokens(json.dumps(payload))
    if tokens < tokens_in:
        _trace.step("filter", "token budget", seen=seen, kept=len(records),
                    drops={"over_budget": seen - len(records)},
                    tokens_in=tokens_in, tokens=tokens)


def _weak_subs(subs, per_sub, records) -> list:
    """Sub-queries whose retrieval looks thin — the LLM-assist V1
    trigger, taken from the study: pool < 3 results, no candidate
    record for the sub, or < 2 keyword hits in the sub's records."""
    pools = {sub: results for sub, results in zip(subs, per_sub)}
    weak = []
    for sub in subs:
        recs = [r for r in records if r.get("sub_query") == sub]
        text = " ".join((r.get("title", "") + " " +
                         r.get("snippet", "") + " " +
                         r.get("key_facts", "")) for r in recs)
        kw = {w.lower() for w in re.findall(r"[A-Za-z]{4,}", sub)} \
            - _extract._STOP
        hits = sum(1 for w in kw if w in text.lower())
        if len(pools.get(sub, [])) < 3 or not recs or hits < 2:
            weak.append(sub)
    return weak


def _search_all(query: str, fact: bool, primary: str = None,
                sink: list | None = None) -> list[dict]:
    """The free engines' pool, plus results from each keyed source.

    Keyed sources answer first; once one has, a slow free engine is not
    waited for. `sink` collects results as they arrive, for the reply to
    use if the whole search runs out of time."""
    def arrived(future) -> None:
        if sink is not None and not future.exception():
            sink.extend({**r, "sub_query": query} for r in future.result())

    names = _keyed_sources(primary)
    if not names:
        res = _search_free(query, fact, primary)
        if sink is not None:
            sink.extend({**r, "sub_query": query} for r in res)
        return res
    ex = ThreadPoolExecutor(max_workers=len(names) + 1)
    try:
        futures = [ex.submit(_trace.carry(
                                 _brave_cached if name == "brave" else
                                 lambda q, n=name: _keyed_cached(n, q)), query)
                   for name in names]
        free = ex.submit(_trace.carry(_search_free), query, fact, primary)
        for future in (*futures, free):
            future.add_done_callback(arrived)
        found, seen = [], set()
        for future in futures:
            for r in future.result():
                if r["url"] not in seen:
                    seen.add(r["url"])
                    found.append(r)
        done, _ = wait([free], timeout=FREE_GRACE_S if found else None)
        pool = free.result() if done else []
        if not done:
            _trace.searched("free engines", query, error="too_slow")
    finally:
        ex.shutdown(wait=False)
    return found + [r for r in pool if r["url"] not in seen]


def _search_free(query: str, fact: bool, primary: str = None) -> list[dict]:
    """Result pool for one sub-query. With primary=None (or rotation
    off) this is the legacy shape: Bing results, supplemented — for
    fact-shaped questions — with Wikipedia full-text results Bing's
    ranking missed, merged by URL, Bing order first.

    Under rotation (round 6) primary names the question's primary
    engine: 'bing' keeps the legacy merge but through the paced,
    breaker-tracked wrappers; 'wiki' serves the Wikipedia pool alone
    and only calls Bing when that pool is thin (< 3 results) — so
    half the questions cost Bing no requests at all."""
    if primary is None or not _ROTATION_ON:
        if not _config.source_enabled("bing") \
                and _config.source_enabled("wiki"):
            return _wiki_cached(query)   # Bing off: Wikipedia only
        res = _search_cached(query)
        for r in res:
            r.setdefault("source", "bing")
        if not fact or not _config.source_enabled("wiki"):
            return res
        seen = {r["url"] for r in res}
        return res + [w for w in _wiki_cached(query)
                      if w["url"] not in seen]
    if primary == "wiki":
        pool = _wiki_primary(query)
        if len(pool) < 3:
            seen = {r["url"] for r in pool}
            extra = _bing_cached(query) \
                if _config.source_enabled("bing") \
                else (_brave_cached(query)
                      if _config.brave_usable() else [])
            pool = pool + [r for r in extra if r["url"] not in seen]
        return pool
    if primary == "brave":
        pool = _brave_cached(query)
        for r in pool:
            r.setdefault("source", "brave")
        if not fact or not _config.source_enabled("wiki"):
            return pool
        seen = {r["url"] for r in pool}
        return pool + [w for w in _wiki_primary(query)
                       if w["url"] not in seen]
    # primary == "bing"
    res = _bing_cached(query)
    for r in res:
        r.setdefault("source", "bing")
    if not fact or not _config.source_enabled("wiki"):
        return res
    seen = {r["url"] for r in res}
    return res + [w for w in _wiki_primary(query) if w["url"] not in seen]


def _keyed_order(question: str, subs: list[str],
                 per_sub: list[list[dict]]) -> dict[str, int]:
    """URL -> place in the keyed sources' ranking. The results for the
    question as asked come before those for its rewrites."""
    def plain(text: str) -> str:
        return " ".join(re.findall(r"\w+", text.lower()))

    order: dict[str, int] = {}
    for sub, results in zip(subs, per_sub):
        base = 0 if plain(sub) == plain(question) else 100
        keyed = [r for r in results if r.get("source") in _KEYED]
        for i, r in enumerate(keyed):
            order[r["url"]] = min(base + i, order.get(r["url"], 10_000))
    return order


def _defines(question: str, title: str) -> bool:
    """True for "what is X" when the page title is X."""
    asked = re.match(r"\s*(?:(?:what|who)(?: is| are| was|'s) (?:a |an |the )?"
                     r"|define )(.+?)[?.\s]*$", question, re.I)
    head = re.split(r"\s+[-|\u2013\u2014(]\s*", title)[0].strip().lower()
    return bool(asked) and head == asked.group(1).strip().lower()


def _order_records(question: str, shape: dict, records: list[dict],
                   keyed_order: dict[str, int]) -> list[dict]:
    """Keyed web-search results keep their engine's order, ahead of the
    free pool; Wikipedia leads only when its page is the thing to define."""
    keyed = sorted((r for r in records if r["url"] in keyed_order),
                   key=lambda r: keyed_order[r["url"]])
    if not keyed:
        records = _relevance.drop_first_word_junk(question, records)
        return _relevance.lead_with_match(question, records)
    rest = [r for r in records if r["url"] not in keyed_order]
    ordered = keyed + _relevance.drop_first_word_junk(question, rest)
    for r in ordered:
        if "wikipedia.org" in r["url"] and _defines(question, r["title"]):
            return [r] + [o for o in ordered if o is not r]
    return ordered


def _procedures_first(question: str, records: list[dict], steps: dict[str, str],
                      snippets: dict[str, str],
                      read: set[str]) -> list[dict]:
    """For a how-to: the steps replace the page's opening, pages giving
    them lead, and unread social or video pages go when others were read."""
    listed = {}
    for r in records:
        url = r["url"]
        # a search snippet can list the steps of a page that refused us
        if url not in steps and (found := _howto.procedure(
                question, snippets.get(url, ""))):
            listed[url] = found
        if url in steps or url in listed:
            r["snippet"] = steps.get(url) or listed[url]
            r.pop("key_facts", None)
    from . import scrape  # it imports this module
    words = scrape.keywords(question)
    # pages sharing only "how" or "get" with the question are noise
    on_topic = [r for r in records if r.get("direct") or r["url"] in steps
                or r["url"] in listed
                or _relevance.matched(words, _relevance.text_of(r))
                >= min(2, len(words))]
    records = on_topic or records
    if read:
        records = [r for r in records if r.get("direct") or r["url"] in read
                   or not _howto.is_social(r["url"])]
    return sorted(records, key=lambda r: (
        not r.get("direct"), r["url"] not in steps, r["url"] not in listed,
        _howto.is_social(r["url"]) and r["url"] not in read))


def _flat(per_sub: list[list[dict]]) -> list[dict]:
    return [r for results in per_sub for r in results]


def _is_official(url: str) -> bool:
    return (urlparse(url).hostname or "").endswith(".gov")


def _answer_first(question: str, intent: str, records: list[dict],
                  texts: dict[str, str]) -> tuple[list[dict], str | None]:
    """Put the direct answer (for yearly figures, the official page) first,
    and say when a figure cannot be taken at face value."""
    direct = next((r for r in records if r.get("direct")), None)
    if direct is not None:
        records = [direct] + [r for r in records if not r.get("direct")]
    for r in records:
        r.pop("direct", None)
    if intent in ("quote", "sports"):
        return records, f"No live {intent}; figures may be stale."
    if intent == "practical":
        # a page that covers the asked altitude or amount beats one that
        # only explains the topic
        asked = re.findall(r"\d+", question.replace(",", ""))
        records = sorted(records, key=lambda r: not all(
            re.search(rf"\b{n}\b", _relevance.text_of(r).replace(",", ""))
            for n in asked))
    if intent != "yearly":
        return records, None
    year = re.search(r"\b20\d\d\b", question)
    records = sorted(records, key=lambda r: (
        not _is_official(r["url"]),
        bool(year) and year.group() not in _relevance.text_of(r)))
    ask = _figures.parse(question)
    if ask is None or not records:
        return records, None
    verdict = _figures.resolve(ask, [
        (r["url"], r["title"],
         f"{r['snippet']}\n{texts.get(r['url'], '')}") for r in records])
    if verdict.figure:
        lead = next(r for r in records if r["url"] == verdict.url)
        lead["key_facts"] = verdict.sentence
        records = [lead] + [r for r in records if r is not lead]
    else:
        # nothing settled: no records, so there is no number to pick up
        url = (records[0]["url"] if _is_official(records[0]["url"])
               else _live.search_link(question))
        return [], f"{verdict.notice} {url}"
    return records, verdict.notice


def run(question: str, use_cache: bool = True) -> dict:
    t0 = time.perf_counter()
    if use_cache:
        hit = _cache_get("q", question)
        if hit is not None:
            hit["cache_hit"] = True
            # entries cached before tiers existed carry no tier;
            # label them with the currently resolved tier
            hit.setdefault("tier", _tiers.current_tier())
            hit["timings"]["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            _trace.step("search", "saved answer", kept=hit.get("n_records"),
                        ms=hit["timings"]["total_ms"], cached=True)
            if hit.get("failed"):
                _trace.decide("verify", "not_settled")
            return hit
    # rotation (round 6): alternate the primary engine per question
    primary = _pick_primary() if _ROTATION_ON else None
    _CURRENT_PRIMARY[0] = primary
    result = _run_once(question, t0)
    if result["n_records"] == 0 and not result.get("failed") and (
            time.monotonic() + EMPTY_RETRY_WAIT_S
            < getattr(DEADLINE, "at", float("inf"))):
        # whole-question retry (round 4, gentler in round 5): an
        # empty payload almost always means a transient throttle
        # upstream, not a question with no answer. Wait longer, then
        # run the fan-out once more — under rotation the retry swaps
        # the primary engine, so a blocked source is not re-hammered
        # and the other index gets its chance at the question.
        time.sleep(EMPTY_RETRY_WAIT_S)
        _CURRENT_PRIMARY[0] = _next_engine(primary) \
            if primary is not None else None
        result = _run_once(question, t0)
    if (use_cache and (result["n_records"] > 0 or result.get("failed"))
            and not result.get("partial")):
        _cache_put("q", question, result)
    return result


def _run_once(question: str, t0: float, primary: str = None) -> dict:
    if primary is None:
        primary = _CURRENT_PRIMARY[0]
    plan_res = _planner.plan(question)
    subs = plan_res["sub_queries"]
    plan_ms = plan_res["planner_ms"]
    _trace.step("plan", plan_res["mode"], queries=subs, kept=len(subs),
                ms=plan_ms, error="llm_failed" if plan_res["error"] else "")

    # Intent-aware intake (extract.py) starts here: the question shape
    # decides whether the Wikipedia full-text supplement joins the
    # fan-out, and drives ranking below.
    shape = _extract.question_shape(question)
    is_coding = _coding.is_coding(question)
    is_price = re.search(r"\bhow much (?:does|do|is|are)\b.*\bcost\b|"
                         r"\bprice of\b", question, re.I)
    if is_coding or is_price:
        # encyclopedia full-text search is noise for these
        shape["fact"] = False
    intent = _intents.kind(question)
    how_to = _howto.is_how_to(question)
    # an encyclopedia has no procedures
    no_wiki = _intents.skips_wikipedia(question) or how_to
    if no_wiki:
        shape["fact"] = False
    words = _relevance.terms(question)

    sink = getattr(DEADLINE, "partial", None)
    lean = (keyless_mode() and not (is_coding or is_price or no_wiki)
            and intent not in ("quote", "sports", "yearly", "practical"))
    # fan-out: all sub-query searches in parallel
    t = time.perf_counter()
    with ThreadPoolExecutor(max_workers=len(subs) + 1) as ex:
        so_future = (ex.submit(_trace.carry(_coding.stackoverflow_records),
                               question)
                     if is_coding
                     and _config.route_enabled("stackoverflow") else None)
        # Wikipedia supplements the first three sub-queries only (all of
        # them for office holders, whose names sit deep): asking about
        # every one draws 429s, which cost more time than they help
        per_sub = list(ex.map(
            _trace.carry(lambda i_s: _search_all(
                i_s[1], (not lean and shape["fact"]
                         and (i_s[0] < 3 or shape["role"])),
                primary, sink)), enumerate(subs)))
        so_records = so_future.result() if so_future else []
    keywords = _relevance.terms(_planner.keyword_sub(question))
    if not so_records and subs and _pool_is_junk(keywords, per_sub):
        again = _planner.rescue_query(question)
        per_sub[0] = per_sub[0] + _search_all(again, shape["fact"], primary)
    if lean and per_sub:
        found = [r for query in _keyless.wiki_queries(question)
                 for r in _wiki_cached(query)]
        if sink is not None:
            sink.extend({**r, "sub_query": question} for r in found)
        per_sub[0] = per_sub[0] + found
        pooled = _flat(per_sub)
        per_sub = [_keyless.on_topic(question, per_sub[0])] + [
            [r for r in _keyless.on_topic(question, results + found)
             if r not in found] for results in per_sub[1:]]
        _trace.filtered("relevance", "off_topic", pooled, _flat(per_sub))
    if intent == "yearly" and per_sub:
        # the official page is often outranked by last year's summaries
        per_sub[0] = per_sub[0] + _search_all(f"{question} site:.gov",
                                              False, primary)
    if no_wiki:
        # encyclopedia text only when there is nothing else at all
        pooled = _flat(per_sub)
        per_sub = [[r for r in results if r.get("direct")
                    or "wikipedia.org" not in r["url"]] or results
                   for results in per_sub]
        _trace.filtered("relevance", "encyclopedia", pooled, _flat(per_sub))
    search_ms = (time.perf_counter() - t) * 1000

    # which engines actually contributed to each sub-query's pool
    # (round 6: the run report's source-share accounting)
    engine_served: dict = {}
    for results in per_sub:
        for eng in {r.get("source", "bing") for r in results}:
            engine_served[eng] = engine_served.get(eng, 0) + 1

    # Within each sub-query, demote dictionary / brand-collision
    # domains and partial-entity titles, boost authoritative ones and
    # full-entity titles BEFORE choosing what to fetch and what rides
    # along — demotion is a rank change, never a delete. The full
    # snippet is kept aside: it is a first-class extraction source
    # (answers often live in the snippet while page extraction
    # strips them).
    # Wikipedia full-text results get a small source bonus in every
    # sort (round 2): Wikipedia's own relevance ranking for fact
    # questions is much better than Bing's, and in round 1 generic
    # Bing-served articles ('Force', 'Country') won ties on order.
    # Wikipedia's own first hit is the article about the thing asked far
    # more often than any one-word match the web engine ranks first
    best_wiki = {r["url"] for results in per_sub for r in results
                 if r.get("wiki_rank") == 0}

    def _rank(r):
        return _extract.rank_adjust(r["url"], question, shape,
                                    r["title"]) + \
            (0.5 if r.get("source") == "wiki" else 0.0) + \
            (1.5 if r["url"] in best_wiki else 0.0) + \
            3.0 * _relevance.coverage(words, _relevance.text_of(r)) + \
            (2.0 if _relevance.names_entity(question, r["title"]) else 0.0)

    keyed_order = _keyed_order(question, subs, per_sub)

    fetch_targets, records, seen_urls = [], [], set()
    page_chars: dict[str, int] = {}     # page length before it is cut
    full_snippets = {}
    sources = {}
    for sub, results in zip(subs, per_sub):
        ranked = sorted(results,
                        key=lambda r: (bool(r.get("direct")),
                                       not (how_to
                                            and _howto.is_social(r["url"])),
                                       -keyed_order.get(r["url"], 10_000),
                                       _rank(r)),
                        reverse=True)
        for i, r in enumerate(ranked[:5]):
            if r["url"] in seen_urls:   # same page via two sub-queries: once
                continue
            seen_urls.add(r["url"])
            full_snippets[r["url"]] = r["snippet"]
            sources[r["url"]] = r.get("source", "bing")
            rec = {"title": r["title"], "url": r["url"],
                   "snippet": r["snippet"][:220], "sub_query": sub}
            if r.get("direct"):
                rec.update(snippet=r["snippet"][:500], direct=True)
            records.append(rec)
            # fetch the top THREE per sub-query (round 2: was 2),
            # capped at 10 fetches per question
            # many how-to sites refuse readers, so try further down
            if i < (5 if how_to else 3) and len(fetch_targets) < 10:
                fetch_targets.append(rec)
    _trace.filtered("ranking", "ranked_low", _flat(per_sub), records)

    def _fetch_text(args):
        """(lead_extract, page_text) for a fetch target. Wikipedia
        records also pull the article's LEAD extract: short,
        answer-dense, and it keeps the infobox facts (heights,
        incumbents) that page extraction strips. Round 5: extracts
        are capped to the first 5 fetch targets per question — they
        were the largest single source of Wikimedia calls."""
        rec, with_extract = args
        limit = _keyless.PAGE_CHARS if lean else _config.fetch_max_chars()
        full = fetch_extract(rec["url"],
                             max_chars=max(limit, BROWSED_PAGE_CHARS))
        page = full[:limit]
        page = page if page and not _looks_blocked(page) else ""
        page_chars[rec["url"]] = min(len(full), BROWSED_PAGE_CHARS)
        title = _wiki_title(rec["url"])
        lead = _extract_cached(title) if title and with_extract else ""
        return lead, page

    def _merge_facts(rec, lead, page):
        """key_facts with LEAD PRIORITY (round 2): the best sentences
        of the lead extract are taken first, then the best page
        sentences fill the remaining room — in round 1 the two were
        concatenated and generic high-overlap history sentences beat
        the lead's answer sentence. Sentences already visible in the
        record's snippet are skipped (they'd burn budget twice).

        Phase 3, batch 11: role questions take MORE of the lead
        (3 sentences / 420 chars) — office articles name the
        incumbent around the fourth lead sentence, after the
        definitional ones (#635 Canterbury: the name sentence sat
        behind three office-description sentences and the
        2-sentence take never reached it)."""
        snip = full_snippets.get(rec["url"], "")
        picked, seen = [], set()

        def take(text, limit, max_s):
            if not text:
                return
            kf = _extract.answer_sentences(
                f"{text} {snip}".strip(), question, rec["sub_query"],
                limit=limit, max_sentences=max_s)
            for s in kf.split(". "):
                s = s.strip()
                if not s:
                    continue
                key = re.sub(r"\s+", " ", s.lower())[:60]
                if key in seen or key in re.sub(
                        r"\s+", " ", rec["snippet"].lower()):
                    continue
                seen.add(key)
                picked.append(s)

        if intent in ("practical", "yearly"):
            # the answering passage, not the article's opening
            passage = _intents.best_passage(question, f"{page}\n{lead}")
            if passage:
                rec["key_facts"] = passage
                return
        if shape.get("role"):
            # Phase 3, batch 13: round 2 of the role take — the
            # batch-11 take (3/420) still cut mid-sentence before
            # the incumbent's name (#732 South Africa: facts ended
            # '…the last apartheid president, F..'). 5 sentences /
            # 700 chars of lead, and the joined-facts cap rises
            # with it; the budget trimmer compensates elsewhere.
            take(lead, 700, 5)
        else:
            # Phase 3, batch 15: fact questions take 3 lead
            # sentences / 420 chars (from 2 / 340) — event and
            # work articles state the answer in lead sentence 3
            # (#838: the 2024 final article names the winner in
            # its third sentence; the 2-sentence take stopped at
            # the tournament description).
            take(lead, 420, 3)
        take(page, 340, 2)
        if shape.get("role"):
            # Phase 3, batch 14: pin the incumbent sentence. The
            # fetched text of office articles often starts
            # mid-article (history/duties chunks — #782 Costa,
            # #783 Urquiza), so no lead take reaches the name;
            # scan the whole text for the sentence that names
            # the current holder and put it FIRST so the facts
            # cap cannot cut it.
            inc = _extract.incumbent_sentence(f"{lead} {page}")
            if inc:
                key = re.sub(r"\s+", " ", inc.lower())[:60]
                if key not in seen and key not in re.sub(
                        r"\s+", " ", rec["snippet"].lower()):
                    seen.add(key)
                    picked.insert(0, inc)
        if picked:
            cap = 900 if shape.get("role") else 620
            rec["key_facts"] = ". ".join(picked)[:cap]

    t = time.perf_counter()
    expires = getattr(DEADLINE, "at", None)

    def time_left() -> float | None:
        if expires is None:
            return None
        return max(0.0, expires - FINISH_MARGIN_S - time.monotonic())

    ex = ThreadPoolExecutor(max_workers=len(fetch_targets) + 1)
    try:
        if not is_coding:
            wait([ex.submit(_trace.carry(_prefetch_extracts),
                            [title for rec in fetch_targets[:5]
                             if (title := _wiki_title(rec["url"]))])],
                 timeout=time_left())
        futures = [ex.submit(_trace.carry(_fetch_text),
                             (rec, i < 5 and not is_coding))
                   for i, rec in enumerate(fetch_targets)]
        done, late = wait(futures, timeout=time_left())
        for rec, future in zip(fetch_targets, futures):
            if future in late:
                _trace.step("fetch", "page", url=rec["url"], kept=0,
                            error="too_slow")
        # a page that has not arrived leaves its record with the snippet
        texts = [f.result() if f in done else ("", "") for f in futures]
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    fetched_texts = [{"url": rec["url"], "title": rec["title"],
                      "sub_query": rec["sub_query"], "lead": lead,
                      "page": page}
                     for rec, (lead, page) in zip(fetch_targets, texts)]
    extract_started = time.perf_counter()
    for rec, (lead, page) in zip(fetch_targets, texts):
        if how_to:
            page = "\n".join(_howto.sentences(page))
        if lead or page:
            _merge_facts(rec, lead, page)
    steps_by_url = {}
    if how_to:
        for rec, (_, page) in zip(fetch_targets, texts):
            if steps := _howto.procedure(question, page):
                steps_by_url[rec["url"]] = steps
    read_urls = {f["url"] for f in fetched_texts if f["page"]}
    if lean:
        _keyless.add_passages(question, fetch_targets, {
            f["url"]: f"{f['lead']}\n{f['page']}" for f in fetched_texts})
    # snippet-only records: surface the snippet's answer sentence as
    # key_facts when it isn't already inside the (truncated) snippet
    fetched_ids = {id(r) for r in fetch_targets}
    for rec in records:
        if id(rec) in fetched_ids:
            continue
        snip = full_snippets.get(rec["url"], "")
        if len(snip) > len(rec["snippet"]):
            kf = _extract.answer_sentences(
                snip, question, rec["sub_query"],
                limit=220, max_sentences=1, fallback=False)
            if kf and kf not in rec["snippet"]:
                rec["key_facts"] = kf
    fetch_ms = (time.perf_counter() - t) * 1000
    _trace.step("extract", "key facts", seen=len(records),
                kept=sum(bool(r.get("key_facts")) for r in records),
                started=extract_started)

    # global intent-aware ordering, so the token budget below sheds
    # demoted records first and keeps authoritative ones
    records.sort(
        key=lambda r: _extract.rank_adjust(r["url"], question, shape,
                                           r["title"]) +
                      (0.5 if sources.get(r["url"]) == "wiki" else 0.0) +
                      (1.5 if r["url"] in best_wiki else 0.0) +
                      3.0 * _relevance.coverage(words, _relevance.text_of(r)) +
                      (2.0 if _relevance.names_entity(question, r["title"])
                       else 0.0),
        reverse=True)
    gathered = records
    records = _order_records(question, shape, records, keyed_order)
    _trace.filtered("relevance", "weak_match", gathered, records)
    if how_to:
        gathered = records
        records = _procedures_first(question, records, steps_by_url,
                                    full_snippets, read_urls)
        _trace.filtered("how-to", "no_steps", gathered, records)
    if so_records:
        # an actual answer outranks any scraped page
        records = so_records + [r for r in records
                                if r["url"] not in
                                {s["url"] for s in so_records}]

    found = len(records)
    records, notice = _answer_first(
        question, intent, records,
        {f["url"]: f"{f['lead']}\n{f['page']}" for f in fetched_texts})
    if found and not records:
        _trace.step("verify", "figures", seen=found, kept=0,
                    drops={"not_settled": found})
        _trace.decide("verify", "not_settled")
    elif not found:
        _trace.decide("filter" if any(per_sub) else "search", "no_results")

    # ---- LLM-assist stack (pro tier only; ported Dec 28, 2026
    # V1 query repair
    # + V4 verbatim-quote extraction + V2 record ranking all KEEP,
    # V3 sense check DROPPED and not ported). With the flag off (the
    # default) nothing below runs and the pipeline is exactly the
    # deterministic one. Every step is fail-soft: an LLM/helper error
    # leaves the deterministic result untouched.
    assist_info = None
    if _tiers.assist_enabled() and not _assist.assist_enabled():
        assist_info = {"enabled": False, "error": "ANTHROPIC_API_KEY not set"}
    elif _assist.assist_enabled():
        assist_info = {"enabled": True}
        client = _assist.HaikuClient()
        try:
            # V1 — repair weak sub-queries; the repaired pools are
            # searched/fetched/extracted with the pipeline's own
            # steps and merged into the candidate set.
            weak = _weak_subs(subs, per_sub, records)
            assist_info["weak_subs"] = weak
            if weak:
                repairs = _assist.repair_queries(client, question, weak)
                assist_info["repairs"] = {weak[i]: q for i, q
                                          in repairs.items()}
                for i, q in sorted(repairs.items()):
                    if q in subs:
                        continue
                    pool = _search_all(q, shape["fact"], primary)
                    ranked = sorted(pool, key=_rank, reverse=True)
                    new_targets = []
                    for j, r in enumerate(ranked[:5]):
                        if r["url"] in seen_urls:
                            continue
                        seen_urls.add(r["url"])
                        full_snippets[r["url"]] = r["snippet"]
                        sources[r["url"]] = r.get("source", "bing")
                        rec = {"title": r["title"], "url": r["url"],
                               "snippet": r["snippet"][:220],
                               "sub_query": q}
                        records.append(rec)
                        if j < 3:
                            new_targets.append(rec)
                    if new_targets:
                        with ThreadPoolExecutor(
                                max_workers=len(new_targets)) as ex2:
                            texts2 = list(ex2.map(
                                _trace.carry(_fetch_text),
                                [(rec, True) for rec in new_targets]))
                        for rec, (lead, page) in zip(new_targets, texts2):
                            fetched_texts.append(
                                {"url": rec["url"], "title": rec["title"],
                                 "sub_query": q, "lead": lead,
                                 "page": page})
                            if lead or page:
                                _merge_facts(rec, lead, page)
                if repairs:
                    records.sort(
                        key=lambda r: _extract.rank_adjust(
                            r["url"], question, shape, r["title"]) +
                        (0.5 if sources.get(r["url"]) == "wiki" else 0.0),
                        reverse=True)
            # V4 — verbatim quotes from the fetched texts, prepended
            # to the matching record's key_facts. extract_quotes
            # substring-verifies every quote against its source, so
            # unverified text can never enter a record.
            quotes = _assist.extract_quotes(client, question,
                                            fetched_texts)
            assist_info["v4_quotes"] = len(quotes)
            if quotes:
                by_url = {}
                for r in records:
                    by_url.setdefault(r["url"], r)
                cap = 900 if shape.get("role") else 620
                for src_i, quote in quotes:
                    rec = by_url.get(fetched_texts[src_i]["url"])
                    if rec is not None:
                        rec["key_facts"] = (
                            quote + " " + rec.get("key_facts", "")
                        ).strip()[:cap]
            # V2 — LLM ordering of the candidates; the deterministic
            # budget trim below keeps its top picks (per-sub floor
            # intact).
            if records:
                order = _assist.rank_records(client, question, records)
                records = [records[i] for i in order]
        except Exception as e:  # assist must never break a search
            assist_info["error"] = f"{type(e).__name__}: {e}"[:200]
        assist_info.update(client.totals())

    # enforce the token budget: drop lowest-priority records, then trim facts
    payload = {"question": question, "records": records}
    _enforce_budget(payload)

    total_ms = (time.perf_counter() - t0) * 1000
    result = {
        "question": question,
        "cache_hit": False,
        "sub_queries": subs,
        "planner": {k: plan_res[k] for k in
                    ("mode", "requested_mode", "planner_ms", "model",
                     "fallback", "error")},
        "payload": payload,
        "payload_tokens_est": est_tokens(json.dumps(payload)),
        "browsing_tokens": browsing_tokens(
            [page_chars.get(f["url"], 0) for f in fetched_texts
             if f["page"]]),
        "n_records": len(records),
        "primary_engine": primary,
        "tier": _tiers.current_tier(),
        "assist": assist_info,
        "engine_served": engine_served,
        "source_stats": {k: dict(v) for k, v in SOURCE_STATS.items()},
        "notice": notice,
        "partial": bool(late),
        # there were records and none could be stood behind
        "failed": bool(found and not records),
        "timings": {"plan_ms": round(plan_ms, 1),
                    "search_ms": round(search_ms, 1),
                    "fetch_extract_ms": round(fetch_ms, 1),
                    "total_ms": round(total_ms, 1)},
    }
    return result


if __name__ == "__main__":
    import sys
    res = run(" ".join(sys.argv[1:]) or "What is the capital of Australia?")
    print(json.dumps(res, indent=2)[:3000])
    print("\nTIMINGS:", res["timings"], "| payload tokens (est):",
          res["payload_tokens_est"], "| cache hit:", res["cache_hit"])
