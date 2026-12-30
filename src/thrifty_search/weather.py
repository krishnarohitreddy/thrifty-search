"""
Live weather answers for web_search, from Open-Meteo (no API key).

Web search returns encyclopedia pages for "weather in X today", so these
questions are routed to a forecast API instead. Detection is deliberately
strict: every word must be accounted for as weather phrasing, a time, or
the location. Anything else goes to the normal search, which costs far
less than answering a cooking or history question with a forecast.

Open-Meteo's free endpoint is for non-commercial use only, and its data
is CC BY 4.0 (attribution is carried in each record).
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from . import middleware as mw
from . import tiers

logger = logging.getLogger(__name__)

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
DOCS_URL = "https://open-meteo.com/en/docs"
HEADERS = {"User-Agent": "thrifty-search"}
TIMEOUT_S = 6.0
CACHE_KIND = "wx"
CACHE_TTL_S = 15 * 60
FORECAST_DAYS = 16
WEEK_DAYS = 7
ATTRIBUTION = "Source: Open-Meteo.com (CC BY 4.0)."

# ---------------------------------------------------------------- intent ---

_MONTHS = ("january february march april may june july august september "
           "october november december").split()
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|"
          r"july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
          r"nov(?:ember)?|dec(?:ember)?)")
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
_LEAD = r"(?:\b(?:on|for|of)\s+)?"

_DATE_PATTERNS = (
    (re.compile(_LEAD + r"\b(?P<y>\d{4})-(?P<m>\d\d)-(?P<d>\d\d)\b", re.I),
     ("y", "m", "d")),
    (re.compile(_LEAD + rf"\b(?P<m>{_MONTH})\s+(?P<d>{_DAY})\b"
                r"(?:\s*,?\s*(?P<y>\d{4})\b)?", re.I), ("y", "m", "d")),
    (re.compile(_LEAD + rf"\b(?P<d>{_DAY})\s+(?:of\s+)?(?P<m>{_MONTH})\b"
                r"(?:\s*,?\s*(?P<y>\d{4})\b)?", re.I), ("y", "m", "d")),
)

_HISTORICAL = re.compile(
    r"\b(yesterday|last|was|were|did|history|historical(?:ly)?|average|"
    r"climate|record|ever|usually|typical(?:ly)?|normal(?:ly)?|ago)\b", re.I)

_UNSUPPORTED_TIME = re.compile(
    r"\b(day after tomorrow|next weekend|next week|next month|next year|"
    r"hourly|next \d+ (?:hours|days|weeks)|"
    r"next (?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", re.I)
_WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()

_TIMES = (
    ("tomorrow", r"tomorrow(?:\s+(?:morning|afternoon|evening|night))?"),
    ("tonight", r"tonight"),
    ("weekend", r"(?:(?:this|the) )?weekend"),
    *((name, rf"(?:this )?{name}(?:\s+(?:morning|afternoon|evening|night))?")
      for name in _WEEKDAYS),
    ("week", r"this week|(?:the )?next (?:7|seven) days|(?:7|seven)[- ]day|"
             r"weekly|the week"),
    ("today", r"today|right now|now|this (?:morning|afternoon|evening)"),
)

_CONDITION = (r"(?:rain(?:ing|y)?|snow(?:ing|y)?|hot|cold|warm|sunny|windy|"
              r"cloudy|storm(?:ing|y)?)")
_CORE_PATTERNS = tuple(re.compile(p, re.I) for p in (
    rf"\b(?:will|is) it (?:going to )?(?:be )?{_CONDITION}\b",
    r"\bhow (?:hot|cold|warm) (?:is it|will it be|is it going to be)\b",
    r"\b(?:chance|probability) of (?:rain|snow|showers)\b",
    r"\b(?:rain|snow|weather) forecast\b",
    r"\b(?:do i need|should i (?:take|bring|carry)) (?:an? )?umbrella\b",
    r"\bweather\b",
    r"\btemperature\b",
))

_PREPOSITIONS = {"in", "at", "for", "near"}
_FILLER = _PREPOSITIONS | set(
    "what is the how will it be going to like a an current currently "
    "forecast report update conditions please tell me show give get check "
    "can you i of outside there expected latest live and".split()) | {","}
_DETERMINERS = {"a", "an", "my", "your", "our", "this", "that"}

# words that show the leftover text is a topic rather than a place
_NON_PLACE = set(
    "how why who when where which does do work works working mean means "
    "forecasting underground channel app api apis station service map radar "
    "website data model library balloon science system effect effects "
    "cold hot warm cool severe extreme bad good nice best ideal perfect "
    "space tropical winter summer spring autumn fall room body water oil "
    "oven fridge freezer engine cpu gpu core surface boiling melting "
    "freezing fever celsius fahrenheit kelvin roast roasting cook cooking "
    "bake baking grill fry chicken beef pork steak turkey-breast llm gpt "
    "chatgpt claude sampling sun moon mars earth".split())


@dataclass(frozen=True)
class WeatherIntent:
    """A live-weather question. `target` is set only for explicit dates."""

    location: str
    # "today" | "tonight" | "tomorrow" | "week" | "weekend" | "date" | weekday
    day: str
    target: date | None = None


def _normalise(question: str) -> str:
    text = question.replace("\u2019", "'")
    text = re.sub(r"\b(what|how|it|that)'s\b", r"\1 is", text, flags=re.I)
    text = re.sub(r"'s\b", "", text)
    text = text.replace(".", "")
    text = re.sub(r"[?!;:\"()]", " ", text)
    return " ".join(text.replace(",", " , ").split())


def _parse_date(year: str | None, month: str, day: str,
                today: date) -> date | None:
    if month.isdigit():
        month_no = int(month)
    else:
        month_no = next(i for i, name in enumerate(_MONTHS, 1)
                        if name.startswith(month.lower()[:3]))
    day_no = int(re.match(r"\d+", day).group())
    years = [int(year)] if year else [today.year - 1, today.year,
                                      today.year + 1]
    candidates = []
    for candidate_year in years:
        try:
            candidates.append(date(candidate_year, month_no, day_no))
        except ValueError:
            continue
    return min(candidates, key=lambda d: abs(d - today), default=None)


def _extract_location(text: str) -> str | None:
    """The one run of non-filler words around the weather phrase (marked
    with "|"), or None when there are zero or several."""
    found = []
    for segment in text.split("|"):
        words = segment.split()
        split_at = next((i for i, w in enumerate(words)
                         if w.lower() in _PREPOSITIONS), None)
        if split_at is None:
            while words and words[0].lower() in _FILLER:
                words.pop(0)
        else:
            if any(w.lower() not in _FILLER for w in words[:split_at]):
                return None
            words = words[split_at + 1:]
            while words and words[0] == ",":
                words.pop(0)
        # "Gary IN" ends in a state code, not a preposition
        while words and words[-1].lower() in _FILLER and not (
                len(words) > 1 and len(words[-1]) == 2 and words[-1].isupper()):
            words.pop()
        if words:
            found.append(words)
    if len(found) != 1:
        return None
    words = [w for w in found[0] if not re.fullmatch(r"\d{5}", w)]
    if (not words or len(words) > 6 or words[0].lower() in _DETERMINERS
            or any(w.lower() in _NON_PLACE or re.search(r"\d", w)
                   for w in words)):
        return None
    return " ".join(words).replace(" ,", ",").strip(" ,")


def detect(question: str, today: date | None = None) -> WeatherIntent | None:
    """Parse a live-weather question, or None to use the normal search."""
    today = today or date.today()
    text = _normalise(question)
    if _HISTORICAL.search(text) or _UNSUPPORTED_TIME.search(text):
        return None

    dates = []
    for pattern, groups in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            dates.append(_parse_date(*(match[g] for g in groups), today=today))
        text = pattern.sub(" ", text)
    if len(dates) > 1 or None in dates:
        return None
    # leftover years, numeric dates and bare months ask about another period
    if re.search(r"\b\d{4}\b|\d/\d", text) and not re.search(r"\b\d{5}\b", text):
        return None
    # "may" alone is too common a word, and "Cape May" is a place
    if (re.search(r"\bin may\b", text, re.I)
            or any(re.search(rf"\b{m}\b", text, re.I)
                   for m in _MONTHS if m != "may")):
        return None

    days = []
    for day, phrase in _TIMES:
        pattern = re.compile(_LEAD + rf"\b(?:{phrase})\b", re.I)
        if pattern.search(text):
            days.append(day)
            text = pattern.sub(" ", text)
    if "today" in days and len(days) > 1:
        days.remove("today")  # "weather now tonight", "today ... this week"
    if len(days) > 1:
        return None

    matched: list[str] = []
    for pattern in _CORE_PATTERNS:
        matched += (m.group().lower() for m in pattern.finditer(text))
        text = pattern.sub(" | ", text)
    if not matched:
        return None
    # "temperature" alone is too broad ("oven temperature")
    if (all(m == "temperature" for m in matched) and not days and not dates
            and not re.search(r"\b(in|at|near|current)\b", text, re.I)):
        return None

    location = _extract_location(text)
    if location is None:
        return None
    if dates:
        target = dates[0]
        # one day of slack: the place's local date may differ from ours
        if not -1 <= (target - today).days <= FORECAST_DAYS:
            return None
        return WeatherIntent(location, "date", target)
    return WeatherIntent(location, days[0] if days else "today")


def is_time_sensitive(question: str) -> bool:
    """True for weather questions whose answer must not be cached for a day,
    including ones detect() declines (no location, "this weekend")."""
    if detect(question) is not None:
        return True
    return bool(
        re.search(r"\b(weather|temperature|rain|snow|forecast)\b",
                  question, re.I)
        and re.search(r"\b(today|tonight|tomorrow|now|current(?:ly)?|latest|"
                      r"this week(?:end)?|next week|weekend)\b",
                      question, re.I))


# ------------------------------------------------------------- geocoding ---

_US_STATES = dict(pair.split(":") for pair in (
    "al:alabama,ak:alaska,az:arizona,ar:arkansas,ca:california,co:colorado,"
    "ct:connecticut,de:delaware,dc:district of columbia,fl:florida,"
    "ga:georgia,hi:hawaii,id:idaho,il:illinois,in:indiana,ia:iowa,ks:kansas,"
    "ky:kentucky,la:louisiana,me:maine,md:maryland,ma:massachusetts,"
    "mi:michigan,mn:minnesota,ms:mississippi,mo:missouri,mt:montana,"
    "ne:nebraska,nv:nevada,nh:new hampshire,nj:new jersey,nm:new mexico,"
    "ny:new york,nc:north carolina,nd:north dakota,oh:ohio,ok:oklahoma,"
    "or:oregon,pa:pennsylvania,ri:rhode island,sc:south carolina,"
    "sd:south dakota,tn:tennessee,tx:texas,ut:utah,vt:vermont,va:virginia,"
    "wa:washington,wv:west virginia,wi:wisconsin,wy:wyoming").split(","))
_COUNTRY_ALIASES = {"uk": "gb", "usa": "us", "america": "us"}
_FAHRENHEIT_COUNTRIES = {"US", "PR", "GU", "VI"}


def _fold(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore")
    return " ".join(re.sub(r"[^a-z0-9]+", " ",
                           plain.decode().lower()).split())


def _get_json(url: str, params: dict[str, Any]) -> dict[str, Any]:
    response = httpx.get(url, params=params, headers=HEADERS,
                         timeout=TIMEOUT_S)
    response.raise_for_status()
    return response.json()


def _search_places(name: str) -> list[dict[str, Any]]:
    data = _get_json(GEOCODE_URL, {"name": name, "count": 100,
                                   "language": "en", "format": "json"})
    # the API also returns prefix and fuzzy hits; keep real name matches
    return [r for r in data.get("results", [])
            if _fold(r.get("name", "")) == _fold(name)]


def _in_region(place: dict[str, Any], qualifier: str) -> bool:
    q = _fold(qualifier)
    country_code = place.get("country_code", "").lower()
    admin1 = _fold(place.get("admin1", ""))
    if country_code == "us" and _US_STATES.get(q) == admin1:
        return True
    return (q in (admin1, _fold(place.get("country", "")))
            or _COUNTRY_ALIASES.get(q, q) == country_code)


def _name_splits(location: str) -> list[tuple[str, list[str]]]:
    """Ways to read a location as (place name, region qualifiers)."""
    if "," in location:
        name, *rest = (p.strip() for p in location.split(","))
        return [(name, [r for r in rest if r])]
    words = location.split()
    splits = [(location, [])]
    splits += [(" ".join(words[:-n]), [" ".join(words[-n:])])
               for n in range(1, min(4, len(words)))]
    if len(words) > 1 and words[-1].lower() == "city":
        splits.append((" ".join(words[:-1]), []))
    return splits


def geocode(location: str) -> dict[str, Any] | None:
    """Most populous place matching the name and any state/country."""
    for name, qualifiers in _name_splits(location):
        matches = [p for p in _search_places(name)
                   if all(_in_region(p, q) for q in qualifiers)]
        if matches:
            return max(matches, key=lambda p: p.get("population") or 0)
    return None


# -------------------------------------------------------------- forecast ---

_WMO = {0: "clear", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
        45: "fog", 48: "freezing fog", 51: "light drizzle", 53: "drizzle",
        55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
        61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain",
        67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow",
        77: "snow grains", 80: "light showers", 81: "showers",
        82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
        95: "thunderstorm", 96: "thunderstorm with hail",
        99: "thunderstorm with hail"}


def _fetch_forecast(place: dict[str, Any]) -> dict[str, Any]:
    params = {
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "timezone": "auto",
        "forecast_days": FORECAST_DAYS,
        "current": "temperature_2m,apparent_temperature,weather_code,"
                   "wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,wind_speed_10m_max",
        "hourly": "temperature_2m,precipitation_probability,weather_code",
    }
    if place.get("country_code") in _FAHRENHEIT_COUNTRIES:
        params.update(temperature_unit="fahrenheit", wind_speed_unit="mph")
    return _get_json(FORECAST_URL, params)


def _place_and_forecast(location: str) -> tuple[dict[str, Any] | None, bool]:
    """({"place", "forecast"} or None, served_from_cache)."""
    hit = mw._cache_get(CACHE_KIND, location)
    if hit is not None:
        return hit, True
    place = geocode(location)
    if place is None:
        return None, False
    data = {"place": place, "forecast": _fetch_forecast(place)}
    try:
        mw._cache_put(CACHE_KIND, location, data)
    except OSError as e:
        logger.warning("weather cache write failed: %s", e)
    return data, False


def _temp(value: float, unit: str) -> str:
    return f"{round(value)}{unit}"


def _rain(probability: float | None) -> str:
    return "" if probability is None else f", precip chance {probability}%"


def _day_line(forecast: dict[str, Any], i: int) -> str:
    daily, units = forecast["daily"], forecast["daily_units"]
    deg = units["temperature_2m_max"]
    wind = units["wind_speed_10m_max"].replace("mp/h", "mph")
    return (f"{_WMO.get(daily['weather_code'][i], 'unknown')}, "
            f"high {_temp(daily['temperature_2m_max'][i], deg)} / "
            f"low {_temp(daily['temperature_2m_min'][i], deg)}"
            f"{_rain(daily['precipitation_probability_max'][i])}, "
            f"wind up to {round(daily['wind_speed_10m_max'][i])} {wind}")


def _tonight_line(forecast: dict[str, Any], day: date) -> str:
    """Summarise 18:00 to 06:00; the daily low is usually this morning's."""
    hourly = forecast["hourly"]
    start = f"{day.isoformat()}T18:00"
    end = f"{(day + timedelta(days=1)).isoformat()}T06:00"
    idx = [i for i, t in enumerate(hourly["time"]) if start <= t <= end]
    temps = [hourly["temperature_2m"][i] for i in idx]
    chances = [hourly["precipitation_probability"][i] for i in idx
               if hourly["precipitation_probability"][i] is not None]
    deg = forecast["daily_units"]["temperature_2m_max"]
    worst = max(hourly["weather_code"][i] for i in idx)
    return (f"{_WMO.get(worst, 'unknown')}, {_temp(max(temps), deg)} falling "
            f"to {_temp(min(temps), deg)}"
            f"{_rain(max(chances, default=None))} (6pm to 6am)")


