"""
How much of a question a search result actually covers.

Scraped Bing often answers a long query by matching its first word only
("How tall is ..." returns dictionary pages for "tall"). Term coverage is
the general defence: it ranks such pages last and drops them when better
results exist.
"""

from __future__ import annotations

import re

_FILLER = frozenset(
    "a an the is are was were be been am do does did how what whats who "
    "whom whose when where why which can could would should will shall may "
    "i me my we our you your it its they them their this that these those "
    "of in on at to for from by with about into and or but if so than then "
    "please tell show give much many some any there here way best "
    "s t m re ve ll".split())


def terms(text: str) -> list[str]:
    """Content words, lower-cased, in order, without repeats."""
    words = re.findall(r"[a-z0-9][a-z0-9+#.']*", text.lower())
    words = (w.strip(".'").removesuffix("'s") for w in words)
    return list(dict.fromkeys(w for w in words if w and w not in _FILLER))


def matched(words: list[str], text: str) -> int:
    low = text.lower()
    # prefix match on a five-letter stem covers plurals and tenses
    return sum(1 for w in words
               if re.search(rf"(?<![a-z0-9]){re.escape(w[:5])}", low))


def coverage(words: list[str], text: str) -> float:
    return matched(words, text) / len(words) if words else 0.0


def text_of(record: dict[str, str]) -> str:
    return " ".join(record.get(k, "")
                    for k in ("title", "url", "snippet", "key_facts"))


def names_entity(question: str, title: str) -> bool:
    """True when a title is exactly a multi-word name from the question,
    i.e. it is that thing's own article."""
    head = re.split(r"\s+[-|\u2013\u2014]\s+", title)[0].strip().lower()
    if len(head.split()) < 2:
        return False
    words = question.split(" ", 1)[-1]
    return any(head == span.lower() for span in
               re.findall(r"[A-Z]\w+(?: [A-Z]\w+)+", words))


def drop_first_word_junk(question: str, records: list[dict[str, str]],
                         min_good: int = 3) -> list[dict[str, str]]:
    """Remove records matching at most one term, only when enough others
    match two or more; short questions are left alone."""
    words = terms(question)
    if len(words) < 3:
        return records
    good = [r for r in records if matched(words, text_of(r)) >= 2]
    return good if len(good) >= min_good else records


def lead_with_match(question: str,
                    records: list[dict[str, str]]) -> list[dict[str, str]]:
    """Move the first record covering two of the question's words to the
    front when the top one covers fewer."""
    words = terms(question)
    need = min(2, len(words))
    for i, record in enumerate(records):
        if matched(words, text_of(record)) >= need:
            return [record] + records[:i] + records[i + 1:]
    return records
