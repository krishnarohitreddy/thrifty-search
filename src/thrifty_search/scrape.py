"""
Reading candidate pages directly when the normal search has failed.

Requests say who they are, obey robots.txt, and take a refusal (403, 429)
as an answer. What comes back is untrusted text: it is only ever quoted.
"""

from __future__ import annotations

import logging
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from . import howto
from . import live
from . import middleware as mw
from . import relevance
from . import safefetch
from . import trace

logger = logging.getLogger(__name__)

MAX_PAGES = 4
PAGE_TIMEOUT_S = 6.0
# RFC 9309 asks crawlers to read at least 500 KiB
MAX_ROBOTS_CHARS = 512_000
MAX_ROBOTS_LINES = 10_000
PASSAGE_CHARS = 420
ROBOTS_AGENT = "thrifty-search"

Record = dict[str, str]

# words that phrase a question without naming its subject
_ASKING = frozenset(
    "get gets got getting out not why does cause causes caused causing make "
    "makes making keep keeps fix remove removing small big properly best way "
    "ways won't doesn't isn't can't don't work working works need needs use "
    "using off up down after before still own good options option ideas "
    "tips rid stop instead kitchen house home".split())
_DICTIONARIES = re.compile(
    r"(?:^|\.)(?:merriam-webster\.com|dictionary\.com|dictionary\.cambridge\.org|"
    r"cambridge\.org|collinsdictionary\.com|wiktionary\.org|"
    r"thefreedictionary\.com|vocabulary\.com|britannica\.com/dictionary|"
    r"yourdictionary\.com|wordreference\.com)$")


def keywords(question: str) -> list[str]:
    """The words that name what is asked about."""
    words = relevance.terms(question)
    return [w for w in words if w not in _ASKING] or words


def _stem(word: str) -> str:
    """Pattern for a word and its endings, long words cut less short than a
    five-letter stem so "tablecloth" is not met by "table"."""
    if len(word) <= 3:
        return rf"\b{re.escape(word)}s?\b"
    return rf"\b{re.escape(word[:max(4, len(word) - 3)])}"


def matches(question: str, record: Record) -> int:
    """How many keywords a result covers, or 0 when too few to be about the
    question."""
    words = keywords(question)
    host = urlparse(record.get("url", "")).hostname or ""
    if (_DICTIONARIES.search(host)
            and not re.search(r"\b(?:mean|meaning|define|definition)\b",
                              question, re.I)):
        return 0
    text = relevance.text_of(record).lower().replace("a/c", "ac")
    found = sum(bool(re.search(_stem(w), text)) for w in words)
    need = len(words) if len(words) <= 3 else math.ceil(len(words) * 0.75)
    return found if words and found >= need else 0


class RobotsUnreadable(Exception):
    """robots.txt could not be had, so nothing is known about the page."""


def _rules(page: safefetch.Page) -> list[str]:
    """The directives of a robots.txt, in a size the standard parser can take:
    its time grows with the square of the repeated groups and user-agent
    lines. Too large raises, since dropping rules could allow a page that the
    site disallows."""
    if page.truncated or len(page.text) > MAX_ROBOTS_CHARS:
        raise RobotsUnreadable("it is too large")
    lines: list[str] = []
    agents: set[str] = set()  # named by the group being opened
    for raw in page.text.splitlines():
        line = raw.split("#", 1)[0].strip()
        name, colon, value = line.partition(":")
        if not colon:
            continue
        name = name.strip().lower()
        if name == "user-agent":
            agent = value.strip().lower()
            if agent in agents:
                continue
            agents.add(agent)
        elif name in ("allow", "disallow", "crawl-delay", "request-rate"):
            agents = set()
        lines.append(line)
        if len(lines) > MAX_ROBOTS_LINES:
            raise RobotsUnreadable("it is too large")
    return lines


def robots_check(url: str, expires: float) -> bool:
    """Whether robots.txt allows `url`; raises RobotsUnreadable for network,
    TLS and server errors."""
    parts = urlparse(url)
    robots = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        page = safefetch.fetch(robots, live.HEADERS,
                               _left(expires), expires=expires)
    except safefetch.Blocked:
        raise  # said as what it is
    except safefetch.Refused as e:
        raise RobotsUnreadable(str(e)) from e
    except Exception as e:
        raise RobotsUnreadable(type(e).__name__) from e
    if page.status >= 500:
        raise RobotsUnreadable(f"HTTP {page.status}")
    if page.status in (401, 403, 429):
        return False
    if page.status >= 400:
        return True  # there are no rules
    parser = RobotFileParser()
    parser.parse(_rules(page))
    return parser.can_fetch(ROBOTS_AGENT, url)


