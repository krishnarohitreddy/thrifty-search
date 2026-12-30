"""
Query planner for web_search — Layer 1 of the architecture.

plan(question) -> {
    "sub_queries": [str, ...],        # 1-4 search phrases, never single-word
    "intents":     [str, ...] | None, # optional per-sub-query intent notes
    "mode":        "llm" | "rules" | "file",  # mode that actually served
    "requested_mode": "llm" | "rules" | "auto",
    "planner_ms":  float,
    "model":       str | None,        # LLM model, when LLM mode served
    "fallback":    bool,              # True when LLM was wanted but rules served
    "error":       str | None,        # why LLM mode did not serve, if it didn't
}

Modes (env LLM_PLANNER_MODE, default "auto"):
  llm   — always try the LLM; fall back to rules on ANY failure.
  rules — deterministic rule planner only.
  auto  — LLM when an API key is configured, else rules.
  file  — read pre-generated plans from a JSON file (offline-planned
          benchmark mode: plans written ahead of time by a model, read
          from LLM_PLANNER_PLANS_FILE or tests/offline_plans.json).
          Falls back to rules for questions with no stored plan.

LLM configuration is via env vars ONLY:
  LLM_PLANNER_API_KEY   (falls back to OPENAI_API_KEY)
  LLM_PLANNER_BASE_URL  (OpenAI-compatible base; default
                         https://api.openai.com/v1, OPENAI_BASE_URL honoured)
  LLM_PLANNER_MODEL     (default gpt-4o-mini — the cheapest sensible
                         general model on the default endpoint)

The rule planner is the improved deterministic fallback. It fixes the
three flaws the 125-question live run exposed in the POC planner:
  1. NO single-word sub-queries ever (the old keyword variant collapsed
     "In what year did the Berlin Wall fall?" to "year" and Bing served
     a dictionary/Wikipedia article about the word).
  2. The entity + asked-attribute phrase stays together: scaffolding
     ("what is the", "in what year did", "how tall is") is stripped
     from the edges only, never the middle.
  3. Comparisons emit one sub-query per side with the compared
     attribute attached ("Burj Khalifa height", "Shanghai Tower height").
  4. Multi-part questions carry the main entity into every part. The
     old code stripped the second part's scaffolding and left a pronoun
     fragment ("it painted", "he born") that searches for nothing; now
     the entity named in the first part replaces the pronoun and the
     asked attribute noun (century, state, country…) is kept.
It is still rules — it cannot truly disambiguate word senses; it just
keeps the sense-bearing phrase intact so the search engine can.
"""

import json
import os
import re
import time

# httpx chokes on bracketed IPv6 entries ([::1]) in a no_proxy env
# var (same workaround as middleware.py — planner may be imported first).
for _k in ("no_proxy", "NO_PROXY"):
    if _k in os.environ:
        os.environ[_k] = os.environ[_k].replace("[", "").replace("]", "")

import httpx

from . import coding as _coding
from . import config as _config
from . import relevance

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
LLM_TIMEOUT_S = 20.0
MAX_SUBS = 4

# ------------------------------------------------------------ rule planner ---

# Leading question scaffolding, longest/most-specific first. Applied
# repeatedly (max 3 passes) so "In what year did ..." and "How tall is ..."
# both reduce to the entity+attribute phrase.
_SCAFFOLD_RES = [re.compile(p, re.I) for p in (
    r"^how\s+much\s+(?:does|do|is|are)\s+(?:a\s+|an\s+|the\s+)?",
    # "How do I ..." must lose the pronoun too, or "I undo ..." is searched
    r"^how\s+(?:do|can|could|should|would)\s+(?:i|you|we)\s+",
    r"^how\s+to\s+",
    r"^in\s+what\s+\w+\s+(?:did|was|were|is|are|does|do)\s+",
    r"^in\s+which\s+\w+\s+(?:did|was|were|is|are|does|do)\s+",
    r"^what\s+(?:year|date|century)\s+(?:did|was|were|is)\s+",
    r"^what\s+is\s+the\s+",
    r"^what\s+is\s+(?:a|an)\s+",
    r"^what\s+is\s+",
    r"^what\s+are\s+the\s+",
    r"^what\s+are\s+",
    r"^how\s+(?:many|much)\s+",
    r"^what's\s+(?:the\s+)?",
    r"^what\s+(?:does|do|did)\s+",
    r"^who\s+(?:is|was|were|are)\s+(?:the\s+)?",
    r"^who\s+",
    r"^how\s+\w+\s+(?:is|are|was|were|does|do|did)\s+",
    r"^how\s+(?:does|do|did|is|are|was|were)\s+",
    r"^why\s+(?:does|do|did|is|are|was|were)\s+",
    r"^why\s+",
    r"^when\s+(?:did|was|were|is|does)\s+",
    r"^where\s+(?:is|are|does|did|was|were)\s+",
    r"^which\s+",
    r"^on\s+(?:what|which)\s+\w+\s+(?:is|are|was|were)\s+",
    r"^what\s+(?:unit|colour|color|shape|gas|element|organ|force|language|"
    r"currency)\s+(?:is|are)\s+(?:used\s+to\s+measure\s+|used\s+for\s+)?",
    r"^name\s+(?:the\s+)?",
    r"^please\s+",
    r"^the\s+",
)]

