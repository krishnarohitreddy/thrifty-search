"""
Intake / extraction layer for web_search — deterministic, no LLM calls.

Three jobs, each driven by the failure recounts of the 125-question live
suite (BUILD-REPORT.md: baseline 40.0%, improved-rules planner 43.2%,
offline LLM-planned 38.4% — planning stopped being the bottleneck):

1. Snippet-as-source + answer-sentence extraction. In the offline-planned
   run, 41 of 77 failures were ON-TOPIC pages whose answer sentence never
   survived extraction, and round 4 of the POC showed target values often
   live in the Bing result SNIPPET while article-text extraction strips
   them. So: every result's snippet is a first-class text source alongside
   the fetched page, and the sentences surfaced as `key_facts` are chosen
   by a transparent scoring rule that prefers the sentence carrying the
   value type the question asks for (number+unit for "how tall/how many",
   a 4-digit year / century for "in what year", a capitalised name span
   for "who/where").

2. Intent-aware domain demotion. Dictionary domains are demoted on
   non-definition questions; known brand/word-sense collision domains are
   demoted when the question's intent doesn't match them (Capital One for
   capital-city questions, Prime Video for prime-minister questions,
   Speedtest for physics questions…). The collision table below is data,
   not scattered ifs. Demotion is a rank adjustment only — demoted
   results stay reachable as snippet-only records and are the first to
   fall off the token budget; nothing is hard-deleted, and definition
   questions can still reach dictionary sources.

3. Authoritative-source preference: a modest rank boost for
   encyclopedic / official domains on fact-shaped questions.
"""

import re
from urllib.parse import urlparse

# ------------------------------------------------------------ question shape ---

_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_UNITS = (r"(?:metres?|meters?|km|kilometres?|kilometers?|cm|mm|miles?|"
          r"feet|foot|ft|inches|inch|kg|grams?|pounds?|lbs?|celsius|"
          r"fahrenheit|kelvin|days?|years?|hours?|minutes?|seconds?|mph|"
          r"km/h|litres?|liters?|percent|%)")
NUMBER_RE = re.compile(_NUMBER)
# the hyphen covers compound adjectives: "632-meter-tall"
NUMBER_UNIT_RE = re.compile(_NUMBER + r"[\s-]*" + _UNITS + r"\b", re.I)
YEAR_RE = re.compile(r"\b(?:1[0-9]{3}|20[0-9]{2})\b")
CENTURY_RE = re.compile(
    r"\b(?:\d{1,2}(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|"
    r"seventh|eighth|ninth|tenth|eleventh|twelfth|thirteenth|fourteenth|"
    r"fifteenth|sixteenth|seventeenth|eighteenth|nineteenth|twentieth|"
    r"twenty-first)\s+century\b", re.I)

_YEAR_Q = re.compile(
    r"\b(?:in what year|what year|in which year|in what century|"
    r"what century|which century|when (?:did|was|were)|what date|"
    r"on what date)\b")
_MEASURE_Q = re.compile(
    r"^how (?:tall|long|heavy|far|deep|wide|old|hot|cold|big|fast|high|"
    r"large|thick|many|much)\b|\bhow (?:many|much)\b|"
    r"\bin (?:metres|meters|feet|foot|inches|kilometres|kilometers|"
    r"miles|celsius|fahrenheit)\b")
_PERSON_Q = re.compile(
    r"^who\b|\bwho (?:wrote|painted|invented|founded|composed|discovered|"
    r"built|created|won|was|is)\b")
_PLACE_Q = re.compile(
    r"^where\b|\bcapital of\b|\blocated in which\b|\bin which country\b")


