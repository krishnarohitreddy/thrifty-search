"""
Live headlines for web_search, from public RSS feeds (no API key).

BBC, NPR and Guardian feeds are offered for personal, non-commercial use;
see the README before shipping this to anyone else. Detection is strict:
a question is news only when every leftover word can be read as a topic.
"""

from __future__ import annotations

import html
import logging
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from . import config
from . import live
from . import middleware as mw
from . import serper

logger = logging.getLogger(__name__)

CACHE_KIND = "news"
CACHE_TTL_S = 15 * 60
MAX_FEED_BYTES = 2_000_000
MAX_RECORDS = 8
MAX_AGE_GENERAL = timedelta(days=3)
MAX_AGE_TOPIC = timedelta(days=14)


@dataclass(frozen=True)
class NewsIntent:
    """A live-news question; an empty topic means top headlines."""

    topic: str = ""
    # words from a follow-up clause, used only to order the headlines
    boost: tuple[str, ...] = ()


@dataclass(frozen=True)
class Headline:
    title: str
    url: str
    summary: str
    source: str
    published: datetime


_BBC = "https://feeds.bbci.co.uk/news/"
_GUARDIAN = "https://www.theguardian.com/"
FEEDS = {
    "top": (("BBC News", _BBC + "rss.xml"),
            ("NPR", "https://feeds.npr.org/1001/rss.xml")),
    "world": (("BBC News", _BBC + "world/rss.xml"),
              ("NPR", "https://feeds.npr.org/1004/rss.xml")),
    "technology": (("BBC News", _BBC + "technology/rss.xml"),
                   ("NPR", "https://feeds.npr.org/1019/rss.xml")),
    "business": (("BBC News", _BBC + "business/rss.xml"),
                 ("NPR", "https://feeds.npr.org/1006/rss.xml")),
    "science": (("BBC News", _BBC + "science_and_environment/rss.xml"),
                ("NPR", "https://feeds.npr.org/1007/rss.xml")),
    "health": (("BBC News", _BBC + "health/rss.xml"),
               ("NPR", "https://feeds.npr.org/1128/rss.xml")),
    "politics": (("BBC News", _BBC + "politics/rss.xml"),
                 ("NPR", "https://feeds.npr.org/1014/rss.xml")),
    "sports": (("BBC Sport", "https://feeds.bbci.co.uk/sport/rss.xml"),),
    "climate": (("The Guardian",
                 _GUARDIAN + "environment/climate-crisis/rss"),),
    "ai": (("The Guardian", _GUARDIAN
            + "technology/artificialintelligenceai/rss"),),
}
_SECTIONS = {
    "tech": "technology", "technology": "technology", "business": "business",
    "economy": "business", "finance": "business", "science": "science",
    "health": "health", "politics": "politics", "political": "politics",
    "sports": "sports", "sport": "sports", "world": "world",
    "global": "world", "international": "world", "ai": "ai",
    "artificial intelligence": "ai", "climate": "climate",
    "climate change": "climate",
}
_GUARDIAN_REGIONS = {
    "us": "us-news", "usa": "us-news", "united states": "us-news",
    "america": "us-news", "uk": "uk-news", "britain": "uk-news",
    "united kingdom": "uk-news", "australia": "australia-news",
}

# ------------------------------------------------------------------ intent ---

_NEWS_WORD = re.compile(r"\b(?:news|headlines?)\b")
_NOT_LIVE = re.compile(
    r"\b(?:how (?:do|does|did|to|is|are|can)|why|history|historical|define|"
    r"definition|meaning|what is (?:a|an)\b|fake|who|invented|founded|"
    r"newspaper|good news|bad news|api|rss|corp|corporation|example|write|"
    r"template|yesterday|last (?:week|month|year))\b")
_OTHER_OUTLETS = re.compile(
    r"\b(?:fox|cnn|cbs|nbc|abc|sky|reuters|al jazeera|google|yahoo|hacker)\b")
_LIVE_WORD = re.compile(
    r"\b(?:today|latest|breaking|current|recent|now|tonight|this week|"
    r"this morning|top|headlines)\b")
_ABOUT = re.compile(r"\bnews (?:on|about|from|in|for|regarding)\b")
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|"
          r"july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
          r"nov(?:ember)?|dec(?:ember)?)")
