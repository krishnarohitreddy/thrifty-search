"""
Yearly limits and deductions: which dollar figure answers the question.

A figure counts only when its sentence (or the heading above it) ties it to
the asked quantity, plan, coverage or filing status, and year. Pages quote
many related numbers side by side (an out-of-pocket maximum next to a
contribution limit), so a figure near the right words is not enough. The
value most sources agree on wins; a split is reported, never settled by
picking one.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse


@dataclass(frozen=True)
class Ask:
    quantity: str
    year: str
    plan: str = ""
    coverage: str = ""
    # the coverage or filing status was not in the question
    assumed: bool = False

    def describe(self) -> str:
        cover = {"self": "self-only", "family": "family", "single": "single",
                 "joint": "married filing jointly", "hoh": "head of household",
                 "separate": "married filing separately", "": ""}
        parts = (self.year, self.plan.upper(), cover[self.coverage],
                 self.quantity.replace("-", " "))
        return " ".join(p for p in parts if p)


@dataclass(frozen=True)
class Verdict:
    figure: str
    sentence: str
    url: str
    notice: str | None


_PLANS = {
    "401k": r"401\s?\(?k\)?", "403b": r"403\s?\(?b\)?",
    "hsa": r"\bhsas?\b|health savings account",
    "fsa": r"\bfsas?\b|flexible spending",
    "ira": r"\biras?\b|individual retirement",
}
_QUANTITIES = {
    "out-of-pocket": r"out[- ]of[- ]pocket",
    "deductible": r"(?<!high )(?<!high-)\bdeductibles?\b",
    "catch-up": r"catch[- ]?up",
    "additional-deduction": r"\badditional\b|\bextra\b|\bbonus\b|"
                            r"\b65 ?(?:\+|(?:or|and) (?:older|over))|"
                            r"\bage[ds]? (?:55|65)\b|\bblind\b|\bseniors?\b|"
                            r"per (?:qualifying )?(?:spouse|person)",
    "standard-deduction": r"standard deductions?",
    "income": r"phase[- ]?out|modified adjusted|\bmagi\b|compensation|"
              r"income (?:limit|range|threshold)|salary(?! (?:reduction|"
              r"deferral))|\bwages?\b|\bearn(?:s|ing|ed)?\b",
    "total": r"\bcombined\b|\btotal\b|\boverall\b|\bemployer\b|"
             r"415\s?\(c\)|annual additions|all (?:contributions|sources)|"
             r"defined[- ]contribution|employee (?:and|plus) employer|"
             r"after[- ]tax",
    "carryover": r"carry[- ]?(?:over|forward)|roll[- ]?over",
    "dependent-care": r"dependent care",
    "contribution": r"limitation on deductions|contribut\w*|\bdeferrals?\b|salary reductions?|\bdefer\b",
}
# (how a question asks, how a page words it)
_HEALTH = {
    "self": (r"self[- ]only|\bindividual\b|\bsingle\b",
             r"self[- ]only|\bindividuals?\b(?! retirement)|\bsingle\b"),
    "family": (r"\bfamily\b", r"\bfamily\b|\bfamilies\b"),
}
_FILING = {
    "separate": (r"\bseparate(?:ly)?\b", r"separate(?:ly)?\b"),
    "hoh": (r"head of (?:a )?household", r"heads? of (?:a )?households?"),
    "joint": (r"\bjoint(?:ly)?\b|\bmarried\b|\bcouples?\b",
              r"joint(?:ly)?\b|married couples"),
    "single": (r"\bsingle\b|\bindividual\b",
               r"\bsingle\b|unmarried|individual (?:filers?|taxpayers?)|"
               r"\bindividuals\b"),
}
# no base standard deduction is this small: it is an add-on for age or
# blindness, however the page words it
_FLOORS = {"standard-deduction": 5000}
_DOLLARS = re.compile(r"\$\s?\d{1,3}(?:,\d{3})+|\$\s?\d{4,}")
_YEAR = re.compile(r"\b20\d\d\b")
_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+|,? (?:and|while|but) (?=for |the |\$)")
# a year that dates the tax return, not the figure
_FILED = re.compile(r"(?:filed|filing|due|returns?)(?: \w+)? (?:in|during) "
                    r"20\d\d")


def parse(question: str, today: date | None = None) -> Ask | None:
    """The quantity asked about, or None when it is not one handled here."""
    text = question.lower()
    plan = next((p for p, pattern in _PLANS.items()
                 if re.search(pattern, text)), "")
    if not plan and re.search(r"\broth\b", text):
        plan = "ira"
    year = _YEAR.search(text)
    if "standard deduction" in text:
        quantity = ("additional-deduction"
                    if re.search(_QUANTITIES["additional-deduction"], text)
                    else "standard-deduction")
        plan, table = "", _FILING
    elif plan:
        quantity = next((q for q in ("out-of-pocket", "deductible",
                                     "catch-up", "carryover")
                         if re.search(_QUANTITIES[q], text)), "")
        if not quantity:
            if not re.search(r"\blimits?\b|\bmax|contribut|how much", text):
                return None
            quantity = "contribution"
        table = _HEALTH if plan == "hsa" else {}
    else:
        return None
    coverage = next((name for name, (ask, _) in table.items()
                     if re.search(ask, text)), "")
    assumed = bool(table) and not coverage
    if assumed:
        coverage = "self" if table is _HEALTH else "single"
    return Ask(quantity,
               year.group() if year else str((today or date.today()).year),
               plan, coverage, assumed)


def _labels(clause: str) -> list[tuple[int, str]]:
    """(position, quantity) for each quantity the clause names, in order."""
    spans = sorted((m.start(), m.end(), name)
                   for name, pattern in _QUANTITIES.items()
                   for m in re.finditer(pattern, clause))
    out: list[tuple[int, str]] = []
    end = -100
    for start, stop, name in spans:
        # "catch-up contribution", "out-of-pocket ... contribution": the
        # qualifier names the figure
        if name == "contribution" and out and out[-1][1] != "contribution" \
                and start - end <= 20:
            continue
        out.append((start, name))
        end = stop
    return out


def _nearest(labels: list[tuple[int, str]], at: int) -> str:
    before = [name for pos, name in labels if pos < at]
    return before[-1] if before else labels[0][1]


def _coverage_of(clause: str, amount: re.Match[str], wanted: str,
                 table: dict) -> bool:
    """Is this amount the one for the wanted coverage or filing status?"""
    owner = re.match(r"\s*(?:for|with) (?:an? |the )?(.{0,45})",
                     clause[amount.end():])
    if owner and any(re.search(page, owner[1]) for _, page in table.values()):
        return bool(re.search(table[wanted][1], owner[1]))
    marks = sorted((m.start(), name) for name, (_, page) in table.items()
                   for m in re.finditer(page, clause))
    if not marks:
        return False
    return _nearest(marks, amount.start()) == wanted


def _year_of(clause: str, amount: re.Match[str], asked: str) -> bool:
    years = [(m.start(), m.group()) for m in _YEAR.finditer(clause)]
    if len({y for _, y in years}) == 1:
        return years[0][1] == asked
    after = re.match(r"\s*(?:in|for) (?:tax year )?(20\d\d)",
                     clause[amount.end():])
    return (after[1] if after else _nearest(years, amount.start())) == asked


def find(ask: Ask, text: str, title: str = "") -> tuple[str, str]:
    """(figure, sentence) the text gives for what was asked, or ("", "")."""
    head = title.lower()
    running_label = _labels(head)[-1][1] if _labels(head) else ""
    running_years = set(_YEAR.findall(head))
    running_plans = {p for p, x in _PLANS.items() if re.search(x, head)}
    table = _HEALTH if ask.plan == "hsa" else _FILING
    found: list[tuple[str, str]] = []
    for clause in _SPLIT.split(text):
        low = _FILED.sub(" ", clause.lower())
        labels = _labels(low)
        years = set(_YEAR.findall(low))
        plans = {p for p, x in _PLANS.items() if re.search(x, low)}
        for amount in _DOLLARS.finditer(low):
            # "up from $X" is last year's, "by $X" is the change
            if re.search(r"\b(?:from|by)\s+$", low[:amount.start()]) or \
                    re.match(r"\s*(?:more|higher|increase)",
                             low[amount.end():]):
                continue
            # "$72,000 for combined contributions" names itself afterwards
            if ask.quantity == "contribution" and re.match(
                    r"\s*(?:(?:in|for|of) )?(?:total|combined|overall|all |"
                    r"including employer)", low[amount.end():]):
                continue
            value = int(re.sub(r"\D", "", amount.group()))
            if value < _FLOORS.get(ask.quantity, 0):
                continue
            if labels:
                label = _nearest(labels, amount.start())
            elif re.search(r"\blimits?\b|\bmaximum\b", low) and plans:
                label = "contribution"
            else:
                label = running_label
            if label != ask.quantity:
                continue
            if ask.plan and ask.plan not in (plans or running_plans):
                continue
            if ask.coverage and not _coverage_of(low, amount, ask.coverage,
                                                 table):
                continue
            if not (_year_of(low, amount, ask.year) if years
                    else running_years == {ask.year}):
                continue
            found.append((amount.group().replace(" ", ""),
                          clause.strip()[:300]))
        running_label = labels[-1][1] if labels else running_label
        running_years = years or running_years
        running_plans = plans or running_plans
    if not found:
        return "", ""
    common = Counter(f for f, _ in found).most_common(1)[0][0]
    return next(hit for hit in found if hit[0] == common)


def resolve(ask: Ask, pages: list[tuple[str, str, str]]) -> Verdict:
    """Settle the figure from (url, title, text) pages. Each site votes
    once and official sites count double; a tie settles nothing."""
    votes: dict[str, dict[str, tuple[int, str, str]]] = {}
    voted: set[str] = set()
    for url, title, text in pages:
        figure, sentence = find(ask, text, title)
        host = (urlparse(url).hostname or url).removeprefix("www.")
        if figure and host not in voted:
            voted.add(host)
            weight = 2 if host.endswith(".gov") else 1
            votes.setdefault(figure, {}).setdefault(host,
                                                    (weight, sentence, url))
    what = ask.describe()
    if not votes:
        return Verdict("", "", "", f"Not confirmed: {what}. Do not guess.")
    ranked = sorted(votes, key=lambda f: -sum(v[0] for v in votes[f].values()))
    totals = [sum(v[0] for v in votes[f].values()) for f in ranked]
    listed = ", ".join(f"{f} ({', '.join(list(votes[f])[:2])})"
                       for f in ranked[:3])
    if len(ranked) > 1 and totals[0] == totals[1]:
        return Verdict("", "", "", f"Sources split on the {what}: "
                       f"{' vs '.join(ranked[:3])}. Do not guess.")
    best = votes[ranked[0]]
    _, sentence, url = max(best.values(), key=lambda v: v[0])
    notes = []
    if ask.assumed:
        notes.append(f"Figure is for {what}; say which you meant otherwise.")
    if len(ranked) > 1:
        notes.append(f"Sources differ: {listed}.")
    elif len(best) == 1 and not next(iter(best)).endswith(".gov"):
        notes.append("Only one unofficial source states this figure.")
    return Verdict(ranked[0], sentence, url, " ".join(notes) or None)