_COMPARATIVE_ATTR = {
    "taller": "height", "higher": "height", "longer": "length",
    "bigger": "size", "larger": "size", "heavier": "weight",
    "faster": "speed", "slower": "speed", "hotter": "temperature",
    "colder": "temperature", "older": "founded", "younger": "founded",
    "deeper": "depth", "wider": "width", "stronger": "strength",
    "brighter": "brightness", "closer": "distance", "farther": "distance",
    "richer": "wealth", "poorer": "wealth", "denser": "density",
}


def _strip_scaffolding(text: str) -> str:
    """Remove leading question scaffolding, keeping the entity+attribute
    phrase in the middle intact."""
    t = text.strip().rstrip("?").strip()
    for _ in range(3):
        for rx in _SCAFFOLD_RES:
            m = rx.match(t)
            if m:
                t = t[m.end():].lstrip()
                break
        else:
            break
    return t.strip().rstrip("?").strip()


def _words(s: str) -> int:
    return len(s.split())


def _comparison(question: str):
    """Return (side_a, side_b, attribute) if the question compares two
    things, else None."""
    q = question.strip().rstrip("?")
    m = re.search(r"(.+?)\s+(?:vs\.?|versus)\s+(.+)$", q, re.I)
    if m:
        return m.group(1).strip(), m.group(2).strip(), ""
    m = re.search(r"(?:compare|difference\s+between)\s+(.+?)\s+and\s+(.+)$",
                  q, re.I)
    if m:
        return m.group(1).strip(), m.group(2).strip(), ""
    # "Is the Pacific or the Atlantic deeper?" — the comparative names
    # what to look up for each side
    m = re.match(r"(?:is|are|was)\s+(?:the\s+)?(.+?)\s+or\s+(?:the\s+)?"
                 r"(.+?)\s+(\w+er)\b", q, re.I)
    if m and m.group(3).lower() in _COMPARATIVE_ATTR:
        return (m.group(1).strip(), m.group(2).strip(),
                _COMPARATIVE_ATTR[m.group(3).lower()])
    # "Which <...> , X or Y?" — sides after the comma, attribute in the head
    m = re.search(r",\s*(?:the\s+|a\s+|an\s+)?(.+?)\s+or\s+"
                  r"(?:the\s+|a\s+|an\s+)?(.+)$", q, re.I)
    if m and q.lower().startswith("which"):
        head, a, b = q[:m.start()], m.group(1).strip(), m.group(2).strip()
        attr = ""
        mm = re.search(r"\bmore\s+(\w+)", head, re.I)
        if mm:
            attr = mm.group(1).lower()
        elif "land area" in head.lower():
            attr = "land area"
        else:
            for w in re.findall(r"[A-Za-z]+", head.lower()):
                if w in _COMPARATIVE_ATTR:
                    attr = _COMPARATIVE_ATTR[w]
                    break
        if not attr:
            # category noun: "Which planet is ..." -> "planet"
            cm = re.match(r"which\s+(\w+)\s+is\b", head, re.I)
            if cm:
                attr = cm.group(1).lower()
        return a, b, attr
    return None


