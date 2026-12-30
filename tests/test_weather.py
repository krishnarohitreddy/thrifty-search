"""
Unit tests for weather.py and its web_search routing. All HTTP is faked.
"""
import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import httpx

from thrifty_search import fallback
from thrifty_search import server
from thrifty_search import weather as W

TODAY = date(2026, 12, 28)
NOW = datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc)


def place(name, admin1, country, code, population=0, lat=33.1976,
          lon=-96.6153):
    return {"name": name, "admin1": admin1, "country": country,
            "country_code": code, "population": population,
            "latitude": lat, "longitude": lon}


MCKINNEY_TX = place("McKinney", "Texas", "United States", "US", 162898)
MCKINNEY_AR = place("McKinney", "Arkansas", "United States", "US")
LONDON_GB = place("London", "England", "United Kingdom", "GB", 8961989)
LONDON_ON = place("London", "Ontario", "Canada", "CA", 422324)
PLACES = {"mckinney": [MCKINNEY_AR, MCKINNEY_TX],
          "london": [LONDON_GB, LONDON_ON]}


def forecast(fahrenheit):
    deg = "\u00b0F" if fahrenheit else "\u00b0C"
    wind = "mp/h" if fahrenheit else "km/h"
    days = [TODAY + timedelta(days=i) for i in range(16)]
    hours = [f"{d.isoformat()}T{h:02d}:00" for d in days for h in range(24)]
    return {
        "timezone": "America/Chicago",
        "current_units": {"temperature_2m": deg, "wind_speed_10m": wind},
        "current": {"time": "2026-12-28T12:00", "temperature_2m": 56.5,
                    "apparent_temperature": 48.5, "weather_code": 0,
                    "wind_speed_10m": 9.9},
        "daily_units": {"temperature_2m_max": deg,
                        "wind_speed_10m_max": wind},
        "daily": {"time": [d.isoformat() for d in days],
                  "weather_code": [2] * 16,
                  "temperature_2m_max": [60 + i for i in range(16)],
                  "temperature_2m_min": [30 + i for i in range(16)],
                  "precipitation_probability_max": [10] * 16,
                  "wind_speed_10m_max": [14] * 16},
        "hourly": {"time": hours,
                   "temperature_2m": [40] * len(hours),
                   "precipitation_probability": [20] * len(hours),
                   "weather_code": [3] * len(hours)},
    }


class FakeHttp:
    def __init__(self):
        self.calls = []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params, headers, timeout))
        if url == W.GEOCODE_URL:
            body = {"results": PLACES.get(params["name"].lower(), [])}
        else:
            body = forecast("temperature_unit" in params)
        return httpx.Response(200, json=body,
                              request=httpx.Request("GET", url))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.http = FakeHttp()
        for patcher in (
                mock.patch.object(W.mw, "CACHE_DIR", self.tmp),
                mock.patch.object(W.mw, "TOKEN_BUDGET", 800),
                mock.patch.object(W.httpx, "get", self.http),
                mock.patch.dict(os.environ, {
                    "THRIFTY_SEARCH_LOG": str(self.tmp / "log.jsonl")})):
            patcher.start()
            self.addCleanup(patcher.stop)


class TestDetect(unittest.TestCase):
    def check(self, question, location, day, target=None):
        self.assertEqual(W.detect(question, today=TODAY),
                         W.WeatherIntent(location, day, target), question)

    def test_natural_phrasings(self):
        self.check("weather today in McKinney", "McKinney", "today")
        self.check("McKinney Texas weather today December 28",
                   "McKinney Texas", "date", TODAY)
        self.check("will it rain in Hyderabad tomorrow?", "Hyderabad",
                   "tomorrow")
        self.check("temperature in London", "London", "today")
        self.check("What is the current temperature in McKinney TX today?",
                   "McKinney TX", "today")
        self.check("What's the weather like in Paris tonight?", "Paris",
                   "tonight")
        self.check("London weather this week", "London", "week")
        self.check("today's weather in St. Louis", "St Louis", "today")
        self.check("weather McKinney, TX 75070", "McKinney, TX", "today")
        self.check("weather in Gary IN", "Gary IN", "today")
        self.check("how hot is it in Phoenix right now", "Phoenix", "today")

    def test_explicit_dates(self):
        self.check("weather in London on 2026-12-30", "London", "date",
                   date(2026, 12, 30))
        self.check("London weather 3rd January", "London", "date",
                   date(2027, 1, 3))

    def test_not_live_weather(self):
        for question in (
                "how does weather forecasting work",
                "Weather Underground history",
                "best temperature to roast chicken",
                "What is the SI unit of temperature?",
                "What was the weather in London yesterday?",
                "weather in London on December 1",
                "weather in London on December 28, 1990",
                "average temperature in London in December",
                "weather in Paris in 1987",
                "weather in London in May",
                "weather in London on March 15",
                "oven temperature",
                "room temperature",
                "temperature of the Sun's surface",
                "cold weather clothing",
                "severe weather today",
                "Why does the temperature usually drop at night?",
                "weather today",
                "sales forecast for Tesla today"):
            self.assertIsNone(W.detect(question, today=TODAY), question)

    def test_time_sensitive_covers_declined_questions(self):
        self.assertTrue(W.is_time_sensitive("weather today"))
        self.assertTrue(W.is_time_sensitive("London weather this weekend"))
        self.assertFalse(W.is_time_sensitive("how does weather work"))


