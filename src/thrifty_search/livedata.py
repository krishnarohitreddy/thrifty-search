"""
Stock quotes (Yahoo Finance) and scores and standings (ESPN), without keys.

Both are unofficial endpoints that can change or refuse requests at any
time; every function returns None or raises, and the caller falls back.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from . import live
from . import middleware as mw

logger = logging.getLogger(__name__)

YAHOO = "https://query1.finance.yahoo.com"
ESPN_SITE = "https://site.api.espn.com/apis/site/v2/sports/"
ESPN_STANDINGS = "https://site.api.espn.com/apis/v2/sports/"
TEAMS_KIND = "teams"
TEAMS_TTL_S = 24 * 3600

Record = dict[str, str]


def _json(url: str, **params: Any) -> Any:
    # both services refuse a borrowed browser name and accept an honest one
    r = httpx.get(url, params=params or None, headers=live.HEADERS,
                  timeout=live.TIMEOUT_S, follow_redirects=True)
    r.raise_for_status()
    return r.json()


def _record(title: str, url: str, snippet: str, kind: str,
            facts: str = "") -> Record:
    return {"title": title, "url": url, "snippet": snippet,
            "key_facts": facts, "sub_query": kind}


# ------------------------------------------------------------------- quotes ---

_INDICES = {
    "s&p 500": "^GSPC", "s&p": "^GSPC", "sp500": "^GSPC", "sp 500": "^GSPC",
    "dow": "^DJI", "dow jones": "^DJI", "nasdaq": "^IXIC",
    "nasdaq composite": "^IXIC", "nasdaq 100": "^NDX",
    "russell 2000": "^RUT", "ftse 100": "^FTSE", "nikkei": "^N225",
    "nikkei 225": "^N225", "nifty": "^NSEI", "nifty 50": "^NSEI",
    "sensex": "^BSESN", "dax": "^GDAXI", "vix": "^VIX",
}
_CORPORATE = frozenset(
    "the inc incorporated corp corporation co company ltd limited plc sa se "
    "nv ag holdings holding group com class a b c".split())
# how far ahead of its namesakes the top listing must be
LEAD_FACTOR = 2
_QUOTABLE = {"EQUITY", "ETF", "INDEX", "MUTUALFUND"}


def _company(name: str) -> str:
    words = re.findall(r"[a-z0-9&]+", name.lower().replace("'", ""))
    return " ".join(w for w in words if w not in _CORPORATE)


def resolve_symbol(subject: str, explicit: bool = False) -> str | None:
    """The ticker a name stands for, or None rather than a guess."""
    if subject in _INDICES:
        return _INDICES[subject]
    if explicit:
        return subject.upper()
    data = _json(f"{YAHOO}/v1/finance/search", q=subject, quotesCount=8,
                 newsCount=0)
    found = [q for q in data.get("quotes") or []
             if q.get("quoteType") in _QUOTABLE and q.get("symbol")]
    asked = _company(subject) or subject

    def names(q: dict) -> list[str]:
        return [_company(q.get(k) or "") for k in ("shortname", "longname")]

    if not found:
        return None
    top = found[0]

    def score(q: dict) -> float:
        return q.get("score") or 0

    def company(q: dict) -> str:
        short, full = names(q)
        return short or full

    prefixed = [q for q in found
                if any(n.startswith(asked + " ") for n in names(q))]
    exact = next((q for q in found if asked in names(q)), None)
    # an exact name far down the list loses to a better-known namesake
    if exact and (top not in prefixed or score(exact) >= score(top)):
        return exact["symbol"]
    if top["symbol"].lower() == subject and (not prefixed or top in prefixed):
        return top["symbol"]
    if top not in prefixed:
        return None
    # several companies share the opening words: only a clear leader counts
    others = [q for q in found if q is not top and (q in prefixed or q is exact)
              and not company(q).startswith(company(top))]
    if others and score(top) < LEAD_FACTOR * max(map(score, others)):
        return None
    return top["symbol"]


def _market_state(meta: dict, now: float) -> str:
    periods = meta.get("currentTradingPeriod") or {}
    for key, label in (("regular", "market open"), ("pre", "pre-market"),
                       ("post", "after hours")):
        span = periods.get(key) or {}
        if span.get("start", 0) <= now < span.get("end", 0):
            return label
    return "market closed"


def quote_record(symbol: str, now: float | None = None) -> Record | None:
    data = _json(f"{YAHOO}/v8/finance/chart/{quote(symbol)}", range="1d",
                 interval="1d")
    meta = data["chart"]["result"][0]["meta"]
    price = meta.get("regularMarketPrice")
    stamp = meta.get("regularMarketTime")
    if price is None or not stamp:
        return None
    now = time.time() if now is None else now
    zone = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
    at = datetime.fromtimestamp(stamp, zone)
    name = meta.get("longName") or meta.get("shortName") or symbol
    line = f"{name} ({symbol}): {price:,.2f} {meta.get('currency') or ''}"
    previous = meta.get("chartPreviousClose") or meta.get("previousClose")
    if previous:
        change = price - previous
        line += (f", {change:+,.2f} ({change / previous:+.2%}) from the "
                 "previous close")
    state = _market_state(meta, now)
    return _record(
        f"{symbol} quote", f"https://finance.yahoo.com/quote/{quote(symbol)}",
        f"{line}. Price time {at:%Y-%m-%d %H:%M %Z}; {state}.", "quote",
        "Source: Yahoo Finance (unofficial feed, may be delayed).")


# ------------------------------------------------------------------- sports ---

LEAGUES = {
    "nba": "basketball/nba", "nfl": "football/nfl", "mlb": "baseball/mlb",
    "nhl": "hockey/nhl", "premier league": "soccer/eng.1",
    "epl": "soccer/eng.1", "wnba": "basketball/wnba",
    "la liga": "soccer/esp.1", "serie a": "soccer/ita.1",
    "bundesliga": "soccer/ger.1", "mls": "soccer/usa.1",
}
# searched for a team when the question names no league
_MAIN = ("nba", "nfl", "mlb", "nhl", "premier league")


def _teams(path: str) -> list[dict]:
    key = "teams:" + path
    hit = mw._cache_get(TEAMS_KIND, key)
    if hit is not None:
        return hit
    data = _json(f"{ESPN_SITE}{path}/teams", limit=100)
    teams = [t["team"] for t in data["sports"][0]["leagues"][0]["teams"]]
    keep = [{k: t.get(k, "") for k in ("id", "displayName", "name",
                                       "location", "shortDisplayName")}
            for t in teams]
    mw._cache_put(TEAMS_KIND, key, keep)
    return keep


def _named_teams(text: str, paths: list[str]) -> dict[str, set[str]]:
    """{league path: ids of the teams the question names}."""
    with ThreadPoolExecutor(max_workers=len(paths)) as pool:
        rosters = list(pool.map(_teams, paths))
    places = [t["location"].lower() for roster in rosters for t in roster]

    def said(name: str) -> bool:
        return bool(name) and bool(
            re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", text))

    found: dict[str, set[str]] = {}
    for path, roster in zip(paths, rosters):
        for team in roster:
            names = [team[k].lower() for k in ("displayName", "name",
                                               "shortDisplayName")]
            place = team["location"].lower()
            if places.count(place) == 1:  # "boston" alone is three teams
                names.append(place)
            if any(said(n) for n in names):
                found.setdefault(path, set()).add(str(team["id"]))
    return found


def _game(event: dict, zone: ZoneInfo) -> tuple[str, set[str]]:
    contest = event["competitions"][0]
    sides = sorted(contest["competitors"],
                   key=lambda c: c.get("homeAway") != "away")
    state = event["status"]["type"]
    at = datetime.fromisoformat(event["date"].replace("Z", "+00:00"))
    when = f"{at.astimezone(zone):%Y-%m-%d}"
    names = [s["team"]["displayName"] for s in sides]
    if state.get("state") == "pre":
        line = f"{when}: {names[0]} at {names[1]}, not started"
        line += f" ({at.astimezone(zone):%H:%M %Z})"
    else:
        line = (f"{when}: {names[0]} {sides[0].get('score')}, {names[1]} "
                f"{sides[1].get('score')} ({state.get('shortDetail')})")
    return line, {str(s["team"].get("id")) for s in sides}


def _scoreboard(path: str, first: date, last: date) -> list[dict]:
    """Events from first to last. One request per day: ESPN rejects ranges."""
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]

    def one(day: date) -> list[dict]:
        return _json(f"{ESPN_SITE}{path}/scoreboard", dates=f"{day:%Y%m%d}",
                     limit=200).get("events") or []

    with ThreadPoolExecutor(max_workers=len(days)) as pool:
        return [event for events in pool.map(one, days) for event in events]


def _standings(path: str) -> Record | None:
    data = _json(f"{ESPN_STANDINGS}{path}/standings")
    groups = data.get("children") or [data]
    lines = []
    for group in groups:
        entries = (group.get("standings") or {}).get("entries") or []
        rows = [(e["team"]["displayName"],
                 {s.get("name"): s for s in e.get("stats") or []})
                for e in entries]

        def value(stats: dict, key: str) -> float:
            return (stats.get(key) or {}).get("value") or 0

        if any("rank" in s for _, s in rows):
            rows.sort(key=lambda r: value(r[1], "rank"))
        elif any("playoffSeed" in s for _, s in rows):
            rows.sort(key=lambda r: value(r[1], "playoffSeed") or 99)
        else:
            rows.sort(key=lambda r: (-value(r[1], "points"),
                                     -value(r[1], "winPercent")))
        shown = []
        for i, (team, stats) in enumerate(rows[:20 if len(groups) == 1
                                               else 8], 1):
            # soccer reads W-D-L, hockey W-L-OTL, the rest W-L(-T)
            order = (("wins", "ties", "losses") if path.startswith("soccer")
                     else ("wins", "losses", "otLosses")
                     if path.startswith("hockey")
                     else ("wins", "losses", "ties"))
            record = "-".join(
                str(int(value(stats, k))) for k in order
                if k in stats and not (k == "ties" and order[-1] == k
                                       and not value(stats, k)))
            points = (f" {int(value(stats, 'points'))}pts"
                      if path.startswith(("soccer", "hockey")) else "")
            shown.append(f"{i}. {team}{points} {record}")
        if shown:
            lines.append(f"{group.get('name', '')}: " + "; ".join(shown))
    if not lines:
        return None
    soccer = " (W-D-L)" if path.startswith("soccer") else ""
    return _record(
        f"{data.get('name') or path} standings{soccer}",
        "https://www.espn.com/" + path.split("/")[1].split(".")[0]
        + "/standings", " | ".join(lines), "sports",
        "Source: ESPN (unofficial feed).")


def sports_records(question: str, now: datetime | None = None
                   ) -> list[Record] | None:
    """Scores or standings for a covered league, or None."""
    text = live.normalise(question)
    league = next((path for name, path in LEAGUES.items()
                   if re.search(rf"\b{name}\b", text)), None)
    if "standings" in text:
        if league is None:
            return None
        record = _standings(league)
        return [record] if record else None

    paths = [league] if league else [LEAGUES[n] for n in _MAIN]
    teams = _named_teams(text, paths)
    if not teams and league is None:
        return None  # not a team we know: say nothing about its games
    zone = ZoneInfo("America/New_York")  # ESPN files games by this date
    today = (now or datetime.now(timezone.utc)).astimezone(zone).date()
    if re.search(r"\b(?:last night|yesterday)\b", text):
        first = last = today - timedelta(days=1)
    elif re.search(r"\b(?:today|tonight|now|live)\b", text) or not teams:
        first = last = today
    else:
        first, last = today - timedelta(days=7), today
    games = []
    for path in (teams or {league: set()}):
        wanted = teams.get(path, set())
        for event in _scoreboard(path, first, last):
            line, playing = _game(event, zone)
            # two named teams of one league means their meeting
            if not wanted or (wanted <= playing if len(wanted) == 2
                              else wanted & playing):
                games.append((event["date"], path, line, event))
    days = f"{first}" if first == last else f"{first} to {last}"
    url = "https://www.espn.com/"
    if not games:
        return [_record("No game found", url,
                        f"ESPN lists no such game on {days} (US Eastern "
                        "date). Do not report an older result as this one.",
                        "sports")]
    games.sort(key=lambda g: g[0])
    if teams and first != last:
        started = [g for g in games
                   if g[3]["status"]["type"].get("state") != "pre"]
        games = (started or games)[-1:]
    return [_record(f"Score, {days}", url,
                    " | ".join(g[2] for g in games[:16]), "sports",
                    "Dates are US Eastern. Source: ESPN (unofficial feed).")]