def _name_first(sub: str) -> str:
    """"designed the Sydney Opera House" -> "Sydney Opera House designed":
    a leading creation verb fills the pool with thesaurus pages."""
    verb, _, rest = sub.partition(" ")
    rest = re.sub(r"^(?:the|a|an)\s+", "", rest)
    if verb.lower() in _CREATOR_ROLES and rest[:1].isupper():
        return f"{rest} {verb}"
    return sub


def _clean_subs(subs: list[str], question: str) -> list[str]:
    """Enforce the invariants: no single-word sub-query, no duplicates,
    at most MAX_SUBS, never empty."""
    out, seen = [], set()
    for s in subs:
        s = _name_first(re.sub(r"\s+", " ", str(s)).strip().rstrip("?"))
        if not s or _words(s) < 2:
            continue
        if s.lower() in seen:
            continue
        seen.add(s.lower())
        out.append(s)
    if not out:
        out = [question.strip().rstrip("?")]
    return out[:MAX_SUBS]


_HOW_ATTR = {
    "tall": "height", "high": "height", "long": "length", "deep": "depth",
    "wide": "width", "far": "distance", "old": "age", "hot": "temperature",
    "cold": "temperature", "big": "size", "fast": "speed", "heavy": "weight",
}

# ------------------------------------------------------- multi-part parts ---

_JOINERS = {"of", "the", "de", "da", "von", "van", "der", "di", "and",
            "la", "le"}
_PRONOUNS = {"it", "its", "he", "she", "they", "him", "her", "his",
             "hers", "them", "there", "this", "that"}
_PART_ATTR_NOUNS = ("year", "century", "date", "state", "country",
                    "continent", "direction", "language", "colour",
                    "color", "city", "unit")

# Creation verb -> the noun naming its creator, for the phase-3
# creator sub-query ('The Hobbit' + wrote -> 'The Hobbit author').
_CREATOR_ROLES = {"wrote": "author", "written": "author",
                  "composed": "composer", "painted": "painter",
                  "invented": "inventor", "discovered": "discoverer",
                  "founded": "founder", "designed": "designer",
                  "directed": "director", "sculpted": "sculptor"}


def _cap_spans(text: str) -> list[str]:
    """Capitalised name spans: runs of Capitalised tokens (lowercase
    joiners like 'of the' allowed inside) with >= 2 capitalised words."""
    spans, cur, caps = [], [], 0
    for tok in text.split():
        w = tok.strip(",;:\"'()[]")
        if re.fullmatch(r"[A-Z][a-z]+", w or ""):
            cur.append(w)
            caps += 1
        elif w.lower() in _JOINERS and cur:
            cur.append(w)
        else:
            if caps >= 2:
                spans.append(cur)
            cur, caps = [], 0
    if caps >= 2:
        spans.append(cur)
    out = []
    for s in spans:
        while s and s[-1].lower() in _JOINERS:
            s.pop()
        if sum(1 for w in s if w[0].isupper()) >= 2:
            out.append(" ".join(s))
    return out


def _entity_from(part_raw: str, fallback: str) -> str:
    """The main entity named in a question part: the longest capitalised
    span ('Mona Lisa', 'President of the United States'), else the last
    lone capitalised word ('Japan', 'Sun'), else the part's stripped
    core phrase ('largest mammal in the world')."""
    text = part_raw.strip().rstrip("?")
    words = text.split()
    if len(words) > 1:
        text = " ".join(words[1:])   # drop the sentence-initial word
    spans = _cap_spans(text)
    if spans:
        return max(spans, key=len)
    singles = re.findall(r"[A-Z][a-z]+", text)
    if singles:
        return singles[-1]
    return fallback


def _part_attribute(part: str) -> str:
    """The attribute noun a part asks for ('in what century' -> century),
    which scaffolding-stripping would otherwise eat."""
    m = re.search(r"\b(?:what|which)\s+(" +
                  "|".join(_PART_ATTR_NOUNS) + r")\b", part, re.I)
    return m.group(1).lower() if m else ""