def question_shape(question: str) -> dict:
    """Classify a question: which value types its answer sentences should
    carry (`wants`), whether it is a definition question (dictionary
    sources stay welcome), and whether it is fact-shaped at all."""
    low = question.strip().lower()
    is_definition = bool(re.search(
        r"\b(?:mean|means|meaning|define|definition)\b", low))
    if not is_definition:
        # "What is photosynthesis?" — a bare concept ask is a definition
        # ask; "What is the capital of France?" is not (it has 'of').
        m = re.match(r"what (?:is|are) (?:a |an |the )?(.+?)\??$", low)
        if m:
            rest = m.group(1)
            if len(rest.split()) <= 2 and not re.search(
                    r"\b(?:of|in|on|for|at)\b", rest):
                is_definition = True
    wants = set()
    if _YEAR_Q.search(low):
        wants.add("year")
    if _MEASURE_Q.search(low):
        wants.add("measure")
    if _PERSON_Q.search(low):
        wants.add("person")
    if _PLACE_Q.search(low):
        wants.add("place")
    # role/incumbent questions ('Who is the Chancellor of Germany?',
    # 'Who is the current Pope?') are answered by the sentence that
    # names the CURRENT holder, not by the office's history — round 2.
    # Phase 3, batch 15: 'Who was the FIRST President of ...?' joins
    # the class — the first holder is named the same way, a few
    # sentences into the office lead (#842 Hyde).
    role = bool(re.search(r"^who\s+(?:is|was)\s+the\b", low)) or \
        bool(re.search(r"^who(?:\s+is|'s)\s+(?:the\b|[\w ]{2,30}'s\b)", low)) or \
        bool(re.search(r"^who\s+was\s+the\s+first\b", low)) or \
        bool(re.search(r"^who\s+(?:leads|runs|heads|chairs)\b", low)) or \
        "current" in low or "incumbent" in low
    # why/how questions are answered by the CAUSAL sentence, which
    # often shares few keywords with the question — round 3.
    causal = bool(re.match(r"\s*(?:why|how)\b", low))
    return {"wants": wants, "is_definition": is_definition,
            "fact": not is_definition, "role": role, "causal": causal}


_INCUMBENT_RE = re.compile(
    r"\b(?:incumbent|current(?:ly)?|took office|assumed office|"
    r"serving since|has served since|since\s+(?:19|20)\d\d)\b", re.I)

# Composition / superlative markers (round 3): 'Which gas makes up
# most of Earth's atmosphere?' is answered by 'By volume, dry air
# contains 78% nitrogen…' — a sentence whose words barely overlap the
# question (the answer word is not IN the question). Composition and
# superlative phrasing is the tell.
_COMPOSITION_RE = re.compile(
    r"\b(?:consists? of|composed of|accounts? for|made up of|makes up|"
    r"most|largest|biggest|highest|main|primarily|mainly)\b", re.I)
_PERCENT_RE = re.compile(r"\d+(?:\.\d+)?\s?%")

_CAUSAL_RE = re.compile(
    r"\b(?:because|due to|caused by|causes?|results? (?:from|in)|"
    r"owing to|as a result|therefore|in order to)\b", re.I)


# ------------------------------------------------------- sentence scoring ---

_STOP = set("what is the a an of in on at to for and or who whom whose when "
            "where why how many much did do does was were are".split())

_JOINERS = {"of", "the", "de", "da", "von", "van", "der", "di", "and",
            "la", "le"}


def _cap_spans(text: str) -> list[str]:
    """Capitalised name spans: runs of Capitalised tokens (lowercase
    joiners like 'of the' allowed inside) with >= 2 capitalised words —
    'George Washington', 'President of the United States'."""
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


def _mid_sentence_cap(sentence: str) -> bool:
    """A capitalised word that is not the sentence's first word
    ('born in Virginia') — weaker name evidence than a full span."""
    toks = sentence.split()
    return any(re.fullmatch(r"[A-Z][a-z]{2,}", t.strip(",;:\"'()") or "")
               for t in toks[1:])


def score_sentence(sentence: str, shape: dict, keywords: set) -> float:
    """Transparent scoring rule: keyword overlap, a small digit bonus,
    and a large bonus for carrying the value type the question asks for."""
    low = sentence.lower()
    score = float(sum(1 for w in keywords if w in low))
    if re.search(r"\d", sentence):
        score += 0.5
    wants = shape.get("wants", set())
    if "measure" in wants:
        if NUMBER_UNIT_RE.search(sentence):
            score += 3.0
        elif NUMBER_RE.search(sentence):
            score += 1.5
    if "year" in wants:
        if YEAR_RE.search(sentence) or CENTURY_RE.search(sentence):
            score += 3.0
    if wants & {"person", "place"}:
        if _cap_spans(sentence):
            score += 2.0
        elif _mid_sentence_cap(sentence):
            score += 1.0
    if shape.get("role") and _INCUMBENT_RE.search(sentence):
        score += 2.5
    if shape.get("fact"):
        if _COMPOSITION_RE.search(sentence):
            score += 1.5
        if _PERCENT_RE.search(sentence):
            score += 1.0
    if shape.get("causal") and _CAUSAL_RE.search(sentence):
        score += 1.5
    return score