_DATE = re.compile(
    rf"\b(?:(?P<m1>{_MONTH}) (?P<d1>\d{{1,2}})(?:st|nd|rd|th)?"
    rf"|(?P<d2>\d{{1,2}})(?:st|nd|rd|th)? (?P<m2>{_MONTH}))"
    r"(?: (?P<y>\d{4}))?\b|\b(?P<iso>\d{4}-\d\d-\d\d)\b")
_FILLER = frozenset(
    "what is are the on in at of for about from regarding today todays "
    "latest breaking current recent now tonight this week morning top news "
    "headline headlines me show tell give get any some a an happening whats "
    "going please can you i and stories story update updates big main "
    "biggest right new bbc npr there catch up brief fill".split())


def _date_is_current(match: re.Match[str], today: date) -> bool:
    if match["iso"]:
        try:
            asked = date.fromisoformat(match["iso"])
        except ValueError:
            return False
    else:
        month_name = (match["m1"] or match["m2"])[:3]
        month = "jan feb mar apr may jun jul aug sep oct nov dec".split(
        ).index(month_name) + 1
        year = int(match["y"]) if match["y"] else today.year
        try:
            asked = date(year, month, int(match["d1"] or match["d2"]))
        except ValueError:
            return False
    return abs((asked - today).days) <= 1


# ways of asking for news that never say "news"; the live cue is what
# separates them from background questions
_CUE = (r"(?: (?:today|tonight|this week|this morning|lately|recently|"
        r"right now|now))")
_FRAMES = tuple(re.compile(p) for p in (
    # "with", not "in": "what is new in Django" asks for release notes
    r"^(?:(?:can|could) you )?(?:tell me )?what is new with (?:the )?"
    rf"(?P<topic>.+?){_CUE}?$",
    r"^(?:what is )?(?:the )?latest on (?:the )?(?P<topic>.+?)"
    rf"{_CUE}?$",
    r"^(?:what is )?(?:going on|happening|the latest|new) (?:in|with|on) "
    rf"(?P<topic>.+?){_CUE}$",
    rf"^what happened (?:in|with|to) (?P<topic>.+?){_CUE}$",
    rf"^(?:any|latest) (?:new )?updates? (?:on|about) (?P<topic>.+?){_CUE}?$",
    r"^why (?:is|are) (?:people|everyone|everybody) talking about "
    rf"(?P<topic>.+?){_CUE}$",
    r"^what (?:did|has) (?P<topic>.+?) (?:announced?|said|say|done?) "
    r"(?:today|this week|this morning)$",
    r"^(?:(?:what are|tell me|give me|show me) )?(?:the )?"
    r"(?:biggest|top|latest|main) stories (?:in|on|about|from) "
    rf"(?P<topic>.+?){_CUE}?$",
))
_PERSONAL = re.compile(r"\b(?:my|our|your)\b")
# words that narrow a story without naming it
_GENERIC = frozenset(
    "war talks talk deal strike strikes crisis conflict election elections "
    "situation peace ceasefire regulation".split())
_ALIASES = {"european union": "eu", "united nations": "un",
            "artificial intelligence": "ai"}


def _topic_words(text: str) -> list[str]:
    return [w for w in text.split() if w not in _FILLER]


def _framed(text: str) -> NewsIntent | None:
    """A news question worded without the word "news"."""
    if _PERSONAL.search(text):
        return None
    for pattern in _FRAMES:
        match = pattern.match(text)
        if match:
            topic = match["topic"]
            words = _topic_words(topic)
            if not words or len(words) > 4 or re.search(r"\d", topic):
                return None
            return NewsIntent(" ".join(words))
    return None