def _part_sub(part: str, entity: str) -> str:
    """Sub-query for one part of a multi-part question: strip the
    scaffolding, drop standalone pronouns, put the main entity in front,
    and re-attach the asked attribute noun. 'in what century was it
    painted' + entity 'Mona Lisa' -> 'Mona Lisa painted century' —
    never the old pronoun fragment 'it painted'."""
    core = _strip_scaffolding(part)
    attr = _part_attribute(part)
    toks = [t for t in core.split()
            if t.strip(",;.") and t.strip(",;.").lower() not in _PRONOUNS]
    core = " ".join(toks).strip(" ,;.")
    # "how tall is it" strips to nothing: keep what was measured
    measure = re.search(r"\bhow (\w+) (?:is|are|was|were)\b", part, re.I)
    if measure and measure.group(1).lower() in _HOW_ATTR:
        attr = attr or _HOW_ATTR[measure.group(1).lower()]
    if entity and entity.lower() not in core.lower():
        core = f"{entity} {core}".strip()
    if attr and attr not in core.lower():
        core = f"{core} {attr}".strip()
    return core


# "as of now" wording: it says nothing about the subject, and the engine
# happily matches "right" or "now" instead of it
_NOW_PHRASES = re.compile(
    r"\s+\b(?:right now|these days|at the moment|as of (?:now|today)|"
    r"currently|nowadays|now)\b", re.I)
# verbs and fillers that describe the asking, not the thing asked about
_ASK_WORDS = frozenset(
    "call called happen happens make makes made get gets mean means work "
    "works current difference between vs versus".split())


def keyword_sub(question: str) -> str:
    """The content words alone, led by the name being asked about.

    The scraped engine leans on the first words of a query, so a whole
    question ("Why does ...", "What do you call ...") returns dictionary
    and brand pages where the bare keywords return the right article.
    """
    text = re.sub(r"['\u2019]s\b", "", _NOW_PHRASES.sub("", question))
    tokens = (t.strip(".'-/") for t in re.findall(r"[\w+#./'-]+", text))
    words = [t for t in tokens
             if t and relevance.terms(t) and t.lower() not in _ASK_WORDS]
    # "<attribute> of/in/for <Name>" -> the name goes first
    m = re.search(r"\b(?:of|in|for)\s+(?:the\s+)?"
                  r"((?:[A-Z][\w-]*)(?:\s+[A-Z][\w-]*)*)", text)
    if m:
        name = [w for w in m.group(1).split() if w in words]
        words = name + [w for w in words if w not in name]
    return " ".join(words)


# openings and words that make a question a poor search query as typed
_WORDY = re.compile(
    r"\bcalled\??$|^(?:what (?:was|were)|what \w+ (?:has|have)|why|which|what do(?:es)?|how do(?:es)?|how can|who (?!is\b|was\b|are\b))\b|"
    r"\b(?:i|you|your|we|my)\b|(?<!what)(?<!who)(?<!how)['\u2019]s\b", re.I)


def _is_wordy(question: str) -> bool:
    return bool(_WORDY.search(question))


def rescue_query(question: str) -> str:
    """The keywords in another order, for when the engine answered only
    the first word: names lead, otherwise the last word (usually the
    subject, as in "a group of flamingos") does."""
    words = keyword_sub(question).split()
    names = [w for w in words if w[:1].isupper()]
    ordered = names + [w for w in words if w not in names]
    if not names or ordered == words:
        ordered = words[::-1]
    return " ".join(ordered)