class TestLookup(Base):
    def record(self, question):
        return W.lookup(question, now=NOW)["payload"]["records"][0]

    def test_us_place_uses_state_qualifier_and_fahrenheit(self):
        rec = self.record("McKinney Texas weather today December 28")
        self.assertIn("McKinney, Texas, United States", rec["title"])
        self.assertIn("2026-12-28", rec["title"])
        self.assertIn("high 60\u00b0F / low 30\u00b0F", rec["snippet"])
        self.assertIn("14 mph", rec["snippet"])
        self.assertIn("Now (12:00 local): 56\u00b0F", rec["key_facts"])
        self.assertIn("Open-Meteo", rec["key_facts"])
        self.assertEqual(set(rec), {"title", "url", "snippet", "key_facts",
                                    "sub_query"})

    def test_abbreviation_and_other_state(self):
        self.assertIn("Texas", self.record("weather in McKinney TX")["title"])
        self.assertIn("Arkansas",
                      self.record("weather in McKinney, AR")["title"])

    def test_metric_outside_us_and_population_pick(self):
        rec = self.record("will it rain in London tomorrow?")
        self.assertIn("England", rec["title"])
        self.assertIn("tomorrow, Tue 2026-12-29", rec["title"])
        self.assertIn("\u00b0C", rec["snippet"])
        self.assertIn("km/h", rec["snippet"])
        self.assertIn("Ontario",
                      self.record("weather in London Canada")["title"])

    def test_tonight_uses_overnight_hours(self):
        rec = self.record("weather in London tonight")
        self.assertIn("40\u00b0C falling to 40\u00b0C", rec["snippet"])

    def test_week_and_token_budget(self):
        full = W.lookup("weather in London this week", now=NOW)
        rec = full["payload"]["records"][0]
        self.assertIn("2027-01-03", rec["key_facts"])
        with mock.patch.object(W.mw, "TOKEN_BUDGET", 200):
            small = W.lookup("weather in London this week", now=NOW)
        self.assertLessEqual(small["payload_tokens_est"], 200)
        facts = small["payload"]["records"][0]["key_facts"]
        self.assertNotIn("2027-01-03", facts)
        self.assertTrue(facts.endswith(W.ATTRIBUTION))

    def test_https_generic_agent_and_timeout(self):
        self.record("weather in London")
        for url, _, headers, timeout in self.http.calls:
            self.assertTrue(url.startswith("https://"))
            self.assertEqual(headers, {"User-Agent": "thrifty-search"})
            self.assertEqual(timeout, W.TIMEOUT_S)

    def test_unknown_place_or_region_returns_none(self):
        self.assertIsNone(W.lookup("weather in Zzqxv", now=NOW))
        self.assertIsNone(W.lookup("weather in London Texas", now=NOW))

    def test_network_and_parse_errors_return_none(self):
        for failure in (httpx.ConnectTimeout("slow"), ValueError("bad json")):
            with mock.patch.object(W.httpx, "get", side_effect=failure):
                self.assertIsNone(W.lookup("weather in London", now=NOW))

    def test_cached_forecast_rolls_over_at_local_midnight(self):
        self.record("weather in London today")
        later = NOW + timedelta(days=1)
        res = W.lookup("weather in London today", now=later)
        self.assertTrue(res["cache_hit"])
        self.assertIn("2026-12-29", res["payload"]["records"][0]["title"])


class TestWebSearchRouting(Base):
    FALLBACK = {"question": "x", "payload": {"records": []},
                "cache_hit": False, "payload_tokens_est": 1, "n_records": 0,
                "sub_queries": [], "planner": {}, "timings": {}}

    def setUp(self):
        super().setUp()
        # the stubbed search finds nothing, which would start the backup
        patcher = mock.patch.object(fallback, "_backup_search",
                                    return_value=([], None, []))
        patcher.start()
        self.addCleanup(patcher.stop)
        bing = mock.patch.object(fallback, "_bing", return_value=[])
        bing.start()
        self.addCleanup(bing.stop)

    def test_weather_answer_is_logged_and_skips_search(self):
        with mock.patch.object(W, "lookup",
                               lambda q, lookup=W.lookup: lookup(q, now=NOW)), \
                mock.patch.object(server.mw, "run") as run:
            out = json.loads(server.web_search("weather in London"))
        run.assert_not_called()
        self.assertIn("open-meteo.com", out["records"][0]["url"])
        entry = json.loads((self.tmp / "log.jsonl").read_text())
        self.assertEqual(entry["response"], out)

    def test_failed_weather_falls_back_without_q_cache(self):
        with mock.patch.object(server.mw, "run",
                               return_value=self.FALLBACK) as run:
            server.web_search("weather today in Zzqxv")
        run.assert_called_once_with("weather today in Zzqxv",
                                    use_cache=False)

    def test_ordinary_question_keeps_cache(self):
        with mock.patch.object(server.mw, "run",
                               return_value=self.FALLBACK) as run:
            server.web_search("how does weather forecasting work")
        run.assert_called_once_with("how does weather forecasting work",
                                    use_cache=True)
        self.assertEqual(self.http.calls, [])

    def test_weather_cache_expires_after_15_minutes(self):
        W.lookup("weather in London", now=NOW)
        entry = next(self.tmp.glob("wx_*.json"))
        old = time.time() - 16 * 60
        os.utime(entry, (old, old))
        self.assertFalse(W.lookup("weather in London", now=NOW)["cache_hit"])
        self.assertEqual(server.TTL_SECONDS["wx"], 15 * 60)


if __name__ == "__main__":
    unittest.main()
