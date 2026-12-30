"""
What kind of thing a web_search question asks for, by rule.

Each pattern must account for the question's shape, not just contain a
keyword: "how does the stock market work" is not a quote and "how to write a
research paper" is not a paper search.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from . import live
from . import relevance


@dataclass(frozen=True)
class Intent:
    kind: str
    subject: str = ""
    place: str = ""
    ecosystem: str = ""
    # False when only the name says it is a package
    hinted: bool = True


# kinds for which encyclopedia text answers the wrong question
_NO_WIKI = frozenset("local travel quote sports jobs academic package crypto "
                     "video news yearly practical".split())

_NOT_A_NAME = frozenset(
    "how does do did what why when who is are was the a an affects affect "
    "history market markets good buy sell work works mean means of in on "
    "explain calculate".split())


# ----------------------------------------------------------------- package ---

_ECOSYSTEMS = {"npm": "npm", "node": "npm", "nodejs": "npm", "yarn": "npm",
               "javascript": "npm", "js": "npm", "pypi": "pypi", "pip": "pypi",
               "python": "pypi"}
_PACKAGE_FILLER = frozenset(
    "what is the latest current newest stable version release of for number "
    "package library module on in".split())


# applications and systems whose names client libraries also carry
_SOFTWARE = frozenset(
    "ios ipados android windows macos linux chrome firefox safari edge docker "
    "git excel word office outlook teams zoom slack discord whatsapp telegram "
    "minecraft fortnite roblox vscode xcode java swift kotlin terraform kafka "
    "spark redis nginx apache postgres mongodb elasticsearch ollama gpt chatgpt "
    "claude gemini llama cuda blender photoshop unity unreal steam iphone ipad "
    "pip npm conda brew cmake gcc llvm openssl curl vim emacs tmux".split())
_UNHINTED = tuple(re.compile(p) for p in (
    r"^(?:what is )?(?:the )?(?:latest|current|newest)(?: stable)? "
    r"(?:version|release) of (?P<name>\S+)$",
    r"^(?:what is )?(?:the )?(?:latest|current|newest)(?: stable)? "
    r"(?P<name>\S+) (?:version|release)$",
    r"^(?P<name>\S+) (?:latest|current|newest)(?: stable)? (?:version|release)$",
))
_NAME = r"(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*"


def _unhinted_package(text: str) -> Intent | None:
    for pattern in _UNHINTED:
        match = pattern.match(text)
        if match:
            name = match["name"]
            if (name in _SOFTWARE or name in _NOT_A_NAME or name in _ECOSYSTEMS
                    or not re.fullmatch(_NAME, name) or name.isdigit()):
                return None
            return Intent("package", name, hinted=False)
    return None


def _package(text: str) -> Intent | None:
    words = text.split()
    unhinted = _unhinted_package(text)
    if unhinted:
        return unhinted
    if not {"version", "release"} & set(words):
        return None
    ecosystems = {_ECOSYSTEMS[w] for w in words if w in _ECOSYSTEMS}
    if not ecosystems and not {"package", "library"} & set(words):
        return None
    names = [w for w in words
             if w not in _PACKAGE_FILLER and w not in _ECOSYSTEMS]
    if (len(names) != 1 or len(ecosystems) > 1 or names[0] in _NOT_A_NAME
            or not re.fullmatch(_NAME, names[0])):
        return None
    return Intent("package", names[0], ecosystem=next(iter(ecosystems), ""))


# ---------------------------------------------------------------- academic ---

_PAPERS = r"(?:research |academic |scientific |arxiv )?(?:papers?|preprints?)"
_ACADEMIC = tuple(re.compile(p) for p in (
    r"^(?:(?:find|show me|get|latest|recent|new|top|best) )*(?:arxiv )?"
    rf"{_PAPERS} (?:on|about) (?P<topic>.+)$",
    r"^arxiv (?:(?:papers?|preprints?) )?(?:(?:on|about|titled) )?(?P<title>.+)$",
    r"^(?P<title>.+?) (?:paper )?arxiv(?: paper)?$",
    r"^(?:(?:find|show me|latest|recent) )*(?P<topic>.+?) "
    r"(?:(?:research|academic|scientific) papers?|preprints?)$",
))


def _academic(text: str) -> Intent | None:
    for pattern in _ACADEMIC:
        match = pattern.match(text)
        if match:
            topic = match.groupdict().get("title")
            if topic:
                if re.match(r"(?:api|is|vs|how to (?:submit|upload|cite))\b",
                            topic):
                    return None
                return Intent("academic", topic)
            topic = match["topic"]
            if re.match(r"(?:how|what|why|write|writing|is|are|a|an)\b", topic):
                return None
            if re.search(r"\b(?:sale|format|template|outline)\b", topic):
                return None
            return Intent("academic", topic)
    return None


# ------------------------------------------------------------------- local ---

_CATEGORY = (
    r"(?:restaurants?|cafes?|coffee shops?|coffee|bars?|pubs?|bakery|bakeries|"
    r"pizza(?: places?)?|sushi(?: places?)?|brunch(?: places?| spots?)?|"
    r"dentists?|doctors?|pediatricians?|plumbers?|electricians?|mechanics?|"
    r"gyms?|pharmacy|pharmacies|(?:hair |nail )?salons?|barbers?(?: shops?)?|"
    r"hotels?|hostels?|vets?|veterinarians?|grocery stores?|supermarkets?|"
    r"bookstores?|gas stations?|museums?|parks?|urgent care|hospitals?|"
    r"banks?|florists?|locksmiths?|daycares?|lawyers?|places to eat|"
    r"things to do|car washes?|movie theaters?|shops?|stores?)")
_LOCAL = re.compile(
    r"^(?:(?:find|show me|what are|any|where (?:can i find|are)) )?"
    r"(?:(?:the|a|good|best|top|cheap|nearby|open) )*"
    rf"(?P<what>(?:[\w-]+ ){{0,2}}?{_CATEGORY})(?: open (?:now|late))?"
    r"(?: (?:in|near|around) (?P<where>.+?)| (?P<nearby>near me|nearby))"
    r"(?: open (?:now|late))?$")


def _local(text: str) -> Intent | None:
    match = _LOCAL.match(text)
    if match is None or re.match(r"(?:how|why|history)\b", match["what"]):
        return None
    where = match["where"] or ""
    # map listings cannot filter by price
    if re.search(r"\$|\b(?:under|below|less than|cheaper than|max)\b|"
                 r"\b\d+ (?:dollars|euros|pounds)\b", text):
        return None
    if where == "me":
        where = ""
    elif re.match(r"(?:a|an|my|your|this|python|excel|music)\b", where):
        return None
    return Intent("local", match["what"], place=where)


# ------------------------------------------------------------- video, jobs ---

_VIDEO = tuple(re.compile(p) for p in (
    r"^(?:(?:find|show me|watch|best|a) )*(?:youtube )?videos? "
    r"(?:of|on|about|for|showing) (?P<topic>.+)$",
    r"^(?:(?:find|show me|watch) )?(?P<topic>.+?) (?:videos?|youtube|"
    r"video tutorials?|tutorial videos?)$",
    r"^youtube (?P<topic>.+)$",
))


def _video(text: str) -> Intent | None:
    for pattern in _VIDEO:
        match = pattern.match(text)
        if match:
            topic = match["topic"]
            # asking how to handle videos, not for one
            if re.match(r"how (?:to|do i|can i) (?:make|edit|upload|record|"
                        r"compress|download|convert|play|embed|trim)\b", topic):
                return None
            if re.search(r"\b(?:make|edit|upload|compress|download|convert|"
                         r"what is|why)\b", topic):
                return None
            return Intent("video", topic)
    return None


def _jobs(text: str) -> Intent | None:
    if re.match(r"(?:how|what|why|will|is|are|do|does|can|should)\b", text):
        return None
    if re.search(r"\b(?:steve|cron|print|background|batch|spark|slurm|jenkins|"
                 r"kubernetes|impact|effect|automation|replace|lost|losses|"
                 r"report|growth|market)\b", text):
        return None
    if re.search(r"\b(?:job openings?|job vacancies|vacancies|jobs hiring)\b|"
                 r"\bjobs (?:in|near|at) \w|\bremote\b.*\bjobs\b|"
                 r"\bjobs\b.*\bremote$", text):
        return Intent("jobs", text)
    return None


# ------------------------------------------------------------ quote, crypto ---

_NOW = r"(?: today| now| right now| currently| live)?"
_ASK = r"(?:(?:what is|get|show me|check) )?(?:the )?(?:current |live |latest )?"
_QUOTE = tuple(re.compile(p) for p in (
    rf"^{_ASK}(?P<name>.+?) (?:stock|share) (?:price|quote){_NOW}$",
    rf"^{_ASK}(?:stock|share) (?:price|quote) (?:of|for) (?P<name>.+?){_NOW}$",
    rf"^{_ASK}price of (?P<name>.+?) (?:stock|shares?){_NOW}$",
    rf"^how much is (?:one share of )?(?P<name>.+?) stock(?: worth)?{_NOW}$",
    r"^(?P<name>[\w.&-]+) (?:stock|shares) (?:today|now|right now)$",
    rf"^{_ASK}(?P<name>\$[a-z]{{1,5}})(?: stock| price| quote)?{_NOW}$",
    r"^(?:what is|how much is) (?P<name>.+?)(?: stock| shares?)? trading "
    rf"(?:at|for){_NOW}$",
    r"^(?:(?:how is|what is|show me) )?(?:the )?(?P<name>s&p(?: 500)?|sp ?500|"
    r"dow(?: jones)?|nasdaq(?: composite| 100)?|russell 2000|ftse 100|"
    r"nikkei(?: 225)?|nifty(?: 50)?|sensex|dax|vix)(?: index)?"
    r"(?: (?:doing|at|level))?(?: today| now| right now| currently)$",
))


def _quote(text: str) -> Intent | None:
    for pattern in _QUOTE:
        match = pattern.match(text)
        if match:
            words = match["name"].split()
            if len(words) > 4 or _NOT_A_NAME & set(words):
                return None
            return Intent("quote", match["name"].lstrip("$"))
    return None


COINS = {"bitcoin": "bitcoin", "btc": "bitcoin", "ethereum": "ethereum",
         "eth": "ethereum", "solana": "solana", "dogecoin": "dogecoin",
         "doge": "dogecoin", "xrp": "ripple", "cardano": "cardano",
         "litecoin": "litecoin"}
_COIN = "(?P<coin>{})".format("|".join(COINS))
_CRYPTO = tuple(re.compile(p) for p in (
    rf"^{_ASK}{_COIN} (?:price|value)(?: in usd)?{_NOW}$",
    rf"^{_ASK}(?:price|value) of (?:1 |one |a )?{_COIN}(?: in usd)?{_NOW}$",
    rf"^how much is (?:1 |one |a )?{_COIN}(?: worth)?(?: in usd)?{_NOW}$",
    rf"^(?:what is|how much is) {_COIN} trading (?:at|for){_NOW}$",
))


def _crypto(text: str) -> Intent | None:
    for pattern in _CRYPTO:
        match = pattern.match(text)
        if match:
            return Intent("crypto", COINS[match["coin"]])
    return None


# ------------------------------------------------------------------ sports ---

_LEAGUES = (r"(?:nba|nfl|mlb|nhl|wnba|mls|ipl|f1|formula 1|premier league|"
            r"la liga|serie a|bundesliga|champions league|world cup|super bowl|"
            r"ncaa|cricket|atp|wta|pga)")
_NICKNAMES = (
    # NBA, NFL, MLB, NHL and the big English clubs
    r"(?:hawks|celtics|nets|hornets|bulls|cavaliers|mavericks|nuggets|pistons|"
    r"warriors|rockets|pacers|clippers|lakers|grizzlies|heat|bucks|timberwolves|"
    r"pelicans|knicks|thunder|magic|76ers|sixers|suns|trail blazers|kings|spurs|"
    r"raptors|jazz|wizards|"
    r"cardinals|falcons|ravens|bills|panthers|bears|bengals|browns|cowboys|"
    r"broncos|lions|packers|texans|colts|jaguars|chiefs|raiders|chargers|rams|"
    r"dolphins|vikings|patriots|saints|giants|jets|eagles|steelers|49ers|niners|"
    r"seahawks|buccaneers|titans|commanders|"
    r"diamondbacks|braves|orioles|red sox|cubs|white sox|reds|guardians|rockies|"
    r"tigers|astros|royals|angels|dodgers|marlins|brewers|twins|mets|yankees|"
    r"athletics|phillies|pirates|padres|mariners|rays|rangers|blue jays|"
    r"nationals|"
    r"ducks|bruins|sabres|flames|hurricanes|blackhawks|avalanche|blue jackets|"
    r"stars|red wings|oilers|wild|canadiens|predators|devils|islanders|"
    r"senators|flyers|penguins|sharks|kraken|blues|lightning|maple leafs|"
    r"canucks|golden knights|capitals|mammoth|"
    r"arsenal|liverpool|chelsea|tottenham|man city|man united|"
    r"manchester city|manchester united)")
_NOT_GAME_SCORE = re.compile(
    r"\b(?:credit|sat|act|gre|gmat|apgar|z|iq|bleu|test|exam|film|musical|"
    r"sheet|music|lighthouse|fico)\b")


def _sports(text: str) -> Intent | None:
    if re.match(r"(?:how|why|what is (?:a|an)|explain)\b", text):
        return None
    years = [int(y) for y in re.findall(r"\b(?:19|20)\d\d\b", text)]
    if years and max(years) < date.today().year:
        return None
    recent = r"(?:last night|tonight|today|yesterday|this week(?:end)?)"
    found = (
        re.search(rf"\b{_LEAGUES}\b.*\b(?:standings|scores?|results)\b|"
                  rf"\b(?:standings|scores?)\b.*\b{_LEAGUES}\b|\bstandings$",
                  text)
        or re.search(rf"\bscores?\b.*\b(?:{recent}|vs|game|match)\b|"
                     rf"\b(?:{recent}|vs|game|match)\b.*\bscores?\b", text)
        or re.search(rf"^who (?:won|is winning)\b.*\b{recent}\b", text)
        # several nicknames are ordinary words, so the shape must be whole
        or re.search(
            rf"^(?:what (?:is|was) )?(?:the )?(?:[\w.]+ ){{0,2}}?{_NICKNAMES}"
            rf"(?: game)? score(?: {recent})?$|"
            rf"\b{_NICKNAMES}\b.*\bgame\b.*\b{recent}\b|"
            rf"\b{recent}\b.*\b{_NICKNAMES} game\b|"
            rf"^did (?:the )?(?:[\w.]+ ){{0,2}}?{_NICKNAMES}\b.*\b(?:win|lose)\b",
            text))
    if not found or _NOT_GAME_SCORE.search(text):
        return None
    return Intent("sports", text)


# --------------------------------------------- travel, yearly, practical ---

def _travel(text: str) -> Intent | None:
    if re.search(r"\b(?:flights?|airfare|hotels?|hostels?) (?:from|to|in|near)\b|"
                 r"\b(?:cheap|best|direct) (?:flights|hotels)\b|"
                 r"^things to do in\b", text):
        return Intent("travel", text)
    return None


def _yearly(text: str) -> Intent | None:
    """Figures that a government resets each year."""
    if re.search(r"\b(?:contribution limit|standard deduction|tax brackets?|"
                 r"(?:401k|403b|ira|roth|hsa|fsa)\b.*\blimits?|limits?\b.*"
                 r"\b(?:401k|403b|ira|roth|hsa|fsa)|wage base|gift tax|"
                 r"tax rates?|mileage rate|minimum wage|tax credit|"
                 r"(?:estate|gift) (?:tax )?exemption|cola)\b", text):
        if re.match(r"(?:how (?:does|do)|what is a|why)\b", text):
            return None
        return Intent("yearly", text)
    return None


_PRACTICAL = re.compile(
    r"\bper (?:cup|tablespoon|teaspoon|serving|pound|ounce)\b|"
    r"\b(?:in|to) (?:a|an|one|1) (?:cup|tablespoon|teaspoon|stick)\b|"
    r"\bhow (?:long|many minutes) (?:to|should (?:i|you)|do (?:i|you)) "
    r"(?:hard |soft )?(?:boil|cook|bake|roast|grill|fry|steam|simmer|thaw|"
    r"microwave|steep|marinate)\b|\b(?:boil|cook|bake|roast)\w* .*\btime\b|"
    r"\bboiling point\b.*\b(?:at|altitude|elevation)\b|"
    r"\b(?:internal|oven|safe) temp(?:erature)?\b")


def _practical(text: str) -> Intent | None:
    """Kitchen and everyday figures: one passage answers them."""
    return Intent("practical", text) if _PRACTICAL.search(text) else None


def _news(text: str) -> Intent | None:
    if re.search(r"\b(?:latest|breaking|today|recent)\b.*\bnews\b|"
                 r"\bnews (?:on|about|today)\b|\bnews$", text):
        return Intent("news", text)
    return None


# the first that claims the question wins
_DETECTORS = (_crypto, _quote, _sports, _package, _academic, _jobs, _local,
              _video, _travel, _news, _yearly, _practical)


def detect(question: str) -> Intent | None:
    text = live.normalise(question)
    return next(filter(None, (d(text) for d in _DETECTORS)), None)


def kind(question: str) -> str:
    found = detect(question)
    return found.kind if found else ""


def skips_wikipedia(question: str) -> bool:
    return kind(question) in _NO_WIKI


# ---------------------------------------------------------------- passages ---

_FIGURE = re.compile(
    r"\$\s?\d|\d\s*(?:°|degrees|minutes?|mins?\b|hours?|grams?|g\b|cups?|"
    r"ml\b|oz\b|ounces?|tablespoons?|percent|%|cents)", re.I)


def best_passage(question: str, text: str, limit: int = 300) -> str:
    """The one or two sentences that cover most of the question and state a
    figure, or "" when nothing covers two of its words."""
    words = relevance.terms(question)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text)
                 if s.strip()]
    best, best_score = "", 0.0
    for i, first in enumerate(sentences):
        for size in (1, 2):
            window = " ".join(sentences[i:i + size])
            hits = relevance.matched(words, window)
            if hits < min(2, len(words)):
                continue
            score = (hits + (2 if _FIGURE.search(window) else 0)
                     - len(window) / 1000)
            if score > best_score:
                best, best_score = window, score
    return best[:limit]