def plan_rules(question: str) -> list[str]:
    """Improved deterministic planner (fallback / baseline mode)."""
    q = _NOW_PHRASES.sub("", question.strip().rstrip("?")).strip()
    # "Who's the mayor" otherwise searches for the World Health Organization
    q = re.sub(r"\b(who|what|where)['\u2019]s\b", r"\1 is", q, flags=re.I)
    comp = _comparison(q)
    if comp and _coding._TECH.search(q):
        # "git merge facts" finds nothing about merging; keep both sides
        a, b = comp[0], re.split(r"[:,;]", comp[1])[0]
        pair = f"{re.sub(r'^(?:compare|what is the )', '', a, flags=re.I)} vs {b}"
        return _clean_subs([pair, f"{pair} difference"], q)
    if comp:
        a, b, attr = comp
        suffix = f" {attr}" if attr else " facts"
        return _clean_subs([f"{a}{suffix}", f"{b}{suffix}", q], q)

    if _coding.is_coding(q):
        words = _coding.keyword_query(q)
        # short form first: long queries degrade on the scraped engine
        return _clean_subs([" ".join(words.split()[:4]), words], q)

    core = _strip_scaffolding(q)
    # The engine leans on the first word, so lead with the name: "current
    # prime minister of Japan" finds pages about "current".
    lead = None
    role = re.search(r"\b(?:current|latest)\s+(.+?)\s+of\s+(?:the\s+)?"
                     r"([A-Z][\w.]*(?:\s+[A-Z][\w.]*)*)$", core)
    history = re.match(r"(?:the\s+)?history\s+of\s+(?:the\s+)?(.+)$", core,
                       re.I)
    price = re.match(r"how\s+much\s+(?:does|do|is|are)\s+(?:a|an|the)?\b", q,
                     re.I)
    priced = re.match(r"what\s+is\s+the\s+(?:\w+ly\s+|annual\s+)?(?:price|cost)\s+"
                      r"of\s+(?:a\s+|an\s+|the\s+)?(.+)$", q, re.I)
    office = role or re.match(
        r"who\s+(?:is|'s)\s+the\s+(.+?)\s+of\s+(?:the\s+)?"
        r"([A-Z][\w.]*(?:\s+[A-Z][\w.]*)*)$", q, re.I)
    # "Who is Ireland's head of state?" names the office the other way round
    owned = re.match(r"who\s+is\s+([A-Z][\w.]*(?:\s+[A-Z][\w.]*)*)['\u2019]s\s+"
                     r"([a-z][\w ]+?)$", q, re.I)
    if owned and owned.group(1)[0].isupper():
        lead = f"{owned.group(1)} {owned.group(2)}"
        core = f"{owned.group(2)} of {owned.group(1)}"
    elif office and office.group(2)[0].isupper():
        lead = f"{office.group(2)} {office.group(1)}"
        core = f"{office.group(1)} of {office.group(2)}"
    elif history:
        lead = core = f"{history.group(1)} history"
    elif priced:
        lead = core = f"{priced.group(1)} price"
    elif price:
        lead = core = (re.sub(r"\s+cost$", " price", core)
                       if re.search(r"\s+cost$", core) else f"{core} price")
    # "How tall is X?" strips to "X" — put the measured attribute back.
    hm = re.match(r"how\s+(\w+)\s+(?:is|are)\b", q, re.I)
    if hm and hm.group(1).lower() in _HOW_ATTR:
        attr = _HOW_ATTR[hm.group(1).lower()]
        if attr not in core.lower():
            core = f"{core} {attr}"
    subs = [lead] if lead and lead != core else []
    # A measured attribute of a named thing: its own article answers it, and
    # "Shanghai Tower" finds that page where longer phrasings do not.
    if hm and hm.group(1).lower() in _HOW_ATTR:
        spans = _cap_spans(q.split(" ", 1)[-1])
        if spans:
            subs.append(max(spans, key=len))
    if _words(core) >= 2:
        subs.append(core)
    elif core:
        # single-word core (typically a definition ask: "photosynthesis")
        subs.append(f"{core} definition"
                    if q.lower().startswith("what is") else f"{core} facts")

    # Phase 3, batch 10: 'Which element has the chemical symbol Ni
    # and what is its atomic number?' — the natural-language subs
    # fill the pool with generic articles ('Chemical symbol',
    # 'Chemical element', list pages) and the element's own article
    # never enters (#509 Hg, #554 Ni, #564 P). A symbol-first sub
    # gives that article a direct route in.
    sm = re.search(r"chemical symbol\s+([A-Z][a-z]?)\b", q)
    if sm:
        subs.append(f"{sm.group(1)} chemical element")

    # Phase 3, batch 12: 'What kind of animal is a mountain lion?'
    # matches no scaffolding pattern, so the plan collapses to the
    # raw question alone (core == question, rider deduped away) —
    # and the raw question is a poor search query: batch 12's
    # traps went 0/4 on entertainment-noise pools while the
    # entity's own article ('Cougar', 'Firefly') never entered.
    # Emit the bare entity as a sub for this shape.
    km = re.match(r"what kind of (?:animal|creature|plant|bird|"
                  r"fish|insect|tree|flower) is an?\s+(.+?)\s*$",
                  q, re.I)
    if km:
        ent = km.group(1).strip()
        subs.append(ent if _words(ent) >= 2 else f"{ent} animal")

    # Phase 3, batch 14: the nickname form of the same shape —
    # 'A water bear is the nickname of which microscopic animal?'
    # (#798: the pool was jellyfish/Everglades noise and the
    # Tardigrade article never entered). Emit the nickname entity
    # itself as a sub, same rule as above.
    nm = re.match(r"an?\s+(.+?)\s+is the nickname of\b", q, re.I)
    if nm:
        ent = nm.group(1).strip()
        subs.append(ent if _words(ent) >= 2 else f"{ent} animal")

    # Phase 3, batch 16: the inverted form of the trap shape —
    # 'A prairie dog is not really a dog; what kind of animal is
    # it?' (#895, #898 peanut; batch 14's #796 Dutch oven). The
    # entity leads the question instead of ending it, so neither
    # pattern above fires and the pool fills with noise for the
    # category word (dog -> children's TV). Emit the entity as a
    # sub, same rule as above.
    inv = re.match(r"(?:an?|the)\s+(.+?)\s+(?:is|was) not (?:"
                   r"really|actually|a\s+true|a\s+real)\b", q, re.I)
    if inv:
        ent = inv.group(1).strip()
        subs.append(ent if _words(ent) >= 2 else f"{ent} animal")

    # multi-part: "... and <second ask>" — one sub-query per part; the
    # later parts inherit the main entity from the first part (see
    # _part_sub); the full question rides along.
    parts = re.split(r"\s+and\s+(?=(?:what|who|in|into|on|which|how|where|when)\b)",
                     q, flags=re.I)
    multi_part = len(parts) >= 2 and len(q) > 45
    if multi_part:
        entity = _entity_from(parts[0], _strip_scaffolding(parts[0]))
        # Phase 3, batch 9: part 0 gets a dedicated sub too. It used
        # to ride only inside the whole-question core above, whose
        # result pool the more distinctive second half dominates —
        # capital + currency/language questions lost the capital half
        # entirely (#502/#507/#513: no country article in the records
        # at all, because no sub ever asked for the capital alone).
        p0 = _part_sub(parts[0], entity)
        if _words(p0) >= 2:
            subs.append(p0)
        for p in parts[1:3]:
            ps = _part_sub(p, entity)
            if _words(ps) >= 2:
                subs.append(ps)
        # Creator sub: when part 0 names a creation verb and a later
        # part asks for the creator's own attribute (born /
        # nationality), the answer lives in the creator's biography
        # article, which work-focused subs never surface (#504: the
        # Hobbit subs returned only work/film pages; the Tolkien
        # article — and with it 'South Africa' — never entered).
        # Guard (batch 10): only when the entity is a genuine
        # capitalised span — when _entity_from fell back to the
        # stripped core, '<core> discoverer' is gibberish (#561).
        verb = re.search(
            r"\b(wrote|written|composed|painted|invented|discovered|"
            r"founded|designed|directed|sculpted)\b", parts[0], re.I)
        if verb and entity and entity != _strip_scaffolding(parts[0]) \
                and re.search(r"\b(born|nationality)\b",
                              " ".join(parts[1:]), re.I):
            role = _CREATOR_ROLES.get(verb.group(1).lower(), "creator")
            subs.append(f"{entity} {role}")
    # Phase 3, batch 11: incumbent sub for role questions. 'Who is
    # the Archbishop of Canterbury?' plans to the office alone, and
    # the office article often carries the holder's name only in
    # its infobox (stripped by page extraction) or deep in its
    # lead — batch 11 lost #632/#634/#635 with the office article
    # IN the records and the name nowhere in the surviving text.
    # An '<office> incumbent' sub gives the holder's own biography
    # article a route into the pool.
    if (owned or re.match(r"who\s+is\s+the\s+", q, re.I)) and _words(core) >= 2:
        subs.append(f"{core} incumbent")
    # The raw question rides along, except "how do X ..." and "... current X":
    # the engine matches their first word only and fills the pool with junk.
    # "How much ..." is the same: it returns dictionary pages for "much".
    rider = not (lead or price or re.match(
        r"how\s+(?:do|does|did|can|to|should|would)\b", q, re.I))
    keywords = keyword_sub(q)
    if not price and not owned and _is_wordy(q) and _words(keywords) >= 2:
        # keywords replace the raw question, and lead a single question;
        # a multi-part one keeps its per-part subs in front
        if multi_part:
            subs.append(keywords)
        else:
            subs.insert(0, keywords)
    elif rider:
        subs.append(q)
    return _clean_subs(subs, q)