def _current_line(forecast: dict[str, Any]) -> str:
    current, units = forecast["current"], forecast["current_units"]
    deg = units["temperature_2m"]
    wind = units["wind_speed_10m"].replace("mp/h", "mph")
    return (f"Now ({current['time'][11:]} local): "
            f"{_temp(current['temperature_2m'], deg)}, feels like "
            f"{_temp(current['apparent_temperature'], deg)}, "
            f"{_WMO.get(current['weather_code'], 'unknown')}, wind "
            f"{round(current['wind_speed_10m'])} {wind}.")


def _build_record(intent: WeatherIntent, data: dict[str, Any],
                  local_today: date) -> dict[str, str] | None:
    place, forecast = data["place"], data["forecast"]
    weekday = local_today.weekday()
    offset = int(intent.day == "tomorrow")
    if intent.day in _WEEKDAYS:
        offset = (_WEEKDAYS.index(intent.day) - weekday) % 7
    elif intent.day == "weekend":
        offset = max(5 - weekday, 0)  # on a Sunday, what is left of it
    target = intent.target or local_today + timedelta(days=offset)
    dates = forecast["daily"]["time"]
    if target < local_today or target.isoformat() not in dates:
        return None
    first = dates.index(target.isoformat())

    parts = [place["name"], place.get("admin1"), place.get("country")]
    name = ", ".join(dict.fromkeys(p for p in parts if p))
    facts = []
    if intent.day in ("week", "weekend"):
        days = WEEK_DAYS if intent.day == "week" else 7 - target.weekday()
        last = min(first + days, len(dates))
        when = f"{dates[first]} to {dates[last - 1]}"
        lines = [f"{date.fromisoformat(dates[i]):%a} {dates[i]}: "
                 f"{_day_line(forecast, i)}." for i in range(first, last)]
        summary, facts = lines[0], lines[1:]
    else:
        label = {"today": "today, ", "tonight": "tonight, ",
                 "tomorrow": "tomorrow, "}.get(intent.day, "")
        when = f"{label}{target:%a} {target.isoformat()}"
        line = (_tonight_line(forecast, target) if intent.day == "tonight"
                else _day_line(forecast, first))
        summary = f"{name} on {target.isoformat()}: {line}."
        if target == local_today:
            facts = [_current_line(forecast)]

    return {
        "title": f"Weather in {name}: {when}",
        "url": f"{DOCS_URL}?latitude={place['latitude']:.4f}"
               f"&longitude={place['longitude']:.4f}",
        "snippet": summary,
        "key_facts": " ".join(facts + [ATTRIBUTION]),
        "sub_query": f"weather {name} {when}",
    }