def answer_sentences(text: str, question: str, sub_query: str = "",
                     limit: int = 420, max_sentences: int = 2,
                     fallback: bool = True) -> str:
    """Pick the most answer-bearing sentences from `text` (a fetched page,
    a search snippet, or both concatenated) for `question`.

    Returns "" when nothing scores above zero and `fallback` is False
    (used for snippet-only records, whose snippet field already carries
    the text — a key_facts copy would just burn budget)."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    shape = question_shape(question) if question else \
        {"wants": set(), "is_definition": False, "fact": True}
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if len(s) > 15]
    if not sentences:
        return text[:limit] if fallback else ""
    sub_kw = {w.lower() for w in re.findall(r"[A-Za-z]{3,}",
                                            sub_query)} - _STOP
    kw = sub_kw | ({w.lower() for w in re.findall(r"[A-Za-z]{3,}",
                                                  question)} - _STOP)

    def _score(i_s):
        i, s = i_s
        sc = score_sentence(s, shape, kw)
        # this record's own sub-query words count extra (round 3): in
        # a multi-part question, the other half's keywords otherwise
        # let wrong-half sentences take this record's fact slots
        sc += 0.5 * sum(1 for w in sub_kw if w in s.lower())
        # lead prior (round 3): a text's first sentences are its most
        # definitional — true of article leads and of snippets alike
        sc += (0.75 if i == 0 else 0.4 if i == 1 else 0.0)
        return sc

    order = sorted(range(len(sentences)),
                   key=lambda i: _score((i, sentences[i])), reverse=True)
    ranked = [sentences[i] for i in order
              if score_sentence(sentences[i], shape, kw) > 0]
    picked, total = [], 0
    for s in ranked:
        if total + len(s) > limit:
            continue
        picked.append(s)
        total += len(s)
        if len(picked) == max_sentences:
            break
    if picked:
        return " ".join(picked).strip()
    return text[:limit] if fallback else ""


# ------------------------------------------------------------ domain ranking ---

# Dictionary / definition sites: demoted unless the question IS a
# definition question.
DICTIONARY_HOSTS = (
    "merriam-webster.com", "dictionary.com", "thefreedictionary.com",
    "collinsdictionary.com", "oxfordlearnersdictionaries.com",
    "dictionary.cambridge.org", "vocabulary.com", "wordreference.com",
    "en.wiktionary.org", "yourdictionary.com", "definitions.net",
    "lexico.com",
)

# Encyclopedic / official sources: modest boost on fact questions.
AUTHORITATIVE_HOSTS = (
    "wikipedia.org", "britannica.com", "olympics.com", "fifa.com",
    "nobelprize.org",
)
AUTHORITATIVE_SUFFIXES = (".gov", ".int")

# Brand / word-sense collisions, as data. An entry fires when the
# question contains any `demote_if` substring and no `keep_if` substring
# (all matching is on the lowercased question).
COLLISIONS = [
    {"domain": "capitalone.com",
     "demote_if": ["capital city", "capital of", "capital is"],
     "keep_if": ["capital one", "credit card", "bank"]},
    {"domain": "current.com",
     "demote_if": ["current"],
     "keep_if": ["current bank", "current.com"]},
    {"domain": "primevideo.com",
     "demote_if": ["prime minister", "prime number", "prime meridian"],
     "keep_if": ["prime video", "streaming", "movie", "tv show", "watch"]},
    {"domain": "microsoft.com",
     "demote_if": ["surface of", "surface is", "court surface", "tennis",
                   "wimbledon", "playing surface", "surface area",
                   "earth's surface", "surface of the"],
     "keep_if": ["microsoft", "windows", "xbox", "surface pro",
                 "surface laptop", "azure", "office"]},
    {"domain": "speedtest.net",
     "demote_if": ["speed of light", "speed of sound", "speed of the"],
     "keep_if": ["internet speed", "broadband", "wifi", "connection speed",
                 "my internet"]},
    {"domain": "ramtrucks.com",
     "demote_if": ["ram", "memory"],
     "keep_if": ["truck", "pickup", "dodge", "ram 1500", "ram 2500"]},
    {"domain": "fossil.com",
     "demote_if": ["fossil fuel", "fossil record", "oldest fossil",
                   "fossils", "fossil is", "fossil are", "fossil was",
                   "fossil were"],
     "keep_if": ["fossil watch", "fossil brand", "fossil handbag",
                 "fossil store"]},
    {"domain": "java.com",
     "demote_if": ["island", "indonesia", "java sea"],
     "keep_if": ["programming", "download java", "oracle", "software",
                 "developer"]},
    {"domain": "united.com",
     "demote_if": ["united states", "united kingdom", "united nations"],
     "keep_if": ["united airlines", "flight", "airline", "flights"]},
    {"domain": "firsthorizon.com",
     "demote_if": ["first"],
     "keep_if": ["first horizon", "bank"]},
    {"domain": "amazon.com",
     "demote_if": ["rainforest", "amazon river", "prime minister"],
     "keep_if": ["amazon.com", "buy", "price", "order", "prime delivery"]},
    # --- round-1 additions (from the extraction-run failure recount) ---
    {"domain": "fast.com",
     "demote_if": ["speed of light", "speed of sound", "speed of the"],
     "keep_if": ["internet speed", "broadband", "wifi", "connection speed",
                 "my internet"]},
    {"domain": "speed.cloudflare.com",
     "demote_if": ["speed of light", "speed of sound", "speed of the"],
     "keep_if": ["internet speed", "broadband", "wifi", "connection speed",
                 "my internet"]},
    {"domain": "gasbuddy.com",
     "demote_if": ["which gas", "gas do plants", "gas is absorbed",
                   "gas produced", "gas in the air", "gas do we"],
     "keep_if": ["gas prices", "gas station", "cheap gas", "fuel prices"]},
    {"domain": "coolmathgames.com",
     "demote_if": ["hardest", "largest", "biggest", "tallest", "fastest"],
     "keep_if": ["game", "play online"]},
    {"domain": "crazygames.com",
     "demote_if": ["hardest", "largest", "biggest", "tallest", "fastest"],
     "keep_if": ["game", "play online"]},
    {"domain": "shape.com",
     "demote_if": ["shape is", "shape of a", "shape of the"],
     "keep_if": ["fitness", "beauty", "magazine", "workout"]},
    {"domain": "super.com",
     "demote_if": ["super bowl"],
     "keep_if": ["super.com", "hotels", "cash advance"]},
    {"domain": "chiefs.com",
     "demote_if": ["chief executive"],
     "keep_if": ["kansas city", "chiefs football", "nfl", "football"]},
    {"domain": "chief.com",
     "demote_if": ["chief executive"],
     "keep_if": ["networking", "women executives"]},
    {"domain": "oracle.com",
     "demote_if": ["island", "indonesia", "java sea"],
     "keep_if": ["oracle", "database", "java download", "software",
                 "developer"]},
    {"domain": "granny-games.com",
     "demote_if": ["granny smith", "apple"],
     "keep_if": ["granny game", "horror game", "play"]},
    {"domain": "granny.gg",
     "demote_if": ["granny smith", "apple"],
     "keep_if": ["granny game", "horror game", "play"]},
    {"domain": "most.org",
     "demote_if": ["most of the", "most of"],
     "keep_if": ["529", "missouri", "education plan", "museum"]},
    {"domain": "missourimost.org",
     "demote_if": ["most of the", "most of"],
     "keep_if": ["529", "missouri", "education plan"]},
    {"domain": "three.co.uk",
     "demote_if": ["three primary", "three colours", "three colors"],
     "keep_if": ["three mobile", "sim", "phone contract"]},
    {"domain": "1stnb.com",
     "demote_if": ["first"],
     "keep_if": ["first national bank", "bank account", "loans"]},
    {"domain": "fbca.org",
     "demote_if": ["first"],
     "keep_if": ["first baptist", "church", "arlington"]},
    {"domain": "omnicalculator.com",
     "demote_if": ["chancellor of", "chancellor is", "chancellor does"],
     "keep_if": ["calculator", "calculate"]},
    {"domain": "calculator.academy",
     "demote_if": ["chancellor of", "chancellor is", "chancellor does"],
     "keep_if": ["calculator", "calculate"]},
    {"domain": "t.me",
     "demote_if": ["programming language", "created by", "invented"],
     "keep_if": ["telegram"]},
    {"domain": "tourradar.com",
     "demote_if": ["tour de france", "race in which sport"],
     "keep_if": ["book", "tour package", "tickets"]},
    {"domain": "viator.com",
     "demote_if": ["tour de france", "race in which sport"],
     "keep_if": ["book", "tickets", "tours"]},
    {"domain": "baike.baidu.com",
     "demote_if": ["current", "capital of", "capital is"],
     "keep_if": ["baidu"]},
]

DEMOTE_DICTIONARY = -2.0
DEMOTE_COLLISION = -3.0
BOOST_AUTHORITATIVE = 1.0


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _host_match(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def _is_authoritative(host: str) -> bool:
    return _host_match(host, AUTHORITATIVE_HOSTS) or \
        host.endswith(AUTHORITATIVE_SUFFIXES)


def _collision_fires(entry: dict, question_low: str) -> bool:
    if any(k in question_low for k in entry["keep_if"]):
        return False
    return any(d in question_low for d in entry["demote_if"])


DEMOTE_PARTIAL_TITLE = -2.0
BOOST_FULL_TITLE = 1.0


DEMOTE_SHORT_HEADWORD = -2.0


DEMOTE_YEAR_TITLE = -2.0


def incumbent_sentence(text: str) -> str:
    """First sentence in `text` that names a current office holder:
    it matches the incumbent regex AND carries a capitalised name
    span. Phase 3, batch 14: office articles' fetched text often
    starts mid-article (a history chunk, not the lead), so neither
    the lead take nor keyword scoring reaches the name sentence
    (#782 European Council — facts were the 1975–2009 history;
    #783 Interpol — duties, no name). Scanning the whole text for
    the incumbent sentence is the deterministic route; the caller
    (middleware, role questions only) pins it into key_facts."""
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    for s in re.split(r"(?<=[.!?])\s+", text):
        if len(s) > 15 and _INCUMBENT_RE.search(s) and _cap_spans(s):
            return s.strip()
    return ""


def title_adjust(title: str, question: str, shape: dict = None) -> float:
    """Title-vs-entity adjustment (round 1). Bing loves returning the
    generic article for the FIRST word of a multi-word entity — 'Mona'
    (a Welsh village) for 'Mona Lisa', 'Berlin' for 'Berlin Wall',
    'French language' for 'French Revolution'. When the question names
    a multi-word capitalised entity: a title carrying the FULL entity
    is boosted; a title carrying only the entity's first word (and none
    of its distinctive later words) is demoted.

    Round 2 addition: a SHORT single-token headword title ('3', 'CO')
    on a fact question is demoted when that token isn't a word the
    question itself uses — the '3' article for 'three primary colours'
    is a numeral trap, while 'CO' for 'What does CO stand for?' is the
    subject and stays."""
    if not title:
        return 0.0
    head = re.split(r"\s+[-|—–]\s+", title)[0]
    head = re.sub(r"\s*\([^)]*\)\s*$", "", head).strip()
    title_low = title.lower()
    head_words = [w.strip(",;:\"'()[]").lower() for w in head.split()]
    adj = 0.0
    if shape is None:
        shape = question_shape(question)
    q_low = question.lower()
    # Phase 3, batch 13: the capital/capital-punishment collision
    # (#609 Czech, #707 Romania). A capital-CITY question never
    # wants the punishment article; demote it like a collision.
    if ("capital of" in q_low or "capital city" in q_low) and \
            "capital punishment" in title_low:
        adj += DEMOTE_COLLISION
    # Phase 3, batch 13: 'first/earliest' questions pool recent
    # year-articles (#714 '2022 Nobel Prize in Literature',
    # #742 '2025 Nobel Peace Prize') whose subject is the LATEST
    # holder, not the first. Demote year-headed titles.
    if re.search(r"\b(?:first|earliest)\b", q_low) and \
            re.match(r"(?:19|20)\d\d\b", head):
        adj += DEMOTE_YEAR_TITLE
    if shape["fact"] and len(head_words) == 1 and len(head_words[0]) <= 2:
        q_words = {w.strip(",;:\"'()[]?").lower()
                   for w in question.split()}
        if head_words[0] not in q_words:
            adj += DEMOTE_SHORT_HEADWORD
    for span in _cap_spans(question.replace("?", " ")):
        words = [w.lower() for w in span.split()]
        if span.lower() in title_low:
            adj += BOOST_FULL_TITLE
        elif words and words[0] in head_words:
            distinctive = [w for w in words[1:]
                           if w not in _JOINERS]
            if distinctive and not any(w in title_low
                                        for w in distinctive):
                adj += DEMOTE_PARTIAL_TITLE
    return adj


def rank_adjust(url: str, question: str, shape: dict = None,
                title: str = "") -> float:
    """Rank adjustment for one result/record URL given the question's
    intent. Positive = promote, negative = demote (rank below on-topic
    results; never a hard delete)."""
    host = _host(url)
    if not host:
        return 0.0
    if shape is None:
        shape = question_shape(question)
    low = question.lower()
    adj = 0.0
    if not shape["is_definition"]:
        if _host_match(host, DICTIONARY_HOSTS):
            adj += DEMOTE_DICTIONARY
        if _is_authoritative(host):
            adj += BOOST_AUTHORITATIVE
    adj += title_adjust(title, question, shape)
    for entry in COLLISIONS:
        if _host_match(host, (entry["domain"],)) and \
                _collision_fires(entry, low):
            adj += DEMOTE_COLLISION
    return adj