# ------------------------------------------------------------- LLM planner ---

_SYSTEM_PROMPT = """\
You are the query planner for a web search engine. Given a user question,
write 2 to 4 search-engine sub-queries that together will find the answer.

Rules:
- Keep the entity and the asked attribute together as a phrase in each
  sub-query (e.g. "Shanghai Tower height metres", "Berlin Wall fall year").
- NEVER emit a single-word sub-query, and never a bare question word
  (year, first, tall, current) on its own.
- Disambiguate word senses with context words: "capital city of France"
  not "capital"; "electric current unit" not "current"; "tennis surface
  Wimbledon grass" not "surface".
- For comparisons, emit one sub-query per side with the compared
  attribute attached (e.g. "Burj Khalifa height", "Shanghai Tower height").
- For multi-part questions, emit one sub-query per part.
- Do NOT answer the question. Output ONLY a JSON object:
  {"sub_queries": ["...", "..."], "intents": ["...", "..."]}
  with one short intent note per sub-query, in the same order."""


def _parse_llm_content(content: str) -> tuple[list[str], list[str] | None]:
    """Defensive parse of the model's reply: strict JSON first, then a
    JSON object/array embedded in prose/code fences, then plain lines."""
    text = content.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    data = None
    try:
        data = json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, re.S) or re.search(r"\[.*\]", text, re.S)
        if m:
            try:
                data = json.loads(m.group(0))
            except Exception:
                data = None
    subs, intents = [], None
    if isinstance(data, dict) and isinstance(data.get("sub_queries"), list):
        subs = [str(s) for s in data["sub_queries"]]
        if isinstance(data.get("intents"), list):
            intents = [str(i) for i in data["intents"]]
    elif isinstance(data, list):
        subs = [str(s) for s in data]
    if not subs:
        # plain-text fallback: one sub-query per non-empty line — but a
        # single prose sentence (a refusal, an explanation) is not a plan
        lines = []
        for line in text.splitlines():
            line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
            line = line.strip('"').strip()
            if line and not line.startswith("{"):
                lines.append(line)
        if len(lines) == 1 and (lines[0].endswith(".") or
                                _words(lines[0]) > 8):
            lines = []
        subs = lines
    subs = [s for s in subs if _words(re.sub(r"\s+", " ", s).strip()) >= 2]
    if not subs:
        raise ValueError("no usable sub-queries in LLM response")
    subs = subs[:MAX_SUBS]
    if intents is not None:
        intents = (intents + [None] * len(subs))[:len(subs)]
        intents = [i if i else None for i in intents]
        if all(i is None for i in intents):
            intents = None
    return subs, intents