def _fit_budget(payload: dict[str, Any]) -> None:
    """Drop the furthest week days first so the nearer ones stay whole."""
    record = payload["records"][0]
    facts = record["key_facts"].removesuffix(ATTRIBUTION).strip()
    days = re.split(r"(?<=\.) (?=[A-Z][a-z]{2} \d{4}-)", facts)
    while (len(days) > 1
           and mw.est_tokens(json.dumps(payload)) > mw.TOKEN_BUDGET):
        days.pop()
        record["key_facts"] = " ".join(days + [ATTRIBUTION])
    mw._enforce_budget(payload)


def lookup(question: str,
           now: datetime | None = None) -> dict[str, Any] | None:
    """Answer a weather question in the shape of middleware.run().

    Returns None, and never raises, when the normal search should handle
    the question. `now` must be timezone-aware when given.
    """
    started = time.perf_counter()
    try:
        intent = detect(question, today=now.date() if now else None)
        if intent is None:
            return None
        data, cache_hit = _place_and_forecast(intent.location)
        if data is None:
            return None
        zone = ZoneInfo(data["forecast"]["timezone"])
        local_today = (now.astimezone(zone) if now
                       else datetime.now(zone)).date()
        record = _build_record(intent, data, local_today)
        if record is None:
            return None
        payload = {"question": question, "records": [record]}
        _fit_budget(payload)
        total_ms = round((time.perf_counter() - started) * 1000, 1)
        return {
            "question": question,
            "cache_hit": cache_hit,
            "sub_queries": [record["sub_query"]],
            "planner": {"mode": "weather", "planner_ms": 0.0},
            "payload": payload,
            "payload_tokens_est": mw.est_tokens(json.dumps(payload)),
            "n_records": len(payload["records"]),
            "primary_engine": "open-meteo",
            "tier": tiers.current_tier(),
            "assist": None,
            "engine_served": {"open-meteo": 1},
            "source_stats": {},
            "timings": {"total_ms": total_ms},
        }
    except Exception as e:  # a weather failure must never break a search
        logger.warning("weather lookup failed, using web search: %s: %s",
                       type(e).__name__, e)
        return None