def robots_allows(url: str, expires: float) -> bool:
    """robots_check, with unreadable rules counting as "no"."""
    try:
        return robots_check(url, expires)
    except (RobotsUnreadable, safefetch.Blocked):
        return False


def _left(expires: float) -> float:
    return max(0.1, min(PAGE_TIMEOUT_S, expires - time.monotonic()))


def passages(question: str, text: str) -> tuple[str, float]:
    """The sentences of a page that cover the question best, and their
    score; ("", 0) when nothing covers two of its words."""
    words = keywords(question)
    sentences = howto.sentences(text)
    scored = []
    for i in range(len(sentences)):
        window = " ".join(sentences[i:i + 2])[:PASSAGE_CHARS]
        hits = relevance.matched(words, window)
        if hits >= min(2, len(words)) and words:
            score = hits + bool(re.search(r"\d", window))
            scored.append((-score, i, window))
    picked: list[tuple[int, str]] = []
    for _, i, window in sorted(scored):
        if len(picked) < 2 and all(abs(i - j) > 1 for j, _w in picked):
            picked.append((i, window))
    if not picked:
        return "", 0.0
    joined = " ... ".join(w for _, w in sorted(picked))[:PASSAGE_CHARS]
    return joined, float(-min(scored)[0])


def _read(question: str, candidate: Record,
          expires: float) -> tuple[Record | None, float, str]:
    """(record, score, why not) for one candidate page."""
    url = candidate["url"]
    host = urlparse(url).hostname or url
    try:
        page = safefetch.fetch(url, live.HEADERS, _left(expires),
                               allowed=lambda u: robots_allows(u, expires),
                               expires=expires)
    except safefetch.Refused as e:
        return None, 0.0, f"{host} ({e})"
    except Exception as e:  # any transport failure skips the page
        return None, 0.0, f"{host} ({type(e).__name__})"
    if page.status != 200:
        return None, 0.0, f"{host} (HTTP {page.status})"
    if page.content_type and not re.search(r"text/|html|xml",
                                           page.content_type):
        return None, 0.0, f"{host} (not a text page)"
    text = mw.extract_text(page.text)
    if mw._looks_blocked(text[:2000]):
        return None, 0.0, f"{host} (bot check)"
    passage, score = passages(question, text)
    if howto.is_how_to(question) and (
            steps := howto.procedure(question, text)):
        # a page with the steps beats one that only mentions the words
        passage, score = steps, score + 10
    if not passage:
        return None, 0.0, f"{host} (nothing relevant)"
    return ({"title": candidate.get("title") or host, "url": url,
             "snippet": passage, "sub_query": question}, score, "")


def _traced_read(question: str, candidate: Record,
                 expires: float) -> tuple[Record | None, float, str]:
    started = time.perf_counter()
    record, score, why = _read(question, candidate, expires)
    trace.step("fetch", "page passages", url=candidate["url"],
               kept=int(record is not None),
               tokens=len(record["snippet"]) // 4 if record else None,
               started=started,
               # "host (reason)": the host is already in the address
               error=why.partition(" (")[2].removesuffix(")")
               .replace("robots.txt", "robots rules"))
    return record, score, why


def read(question: str, candidates: list[Record],
         expires: float) -> tuple[list[Record], list[str]]:
    """(records holding relevant passages, pages skipped and why)."""
    urls = {c["url"]: c for c in candidates if c.get("url")}
    ordered = list(urls.values())
    if howto.is_how_to(question):  # page slots go to readable sites first
        ordered.sort(key=lambda c: howto.is_social(c["url"]))
    chosen = ordered[:MAX_PAGES]
    if not chosen or expires <= time.monotonic():
        return [], []
    pool = ThreadPoolExecutor(max_workers=len(chosen))
    try:
        futures = [pool.submit(trace.carry(_traced_read), question, c, expires)
                   for c in chosen]
        done, late = wait(futures, timeout=expires - time.monotonic())
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    results = [f.result() for f in futures if f in done]
    found = sorted((r for r in results if r[0]), key=lambda r: -r[1])
    skipped = [why for _, _, why in results if why]
    if late:
        skipped.append(f"{len(late)} page(s) too slow")
        trace.step("fetch", "page passages", seen=len(late), kept=0,
                   error="too_slow")
    return [r[0] for r in found], skipped