def _llm_config() -> tuple[str | None, str, str]:
    key = os.environ.get("LLM_PLANNER_API_KEY") or \
        os.environ.get("OPENAI_API_KEY")
    base = (os.environ.get("LLM_PLANNER_BASE_URL") or
            os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL)
    model = os.environ.get("LLM_PLANNER_MODEL") or DEFAULT_MODEL
    return key, base.rstrip("/"), model


def plan_llm(question: str) -> tuple[list[str], list[str] | None, str]:
    """Call the configured OpenAI-compatible endpoint. Returns
    (sub_queries, intents, model). Raises on ANY failure — the caller
    falls back to rules."""
    key, base, model = _llm_config()
    if not key:
        raise RuntimeError("no LLM planner API key configured "
                           "(LLM_PLANNER_API_KEY / OPENAI_API_KEY unset)")
    r = httpx.post(f"{base}/chat/completions",
                   headers={"Authorization": f"Bearer {key}",
                            "Content-Type": "application/json"},
                   json={"model": model, "temperature": 0,
                         "max_tokens": 400,
                         "messages": [
                             {"role": "system", "content": _SYSTEM_PROMPT},
                             {"role": "user", "content": question}]},
                   timeout=LLM_TIMEOUT_S)
    r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"]
    subs, intents = _parse_llm_content(content)
    return subs, intents, model


