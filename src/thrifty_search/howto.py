"""
How-to questions: the passage is the procedure itself.

A page about a task usually opens with view counts, subscription pitches and
a story, so the passage that shares most words with the question is rarely
the answer. What answers it are the sentences that tell the reader to do
something, kept in page order.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

from . import coding
from . import relevance

STEP_CHARS = 500
MAX_STEPS = 8

_HOW_TO = re.compile(
    r"\s*(?:how (?:to|do (?:i|you|we)|can (?:i|you|we)|should (?:i|you|we))\b|"
    r"(?:what(?:'s| is) the )?(?:best |easiest )?way to\b|steps (?:to|for)\b)",
    re.I)

_BOILERPLATE = re.compile(
    r"has been viewed|\b[\d,.]+\s*(?:million |thousand |k\+? |m\+? )?"
    r"(?:views|times|subscribers|readers|shares|followers)\b|"
    r"\bsubscri(?:be|bers|ption)\b|newsletter|sign (?:up|in)\b|log ?in\b|"
    r"\b(?:follow|like|join) us\b|let us know|leave a comment|"
    r"thanks? (?:for|to all)|our (?:favou?rite|best|latest|newsletter)|"
    r"affiliate|we (?:may )?earn|advertisement|cookie|all rights reserved|"
    r"(?:last )?updated:? |\bread (?:more|next|also)\b|in this (?:article|"
    r"post|guide|video)|this article (?:was|is|has|will)|co-authored|"
    r"fact[- ]checked|expert interview|reader[- ]approved|table of contents|"
    r"you (?:may|might) also|related:|click here|check out|hope you|"
    r"enable (?:js|javascript|cookies)|ad ?blocker|"
    r"^(?:love|enjoy),?$", re.I)

_VERBS = frozenset(
    "add adjust air allow apply arrange attach avoid bake beat bend blend "
    "blot boil bring brush buff build burn buy call carefully carve change "
    "check chill choose clamp clean clear click clip close coat combine "
    "connect continue cook cool cover crack crush cut dab damp dampen "
    "dip disconnect dissolve drain drape drill drive drop dry dust empty "
    "examine fill find finish fit flatten flip flush fold freeze fry gather "
    "gently get give glue grab grate grease grind hang heat hold insert "
    "inspect install iron keep knead knot label launder lay leave let lift "
    "light line loosen lower make mark measure melt microwave mist mix "
    "moisten mop mount move open pack paint pat peel pick pierce place plant "
    "plug position pour preheat prepare press prune pull pump push put raise "
    "reattach reconnect reduce release remove repeat replace reset restart "
    "return rinse roll rotate rub run sand saturate save scoop scrape scrub "
    "seal season secure select separate set shake sharpen shut sift simmer "
    "slice slide slowly smooth soak sort spoon spray spread sprinkle squeeze "
    "stack stand start steam stick stir stop store strain stretch strip "
    "sweep swirl take tap tape tear test thaw thread tie tighten tilt toss "
    "transfer treat trim tuck turn twist type unplug unscrew use vacuum "
    "wait warm wash water wax weigh wet whisk wipe work wrap wring "
    "write".split())
# what may come before the verb of a step
_LEAD_IN = re.compile(
    r"^(?:[-*\u2022]\s*|\(?\d{1,2}[.):]\s*|step \d{1,2}[.:)\-]?\s*|"
    r"(?:first(?:ly)?|second(?:ly)?|third(?:ly)?|next(?: up)?|then|now|"
    r"finally|lastly|afterwards?|after that|also|and|to do this|if so)\b,?\s*|"
    r"(?:once|after|when|while|before|if|using|with|for|in|on)\b[^,]{2,80},\s*|"
    r"(?:you (?:can|should|may|will want to|'ll want to|need to|must)|"
    r"you'll (?:want|need) to|we (?:recommend|suggest)(?: you)?|"
    r"(?:simply|just|gently|carefully|slowly))\s+)", re.I)
_GERUND_LEAD = re.compile(r"^(?:start|begin)(?: off)? by \w+ing\b", re.I)
_SOCIAL = re.compile(
    r"(?:^|\.)(?:facebook\.com|instagram\.com|tiktok\.com|youtube\.com|"
    r"youtu\.be|pinterest\.[a-z.]+|twitter\.com|x\.com|reddit\.com|"
    r"threads\.net|snapchat\.com|vimeo\.com)$")


def is_how_to(question: str) -> bool:
    """True for everyday task questions; programming ones have own answers."""
    return bool(_HOW_TO.match(question)) and not coding.is_coding(question)


def is_social(url: str) -> bool:
    return bool(_SOCIAL.search(urlparse(url).hostname or ""))


def sentences(text: str) -> list[str]:
    """Sentences and list lines, with page boilerplate removed."""
    parts = re.split(r"\s*\u00b7\s+|(?<=[.!?])\s+(?!\d{1,2}[.)]\s)|\n+",
                     text)
    # "1." alone is the number of the line that follows, not a sentence
    return [s for p in parts
            if (s := p.strip()) and not re.fullmatch(r"\(?\d{1,2}[.)]", s)
            and not _BOILERPLATE.search(s)]


def _step(sentence: str) -> str:
    """The sentence as a step (numbering removed), or "" if it is not one."""
    rest = sentence
    while (found := _LEAD_IN.match(rest)) and found.end():
        rest = rest[found.end():]
    word = re.match(r"[A-Za-z]+", rest)
    told = bool(_GERUND_LEAD.match(rest)) or bool(
        word and word[0].lower() in _VERBS)
    if (not told or len(rest.split()) < 3 or rest.endswith("?")
            or re.match(r"(?:keep|bear) in mind\b", rest, re.I)):
        return ""
    return re.sub(r"^(?:[-*\u2022]\s*|\(?\d{1,2}[.):]\s*|"
                  r"step \d{1,2}[.:)\-]?\s*)+", "", sentence, flags=re.I)


def _runs(units: list[str]) -> Iterator[list[str]]:
    """Groups of steps separated by at most two sentences of explanation."""
    run: list[str] = []
    gap = 0
    for unit in units:
        if step := _step(unit):
            run.append(step)
            gap = 0
        elif run:
            gap += 1
            if gap > 2:
                yield run
                run = []
    if run:
        yield run


def procedure(question: str, text: str, limit: int = STEP_CHARS) -> str:
    """The page's steps for the task, numbered and in order, or ""."""
    words = relevance.terms(question)

    def score(run: list[str]) -> int:
        return min(len(run), 6) + 3 * relevance.matched(words, " ".join(run))

    runs = [r for r in _runs(sentences(text))
            if len(r) >= 2 and relevance.matched(words, " ".join(r))]
    if not runs:
        return ""
    run = max(runs, key=score)[:MAX_STEPS]
    cut = [s for s in run if not s.endswith(("...", "\u2026"))]
    if len(cut) < 2:
        return ""
    out = ""
    for number, step in enumerate(cut, 1):
        step = step if step[-1] in ".!" else step.rstrip(":;,") + "."
        line = f"{number}. {step[0].upper()}{step[1:]}"
        if out and len(out) + 1 + len(line) > limit:
            break
        out = f"{out} {line}".strip()
    return out[:limit]


def _ld_steps(node: Any) -> Iterator[str]:
    if isinstance(node, list):
        for item in node:
            yield from _ld_steps(item)
    elif isinstance(node, dict):
        kinds = node.get("@type")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        if "HowToStep" in kinds and isinstance(node.get("text"), str):
            yield node["text"]
            return
        for key in ("@graph", "mainEntity", "step", "steps",
                    "recipeInstructions", "itemListElement"):
            child = node.get(key)
            if key == "recipeInstructions" and isinstance(child, str):
                yield from child.split("\n")
            else:
                yield from _ld_steps(child)


def marked_up_steps(markup: str) -> str:
    """Steps a page declares as schema.org HowTo or Recipe data, one per
    line; "" when it declares fewer than two."""
    steps: list[str] = []
    for block in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)"
                            r"</script>", markup, re.S | re.I):
        try:
            steps = list(_ld_steps(json.loads(block)))
        except (ValueError, RecursionError):  # untrusted and often broken
            continue
        if len(steps) >= 2:
            break
    if len(steps) < 2:
        return ""
    clean = (" ".join(re.sub(r"<[^>]+>", " ", s).split()) for s in steps)
    return "\n".join(f"Step {i}. {s}" for i, s in enumerate(clean, 1) if s)
