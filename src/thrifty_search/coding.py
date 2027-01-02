"""
Programming questions: recognise them, form keyword queries, and pull
answers from the Stack Exchange API (no key, 300 requests/day per IP,
content CC BY-SA 4.0).
"""

from __future__ import annotations

import html
import logging
import math
import re
import time
from typing import Any

import httpx
from bs4 import BeautifulSoup

from . import live
from . import relevance
from . import trace

logger = logging.getLogger(__name__)

API = "https://api.stackexchange.com/2.3/"

# unambiguous names; words like "go", "node" or "react" alone are not enough
_TECH = re.compile(
    r"(?<![\w.])(git|github|python|pip|javascript|typescript|node\.?js|npm|"
    r"yarn|docker|kubernetes|kubectl|linux|bash|zsh|sql|postgres(?:ql)?|"
    r"mysql|sqlite|css|html|java|kotlin|golang|rustc|(?<=in )rust|c\+\+|c#|"
    r"php|django|flask|pandas|numpy|reactjs|vim|ssh|regex|powershell|"
    r"homebrew|conda|venv|pytest|webpack|terraform|curl|ripgrep|grep|"
    r"lsof|chmod|rsync|jq|shell script|makefile|tar(?= command| file)|(?<=with )uv|uv(?= (?:venv|pip|run|add|sync))|macos|(?<=on )mac|(?<=on my )mac)(?![\w+#])", re.I)
_HOW_OR_ERROR = re.compile(
    r"\bhow (?:do|can|to|would|should)\b|\berror\b|\bexception\b|\bfix\b|"
    r"\bundo\b|\bnot working\b|\bdifference between\b|\bquery\b|\bpermission denied\b|\bconnection refused\b|\bhow do i see\b|\b(?:what|which) (?:flag|option)\b|\bfails?\b|\bcommand\b|\bin (?:python|bash|"
    r"javascript|sql|java|css|git|linux|pandas|docker)\b|\w+(?:Error|"
    r"Exception)\b", re.I)

_backoff_until = [0.0]


# Python exception names identify the language without saying it
_PYTHON_ERROR = re.compile(
    r"\b(?:ModuleNotFound|Import|Indentation|Key|Attribute)Error\b")


# git work is usually asked about without saying "git"
_GIT_TASK = re.compile(
    r"\b(?:revert|undo|amend|squash|rebase|cherry[- ]pick|unstage)\b.*"
    r"\bcommits?\b|\bpushed commit\b", re.I)


def is_coding(question: str) -> bool:
    if _PYTHON_ERROR.search(question) or (
            _GIT_TASK.search(question) and _HOW_OR_ERROR.search(question)):
        return True
    return bool(_TECH.search(question) and _HOW_OR_ERROR.search(question))


def keyword_query(question: str) -> str:
    """The technology name first, then the content words in order.

    Bing weights the leading term heavily, so "git undo last commit" finds
    Git pages where "undo last git commit" finds word processors.
    """
    words = [w.rstrip(":") for w in relevance.terms(question)
             if w not in ("fix", "solve", "check", "find", "see")]
    tech = _TECH.search(question)
    if tech is None and _GIT_TASK.search(question):
        return " ".join(["git"] + words)
    if tech is None and not _PYTHON_ERROR.search(question):
        return " ".join(words)
    name = tech.group(1).lower() if tech else "python"
    return " ".join([name] + [w for w in words if w != name])


def _get(path: str, params: dict[str, Any],
         site: str = "stackoverflow") -> list[dict[str, Any]]:
    if time.monotonic() < _backoff_until[0]:
        return []
    response = httpx.get(API + path, params={**params, "site": site},
                         headers=live.HEADERS, timeout=live.TIMEOUT_S)
    response.raise_for_status()
    data = response.json()
    # the API requires callers to honour `backoff`
    _backoff_until[0] = time.monotonic() + data.get("backoff", 0)
    return data.get("items", [])


def _answer_text(body: str, limit: int) -> str:
    soup = BeautifulSoup(body, "html.parser")
    parts = []
    for tag in soup.find_all(["p", "pre", "li"], recursive=True):
        if tag.name == "p" and tag.find_parent("li"):
            continue
        text = tag.get_text(" " if tag.name != "pre" else "").strip()
        if not text:
            continue
        parts.append(f"`{text}`" if tag.name == "pre" else
                     " ".join(text.split()))
    return " ".join(parts)[:limit]


# verbs that describe the asking, not the problem
_ASKING = frozenset(
    "check find see get use make makes want need flag option".split())
# below this score a question is unlikely to be the well-answered one
_WELL_VOTED = 100
# names that are also Stack Overflow tags, where spelling differs
_TAGS = {"golang": "go", "rustc": "rust", "nodejs": "node.js",
         "postgres": "postgresql", "reactjs": "reactjs", "kubectl": "kubernetes",
         "pip": "python", "npm": "node.js"}


def _fit(words: list[str], item: dict[str, Any]) -> tuple[bool, float]:
    """(on topic, rank). Title coverage counts far more than votes, so a
    popular off-topic question cannot beat a precise one. The technology
    name is left out: titles rarely repeat what the tags already say."""
    subject = [w for w in words if not _TECH.fullmatch(w)] or words
    share = relevance.coverage(subject, html.unescape(item["title"]))
    return share >= 0.5, share ** 4 * math.log(max(item.get("score", 0), 0) + 2)