# ------------------------------------------------------------ file planner ---

def _plans_file_path():
    from pathlib import Path
    env = os.environ.get("LLM_PLANNER_PLANS_FILE")
    if env:
        return Path(env)
    # default: <app root>/tests/offline_plans.json
    return Path(__file__).resolve().parents[2] / "tests" / "offline_plans.json"


def plan_file(question: str) -> tuple[list[str], list[str] | None]:
    """Look up a pre-generated plan (offline-planned benchmark mode).
    Raises on any failure — the caller falls back to rules."""
    path = _plans_file_path()
    data = json.loads(path.read_text())
    entry = data.get(question)
    if entry is None:
        raise KeyError(f"no stored plan for question in {path.name}")
    if isinstance(entry, list):
        raw_subs, intents = entry, None
    else:
        raw_subs, intents = entry.get("sub_queries"), entry.get("intents")
    subs = [re.sub(r"\s+", " ", str(s)).strip()
            for s in (raw_subs or [])]
    subs = [s for s in subs if _words(s) >= 2][:MAX_SUBS]
    if not subs:
        raise ValueError(f"stored plan for question has no usable "
                         f"sub-queries in {path.name}")
    if intents is not None:
        intents = ([str(i) for i in intents] + [None] * len(subs))[:len(subs)]
        if all(i is None for i in intents):
            intents = None
    return subs, intents


# -------------------------------------------------------------- dispatcher ---

def _with_rider(subs: list[str], question: str) -> list[str]:
    """Append the full question as a rider sub-query to LLM/file plans
    (round 1). The rule planner always rides the full question along —
    it rescues questions whose stripped cores go sideways — but model
    plans (median 2 subs) didn't, and the live Claude run lost several
    questions the rules rider had rescued. Zero model cost: the rider
    is added locally, after the plan is generated. Only when there is
    room (MAX_SUBS) and the question isn't already a sub-query."""
    q = question.strip().rstrip("?")
    if len(subs) < MAX_SUBS and \
            q.lower() not in {s.lower() for s in subs}:
        return subs + [q]
    return subs


def plan(question: str) -> dict:
    """Plan sub-queries for a question, honouring LLM_PLANNER_MODE.
    Falls back to the rule planner on any LLM failure and says so."""
    # env wins; the config file's [planner] mode is the layer below
    # it; "auto" is the built-in default (config.py defaults agree).
    requested = (os.environ.get("LLM_PLANNER_MODE")
                 or _config.planner_mode() or "auto").lower()
    if requested not in ("llm", "rules", "auto", "file"):
        requested = "auto"
    t0 = time.perf_counter()
    if requested == "file":
        try:
            subs, intents = plan_file(question)
            subs = _with_rider(subs, question)
            return {"sub_queries": subs, "intents": intents,
                    "mode": "file", "requested_mode": requested,
                    "planner_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "model": "offline-plans (pre-generated)",
                    "fallback": False, "error": None}
        except Exception as e:
            err = f"{type(e).__name__}: {e}"[:200]
            return {"sub_queries": plan_rules(question), "intents": None,
                    "mode": "rules", "requested_mode": requested,
                    "planner_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "model": None, "fallback": True, "error": err}
    want_llm = requested == "llm" or (
        requested == "auto" and bool(_llm_config()[0]))
    if want_llm:
        try:
            subs, intents, model = plan_llm(question)
            subs = _with_rider(subs, question)
            return {"sub_queries": subs, "intents": intents,
                    "mode": "llm", "requested_mode": requested,
                    "planner_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "model": model, "fallback": False, "error": None}
        except Exception as e:
            err = f"{type(e).__name__}: {e}"[:200]
            return {"sub_queries": plan_rules(question), "intents": None,
                    "mode": "rules", "requested_mode": requested,
                    "planner_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "model": None, "fallback": True, "error": err}
    return {"sub_queries": plan_rules(question), "intents": None,
            "mode": "rules", "requested_mode": requested,
            "planner_ms": round((time.perf_counter() - t0) * 1000, 1),
            "model": None, "fallback": False, "error": None}