def detect(question: str, today: date | None = None) -> NewsIntent | None:
    """Parse a live-news question, or None to use the normal search."""
    today = today or date.today()
    text = live.normalise(question)
    if _OTHER_OUTLETS.search(text):
        return None
    framed = _framed(text)
    if framed is not None:
        return framed
    follow_up = ""
    head, _, tail = text.partition(" why ")
    # "latest news on X: why ..." asks for the story, then about it
    if tail and _NEWS_WORD.search(head) and _LIVE_WORD.search(head):
        text, follow_up = head, tail
    if "latest news" in text:
        # "how is X doing according to the latest news" asks for the news
        text = re.sub(r"^how (?:is|are) |\b(?:doing|according to)\b", " ",
                      text)
        text = " ".join(text.split())
    if not _NEWS_WORD.search(text) or _NOT_LIVE.search(text):
        return None
    dates = list(_DATE.finditer(text))
    if not all(_date_is_current(m, today) for m in dates):
        return None
    text = " ".join(_DATE.sub(" ", text).split())
    if re.search(r"\b(?:19|20)\d\d\b", text):
        return None
    words = [w for w in text.split() if w not in _FILLER]
    topic = " ".join(words)
    # nothing but filler around "news" is a request for headlines
    if not (dates or not words or _LIVE_WORD.search(text) or _ABOUT.search(text)
            or topic in _SECTIONS):
        return None
    if len(words) > 4:
        return None
    extra = tuple(w for w in _topic_words(follow_up)
                  if len(w) > 3 and w not in words)
    return NewsIntent(topic, extra)


# ------------------------------------------------------------------- feeds ---

def _clean(text: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html.unescape(text)).split())


def parse_feed(raw: bytes, source: str) -> list[Headline]:
    """Parse RSS 2.0. Rejects any DTD, so entity expansion cannot happen."""
    if len(raw) > MAX_FEED_BYTES:
        raise ValueError("feed too large")
    text = raw.decode("utf-8-sig")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("feed declares a DTD")
    items = []
    for item in ET.fromstring(text).iter("item"):
        title = _clean(item.findtext("title", ""))
        url = item.findtext("link", "").strip()
        try:
            published = parsedate_to_datetime(item.findtext("pubDate", ""))
        except (TypeError, ValueError):
            continue
        if not title or not url.startswith("https://"):
            continue
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        items.append(Headline(
            title, url, _clean(item.findtext("description", ""))[:200],
            source, published.astimezone(timezone.utc)))
    return items


def _fetch_feed(source: str, url: str) -> tuple[list[Headline], bool]:
    """(headlines, served_from_cache); a broken feed yields no headlines."""
    hit = mw._cache_get(CACHE_KIND, url)
    if hit is not None:
        return [Headline(**{**h, "published":
                            datetime.fromisoformat(h["published"])})
                for h in hit], True
    try:
        response = httpx.get(url, headers=live.HEADERS,
                             timeout=live.TIMEOUT_S, follow_redirects=True)
        response.raise_for_status()
        if response.url.scheme != "https":
            raise ValueError("feed redirected away from https")
        items = parse_feed(response.content, source)
    except (httpx.HTTPError, ValueError, ET.ParseError) as e:
        logger.warning("news feed %s failed: %s: %s", url,
                       type(e).__name__, e)
        return [], False
    try:
        mw._cache_put(CACHE_KIND, url,
                      [{**h.__dict__, "published": h.published.isoformat()}
                       for h in items])
    except OSError as e:
        logger.warning("news cache write failed: %s", e)
    return items, False


def _gather(feeds: tuple[tuple[str, str], ...]
            ) -> tuple[list[list[Headline]], bool]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        fetched = list(pool.map(lambda f: _fetch_feed(*f), feeds))
    return [items for items, _ in fetched], all(hit for _, hit in fetched)


def _interleave(lists: list[list[Headline]]) -> list[Headline]:
    """Alternate between feeds, keeping each editor's ordering."""
    out: list[Headline] = []
    seen: set[str] = set()
    for i in range(max(map(len, lists), default=0)):
        for items in lists:
            if i < len(items) and items[i].url not in seen:
                seen.add(items[i].url)
                out.append(items[i])
    return out


def _word_pattern(word: str) -> re.Pattern[str]:
    if word == "ai":
        return re.compile(r"\bAI\b|artificial intelligence", re.I)
    if len(word) <= 3:  # whole words only: "eu" must not match "euro"
        return re.compile(rf"\b{re.escape(word)}\b", re.I)
    return re.compile(rf"\b{re.escape(word)}", re.I)


def _subject(topic: str) -> list[str]:
    """The words a headline must all contain to be about the topic."""
    for name, short in _ALIASES.items():
        topic = topic.replace(name, short)
    words = topic.split()
    return [w for w in words if w not in _GENERIC] or words