def _search(words: list[str]) -> list[dict[str, Any]]:
    """Relevance search, plus by-votes searches when that only turns up
    obscure questions."""
    params = {"order": "desc", "pagesize": 8, "answers": 1}
    items: list[dict[str, Any]] = []
    for length in (len(words), 4, 3):
        items = _get("search/advanced", {
            **params, "q": " ".join(words[:length]), "sort": "relevance"})
        if items or len(words) <= 3:
            break
    top = max(items, key=lambda i: _fit(words, i), default=None)
    if top is None or not _fit(words, top)[0] or top["score"] < _WELL_VOTED:
        subject = [w for w in words if not (
            _TECH.fullmatch(w) or w.endswith(("error", "exception")))]
        tech = next((w for w in words if _TECH.fullmatch(w)), None)
        if len(subject) >= 2 and tech:
            items = items + _get("search/advanced", {
                **params, "q": " ".join(subject),
                "tagged": _TAGS.get(tech, tech), "sort": "votes"})
        if len(subject) >= 2:
            # error messages are often found only by title
            items = items + _get("search/advanced", {
                **params, "title": " ".join(subject), "sort": "votes"})
    return list({i["question_id"]: i for i in items}.values())


@trace.searches("stackoverflow")
def stackoverflow_records(question: str) -> list[dict[str, str]]:
    """Up to two questions, the best one with its top answer. Never raises."""
    try:
        words = [w for w in keyword_query(question).split()
                 if w not in _ASKING and not w.isdigit()]
        items = _search(words)
        if not items:
            return []
        best = sorted(items, key=lambda i: _fit(words, i), reverse=True)[:2]
        # an off-topic answer at the top of the results is worse than none
        best = [i for i in best if _fit(words, i)[0]]
        if not best:
            return []
        answers = _get(f"questions/{best[0]['question_id']}/answers", {
            "sort": "votes", "order": "desc", "pagesize": 5,
            "filter": "withbody"})
        accepted = best[0].get("accepted_answer_id")
        answer = next((a for a in answers if a["answer_id"] == accepted),
                      answers[0] if answers else None)
        records = []
        for i, item in enumerate(best):
            record = {
                "title": html.unescape(item["title"]) + " - Stack Overflow",
                "url": item["link"],
                "snippet": f"Stack Overflow question, score "
                           f"{item.get('score', 0)}, "
                           f"{item.get('answer_count', 0)} answers "
                           "(CC BY-SA).",
                "sub_query": " ".join(words),
            }
            if i == 0 and answer is not None:
                author = html.unescape(
                    answer.get("owner", {}).get("display_name", "unknown"))
                record["key_facts"] = (
                    f"Answer by {author} (score {answer.get('score', 0)}): "
                    + _answer_text(answer.get("body", ""), 900))
            records.append(record)
        return records
    except Exception as e:  # this source must never break a search
        logger.warning("Stack Exchange lookup failed: %s: %s",
                       type(e).__name__, e)
        return []


_SITES = (
    ("diy", r"drywall|faucet|toilet|sink|pipe|outlet|caulk|roof|tile|grout|"
            r"deck|furnace|water heater|ceiling|insulation|breaker|wiring|"
            r"dishwasher|washing machine|dryer|fridge|refrigerator|gutter"),
    ("gardening", r"tomato(?:es)?|plants?|lawn|soil|seedlings?|pruning|"
                  r"compost|houseplants?"),
    ("cooking", r"sourdough|dough|bread|bake|baking|cook|cooking|recipe|oven|"
                r"sauce|yeast|meringue|steak|rice|buttermilk|substitute|flour|eggs?"),
    ("mechanics", r"car|engine|brakes?|tires?|car battery|transmission|"
                  r"radiator|coolant|alternator"),
    ("lifehacks", r"stains?|wax|odou?r|smell|sticker|residue|lint|rust|"
                  r"fog|fogging|flies|ants|mice|pests?|mold|mildew|wrinkles?"),
)


def site_for(question: str) -> str:
    low = question.lower()
    return next((s for s, x in _SITES if re.search(rf"\b(?:{x})\b", low)), "")


@trace.searches("stackexchange")
def site_records(question: str, words: list[str]) -> list[dict[str, str]]:
    """The top answer from the Stack Exchange site for a household, cooking
    or car question, or []. Never raises."""
    site = site_for(question)
    if not site or not words:
        return []
    try:
        items: list[dict[str, Any]] = []
        # every word must match, so shorten until something does
        for tried in (words, words[1:], words[:3], words[:2]):
            items = _get("search/advanced", {
                "q": " ".join(tried), "sort": "relevance",
                "order": "desc", "pagesize": 8, "answers": 1}, site)
            if items:
                break
        fit = [i for i in items if relevance.coverage(
            words, html.unescape(i["title"])) >= 0.5]
        if not fit:
            return []
        best = max(fit, key=lambda i: (relevance.coverage(
            words, html.unescape(i["title"])), i.get("score", 0)))
        answers = _get(f"questions/{best['question_id']}/answers", {
            "sort": "votes", "order": "desc", "pagesize": 1,
            "filter": "withbody"}, site)
        if not answers:
            return []
        return [{"title": html.unescape(best["title"]) + " - Stack Exchange",
                 "url": best["link"],
                 "snippet": _answer_text(answers[0].get("body", ""), 420)
                            + " (CC BY-SA)",
                 "sub_query": question}]
    except Exception as e:  # this source must never break a search
        logger.warning("Stack Exchange lookup failed: %s", type(e).__name__)
        return []
