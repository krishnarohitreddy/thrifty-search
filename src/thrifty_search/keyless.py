"""
What web_search does differently when no search API key is set.

The scraped web engine often matches only a question's first content word, and
Wikipedia refuses a client that asks it more than a few times in a burst. So
Wikipedia is asked once or twice per question, in keywords; web results that
share too little with the question are dropped when Wikipedia has some; and
more of each page read is returned, since nothing else checks the answer.
"""

from __future__ import annotations

import math
import re

from . import extract
from . import planner
from . import relevance

# reply budget when the caller did not choose one
REPLY_TOKENS = 1500
# room for the same records before they are compacted
PAYLOAD_TOKENS = 2100
PAGE_CHARS = 20_000
LINE_CHARS = 300
WIKI_RESULTS = 6
# (snippet, key_facts) characters in the reply: first record, then the others
FIRST_LIMITS = (500, 1400)
OTHER_LIMITS = (250, 700)

_SECOND_ASK = re.compile(
    r"\s+and\s+(?=(?:what|who|in|into|on|which|how|where|when)\b)", re.I)
_YEAR = re.compile(r"\b(?:1\d|20)\d\d\b|\bcentur(?:y|ies)\b|\b\d+ (?:BC|AD)\b")
_NUMBER = re.compile(r"\d|\b(?:two|three|four|five|six|seven|eight|nine|ten|"
                     r"eleven|twelve|fifteen|twenty|hundred|thousand)\b", re.I)
_CAUSE = re.compile(r"\b(?:because|due to|caus\w+|so that|which makes|results? "
                    r"(?:in|from)|therefore|as a result|by \w+ing)\b", re.I)


def wiki_queries(question: str) -> list[str]:
    """The keyword searches to put to Wikipedia: the whole question and, when
    it asks two things, the first on its own."""
    asked = question.strip().rstrip("?")
    parts = _SECOND_ASK.split(asked)
    texts = [parts[0], asked] if len(parts) > 1 else [asked]
    queries = (planner.keyword_sub(t) for t in texts)
    return list(dict.fromkeys(q for q in queries if q)) or [asked]


def on_topic(question: str, results: list[dict]) -> list[dict]:
    """Results without the web hits that share under half of the question's
    words; unchanged unless Wikipedia found something to fall back on."""
    words = relevance.terms(question)
    wiki = [r for r in results if r.get("source") == "wiki"]
    if len(words) < 2 or len(wiki) < 2:
        return results
    need = max(2, (len(words) + 1) // 2)
    return [r for r in results
            if r.get("source") == "wiki" or r.get("direct")
            or relevance.matched(words, relevance.text_of(r)) >= need]


def _sentences(text: str) -> list[str]:
    pieces = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])|\n+", text)
    out = []
    for piece in pieces:
        text = " ".join(piece.split())
        # tables and lists come through as one long line: cut it into windows
        out += [w for i in range(0, len(text), LINE_CHARS)
                if len(w := text[i:i + LINE_CHARS].strip()) >= 25]
    return out


def _type_bonus(sentence: str, question: str, wants: set[str],
                causal: bool) -> float:
    """How much a sentence looks like the kind of answer asked for."""
    bonus = 0.0
    if "year" in wants and _YEAR.search(sentence):
        bonus += 1.5
    if ("measure" in wants or re.search(r"\bhow many\b", question, re.I)) \
            and _NUMBER.search(sentence):
        bonus += 1.5
    if causal and _CAUSE.search(sentence):
        bonus += 1.0
    return bonus


def passages(question: str, documents: list[tuple[str, str]],
             limit: int) -> list[str]:
    """For each (title, text), its sentences that best cover the question,
    in reading order and at most `limit` characters; "" when none does.

    A word found in few sentences counts for more than one found in most.
    A title's words count for half in its own sentences, which mostly say
    "it" instead of repeating them.
    """
    words = relevance.terms(question)
    split = [_sentences(text) for _, text in documents]
    everything = [s.lower() for sentences in split for s in sentences]
    weight = {
        w: math.log(1 + len(everything)
                    / (1 + sum(relevance.matched([w], s) for s in everything)))
        for w in words
    }
    shape = extract.question_shape(question)
    wants, causal = shape.get("wants", set()), bool(shape.get("causal"))
    picked = []
    for (title, _), sentences in zip(documents, split):
        named = {w for w in words if relevance.matched([w], title)}
        scored = []
        for i, sentence in enumerate(sentences):
            low = sentence.lower()
            here = {w for w in words if relevance.matched([w], low)}
            score = sum(weight[w] for w in here) \
                + 0.5 * sum(weight[w] for w in named - here)
            if here:
                score += _type_bonus(sentence, question, wants, causal)
                scored.append((-score, i, sentence))
        chosen, used = [], 0
        for _, i, sentence in sorted(scored):
            if used + len(sentence) <= limit:
                chosen.append((i, sentence))
                used += len(sentence) + 1
        picked.append(" ".join(s for _, s in sorted(chosen)))
    return picked


def add_passages(question: str, records: list[dict],
                 texts: dict[str, str]) -> None:
    """Extend each read record's key_facts with the page's best sentences."""
    read = [r for r in records if texts.get(r["url"], "").strip()]
    found = passages(question, [(r["title"], texts[r["url"]]) for r in read],
                     OTHER_LIMITS[1])
    for record, passage in zip(read, found):
        have = record.get("key_facts", "")
        fresh = " ".join(s for s in _sentences(passage) if s not in have)
        if fresh:
            record["key_facts"] = f"{have} {fresh}".strip()