def headlines(topic: str, now: datetime,
              boost: tuple[str, ...] = ()) -> tuple[list[Headline], bool]:
    """Recent headlines for a topic ("" for the top stories)."""
    # "us economy" is the business section, not two words to find together
    if topic.startswith("us ") and topic[3:] in _SECTIONS:
        topic = topic[3:]
    if not topic or topic in _SECTIONS:
        lists, cached = _gather(FEEDS[_SECTIONS.get(topic, "top")])
        max_age = MAX_AGE_TOPIC if topic else MAX_AGE_GENERAL
        items = _interleave(lists)
    else:
        subject = _subject(topic)
        region = " ".join(subject)
        slug = _GUARDIAN_REGIONS.get(
            topic, "world/" + re.sub(r"[^a-z0-9]+", "-", region))
        extra = FEEDS["ai"] if "ai" in subject else ()
        lists, cached = _gather(
            (("The Guardian", f"{_GUARDIAN}{slug}/rss"),)
            + FEEDS["top"] + FEEDS["world"] + FEEDS["technology"]
            + FEEDS["business"] + extra)
        patterns = [_word_pattern(w) for w in subject]
        # The Guardian's per-region feed is on topic by construction.
        items = _interleave(
            [lists[0]] + [[h for h in feed
                           if all(p.search(f"{h.title} {h.summary}")
                                  for p in patterns)]
                          for feed in lists[1:]])
        max_age = MAX_AGE_TOPIC
        wanted = [_word_pattern(w) for w in (*topic.split(), *boost)
                  if w not in subject]
        if wanted:  # stable: editors' order is kept among equals
            items.sort(key=lambda h: -sum(
                bool(p.search(f"{h.title} {h.summary}")) for p in wanted))
    return [h for h in items if now - h.published <= max_age], cached


def _serper_news(intent: NewsIntent) -> tuple[list[dict[str, str]], bool]:
    """Google News results for the topic, or [] so the feeds answer."""
    query = " ".join((intent.topic, *intent.boost)).strip() or "top news"
    key = "serper-news:" + query
    hit = mw._cache_get(CACHE_KIND, key)
    if hit is not None:
        return hit, True
    try:
        data = serper.post("news", {"q": query, "num": 6, "tbs": "qdr:w"},
                           config.serper_api_key())
    except Exception as e:  # the type only: nothing from the request
        logger.warning("serper news failed: %s", type(e).__name__)
        return [], False
    records = [{
        "title": n.get("title", ""),
        "url": n.get("link", ""),
        "snippet": n.get("snippet", "")[:160],
        "key_facts": ", ".join(p for p in (n.get("source"), n.get("date"))
                               if p),
        "sub_query": f"news {intent.topic}".strip(),
    } for n in data.get("news") or [] if n.get("link")][:6]
    if records:
        mw._cache_put(CACHE_KIND, key, records)
    return records, False


def lookup(question: str,
           now: datetime | None = None) -> dict[str, Any] | None:
    """Answer a news question, or None (never raises) for normal search."""
    started = time.perf_counter()
    try:
        now = now or datetime.now(timezone.utc)
        intent = detect(question, today=now.astimezone().date())
        if intent is None:
            return None
        if config.serper_usable():
            records, cached = _serper_news(intent)
            if records:
                return live.result(question, records, mode="news",
                                   engine="serper-news", cache_hit=cached,
                                   started=started)
        items, cached = headlines(intent.topic, now, intent.boost)
        if not items:
            return None
        label = f"news {intent.topic}".strip()
        records = [{
            "title": h.title,
            # tracking parameters only cost tokens
            "url": h.url.split("?")[0],
            "snippet": h.summary,
            "key_facts": f"{h.source}, published "
                         f"{h.published:%Y-%m-%d %H:%M} UTC.",
            "sub_query": label,
        } for h in items[:MAX_RECORDS]]
        return live.result(question, records, mode="news", engine="rss",
                           cache_hit=cached, started=started)
    except Exception as e:  # a news failure must never break a search
        logger.warning("news lookup failed, using web search: %s: %s",
                       type(e).__name__, e)
        return None
