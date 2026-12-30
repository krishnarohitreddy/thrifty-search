"""
Unit tests for the live paths (news.py, instant.py), the coding source and
the relevance/planner fixes for everyday questions. All HTTP is faked.
"""
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import httpx

from thrifty_search import coding, extract, instant, live, news, planner
from thrifty_search import middleware as mw
from thrifty_search import relevance, router, server

TODAY = date(2026, 12, 28)
NOW = datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc)


def rss(*items):
    body = "".join(
        f"<item><title>{t}</title><link>{u}</link>"
        f"<description><![CDATA[<p>About {t}</p>]]></description>"
        f"<pubDate>{d}</pubDate></item>" for t, u, d in items)
    return (f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0">'
            f"<channel>{body}</channel></rss>").encode()


FRESH = "Mon, 28 Dec 2026 10:00:00 GMT"
STALE = "Mon, 01 Jun 2026 10:00:00 GMT"


def response(url, content=b"", payload=None, status=200):
    if payload is not None:
        content = json.dumps(payload).encode()
    return httpx.Response(status, content=content,
                          request=httpx.Request("GET", url))


class TempCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(mw, "CACHE_DIR", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)


class TestNewsIntent(unittest.TestCase):
    def test_general_and_topic_questions(self):
        cases = {
            "top news headlines today December 28 2026": "",
            "whats on news today?": "",
            "What's in the news?": "",
            "AI news today": "ai",
            "latest news on Cuba": "cuba",
            "tech news this week": "tech",
            "latest headlines on climate change": "climate change",
        }
        for question, topic in cases.items():
            with self.subTest(question):
                intent = news.detect(question, today=TODAY)
                self.assertIsNotNone(intent)
                self.assertEqual(intent.topic, topic)

    def test_questions_that_are_not_live_news(self):
        for question in (
                "how do newspapers work", "history of BBC News",
                "What is fake news?", "News Corp stock price today",
                "news headlines March 3 2024", "latest Fox News",
                "how to write a news headline", "good news today"):
            with self.subTest(question):
                self.assertIsNone(news.detect(question, today=TODAY))


class TestFeedParsing(unittest.TestCase):
    def test_reads_https_items_and_strips_markup(self):
        items = news.parse_feed(
            rss(("One", "https://x.test/1", FRESH),
                ("Plain", "http://x.test/2", FRESH),
                ("Undated", "https://x.test/3", "soon")), "X")
        self.assertEqual([i.title for i in items], ["One"])
        self.assertEqual(items[0].summary, "About One")

    def test_rejects_entity_expansion_and_oversize(self):
        bomb = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]>'
                b"<rss><channel><item><title>&a;</title></item></channel>"
                b"</rss>")
        for raw in (bomb, bomb.decode().encode("utf-16"),
                    b"x" * (news.MAX_FEED_BYTES + 1)):
            with self.assertRaises(ValueError):
                news.parse_feed(raw, "X")

    def test_hostile_feed_is_dropped_not_raised(self):
        hostile = (b'<!DOCTYPE rss SYSTEM "http://x.test/evil.dtd">'
                   b"<rss><channel></channel></rss>")
        url = "https://x.test/hostile.xml"
        with mock.patch.object(mw, "_cache_get", return_value=None), \
                mock.patch.object(news.httpx, "get",
                                  return_value=response(url, hostile)):
            self.assertEqual(news._fetch_feed("X", url), ([], False))


class TestNewsLookup(TempCache):
    def fake_get(self, url, **_):
        if "bbci" in url:
            return response(url, rss(
                ("Cuba talks", "https://bbc.test/a?at_medium=RSS", FRESH),
                ("Old story", "https://bbc.test/old", STALE)))
        if "npr" in url:
            return response(url, rss(("Markets", "https://npr.test/b", FRESH)))
        return response(url, status=404)

    def test_top_headlines_with_source_time_and_cache(self):
        with mock.patch.object(news.httpx, "get",
                               side_effect=self.fake_get) as get:
            first = news.lookup("news today", now=NOW)
            calls = get.call_count
            second = news.lookup("news today", now=NOW)
        records = first["payload"]["records"]
        self.assertEqual([r["title"] for r in records],
                         ["Cuba talks", "Markets"])
        self.assertEqual(records[0]["url"], "https://bbc.test/a")
        self.assertEqual(records[0]["key_facts"],
                         "BBC News, published 2026-12-28 10:00 UTC.")
        self.assertEqual(get.call_count, calls)
        self.assertTrue(second["cache_hit"])

    def test_topic_filters_and_survives_a_missing_region_feed(self):
        with mock.patch.object(news.httpx, "get", side_effect=self.fake_get):
            result = news.lookup("latest news on Cuba", now=NOW)
        self.assertEqual([r["title"] for r in result["payload"]["records"]],
                         ["Cuba talks"])

    def test_falls_back_when_feeds_fail_or_nothing_matches(self):
        with mock.patch.object(news.httpx, "get",
                               side_effect=httpx.ConnectError("down")):
            self.assertEqual(news.lookup("news today", now=NOW),
                             {"unmatched": news.UNMATCHED})
        with mock.patch.object(news.httpx, "get", side_effect=self.fake_get):
            self.assertEqual(news.lookup("latest news on Narnia", now=NOW),
                             {"unmatched": news.UNMATCHED})


class TestSections(unittest.TestCase):
    def test_every_section_alias_has_feeds(self):
        self.assertLessEqual(set(news._SECTIONS.values()), set(news.FEEDS))


class TestInstant(TempCache):
    def test_time_uses_the_place_timezone(self):
        place = {"name": "Tokyo", "country": "Japan",
                 "timezone": "Asia/Tokyo"}
        with mock.patch.object(instant.weather, "geocode",
                               return_value=place):
            result = instant.lookup("What time is it in Tokyo?")
        record = result["payload"]["records"][0]
        self.assertEqual(record["title"], "Current time in Tokyo, Japan")
        self.assertIn("UTC+09:00", record["snippet"])

    def test_exchange_rate(self):
        def get(url, **_):
            return response(url, payload={"date": "2026-12-28",
                                          "rates": {"JPY": 170.0}})
        with mock.patch.object(instant.httpx, "get", side_effect=get):
            result = instant.lookup("convert 250 euros to japanese yen")
        self.assertIn("250 EUR = 42,500.0000 JPY",
                      result["payload"]["records"][0]["snippet"])

    def test_latest_version_and_lts(self):
        cycles = [{"cycle": "26", "latest": "26.1.0", "lts": False},
                  {"cycle": "24", "latest": "24.9.0", "lts": "2025-10-28"}]

        def get(url, **_):
            return response(url, payload=cycles)
        with mock.patch.object(instant.httpx, "get", side_effect=get):
            result = instant.lookup("latest stable version of Node.js")
        snippet = result["payload"]["records"][0]["snippet"]
        self.assertIn("26.1.0", snippet)
        self.assertIn("Latest LTS: 24.9.0", snippet)

    def test_other_questions_and_failures_use_search(self):
        with mock.patch.object(instant.httpx, "get",
                               side_effect=httpx.ConnectError("down")) as get:
            for question in (
                    "what time does the bank open in Leeds",
                    "history of the dollar to euro exchange rate",
                    "how to install the latest version of python",
                    "time in the USA"):
                self.assertIsNone(instant.lookup(question), question)
            self.assertEqual(get.call_count, 0)
            self.assertIsNone(instant.lookup("USD to EUR"))


class TestCoding(unittest.TestCase):
    def test_detection_and_keyword_order(self):
        question = "How do I undo my last git commit but keep changes?"
        self.assertTrue(coding.is_coding(question))
        self.assertEqual(coding.keyword_query(question),
                         "git undo last commit keep changes")
        self.assertEqual(planner.plan_rules(question)[0],
                         "git undo last commit")
        for other in ("How do I remove rust from a bike?",
                      "Who created the Python programming language?"):
            self.assertFalse(coding.is_coding(other), other)

    def test_precise_title_beats_popular_off_topic_one(self):
        words = "linux process using port".split()
        popular = {"title": "Non-root process on privileged port in Linux",
                   "score": 527}
        precise = {"title": "Which process is using a port in Linux",
                   "score": 7}
        self.assertGreater(coding._fit(words, precise),
                           coding._fit(words, popular))

    def test_records_carry_the_answer(self):
        def get(url, **_):
            if url.endswith("/answers"):
                return response(url, payload={"items": [{
                    "answer_id": 2, "score": 9,
                    "body": "<p>Use:</p><pre>git reset --soft HEAD~1</pre>",
                    "owner": {"display_name": "Ann"}}]})
            return response(url, payload={"items": [{
                "question_id": 1, "score": 500, "answer_count": 1,
                "title": "Undo last git commit, keep changes",
                "link": "https://stackoverflow.com/q/1"}]})
        with mock.patch.object(coding.httpx, "get", side_effect=get):
            records = coding.stackoverflow_records(
                "How do I undo my last git commit but keep changes?")
        self.assertIn("git reset --soft HEAD~1", records[0]["key_facts"])
        self.assertIn("Ann", records[0]["key_facts"])

    def test_api_failure_gives_no_records(self):
        with mock.patch.object(coding.httpx, "get",
                               side_effect=httpx.ConnectError("down")):
            self.assertEqual(coding.stackoverflow_records(
                "how to reverse a list in python"), [])


class TestRelevanceAndPlanner(unittest.TestCase):
    def test_first_word_junk_is_dropped_only_with_enough_good_results(self):
        question = "How tall is the Shanghai Tower in metres?"
        junk = {"title": "TALL Definition", "snippet": "of great height"}
        good = [{"title": f"Shanghai Tower {i}", "snippet": ""}
                for i in range(3)]
        self.assertEqual(relevance.drop_first_word_junk(
            question, [junk] + good), good)
        self.assertEqual(relevance.drop_first_word_junk(
            question, [junk, good[0]]), [junk, good[0]])

    def test_entity_gets_its_own_sub_query(self):
        subs = planner.plan_rules("How tall is the Shanghai Tower in metres?")
        self.assertEqual(subs[0], "Shanghai Tower")
        self.assertTrue(relevance.names_entity(
            "How tall is the Shanghai Tower?", "Shanghai Tower - Wikipedia"))

    def test_hyphenated_measure_is_recognised(self):
        self.assertTrue(extract.NUMBER_UNIT_RE.search("a 632-meter-tall tower"))

    def test_sub_queries_lead_with_the_name(self):
        cases = {
            "Who is the current prime minister of Japan?":
                "Japan prime minister",
            "history of BBC News": "BBC News history",
            "How much does a Sony WH-1000XM5 cost?": "Sony WH-1000XM5 price",
        }
        for question, first in cases.items():
            self.assertEqual(planner.plan_rules(question)[0], first)


class TestRouter(unittest.TestCase):
    def test_first_claiming_route_wins(self):
        with mock.patch.object(router.weather, "lookup", return_value=None), \
                mock.patch.object(router.news, "lookup",
                                  return_value={"from": "news"}), \
                mock.patch.object(router.instant, "lookup") as later, \
                mock.patch.object(router.mw, "run") as search:
            self.assertEqual(router.answer("news today"), {"from": "news"})
        later.assert_not_called()
        search.assert_not_called()

    def test_unclaimed_volatile_question_skips_the_day_cache(self):
        with mock.patch.object(router.weather, "lookup", return_value=None), \
                mock.patch.object(router.news, "lookup", return_value=None), \
                mock.patch.object(router.instant, "lookup",
                                  return_value=None), \
                mock.patch.object(router.verticals, "lookup",
                                  return_value=None), \
                mock.patch.object(router.mw, "run") as search:
            router.answer("Apple stock price today")
        search.assert_called_once_with("Apple stock price today",
                                       use_cache=False)


class TestServing(unittest.TestCase):
    def test_volatile_questions_skip_the_day_cache(self):
        self.assertTrue(live.is_time_sensitive("Apple stock price today"))
        self.assertFalse(live.is_time_sensitive("How tall is Big Ben?"))

    def test_main_turns_engine_rotation_off(self):
        with mock.patch.object(mw, "_ROTATION_ON", True), \
                mock.patch.object(server.mcp, "run"), \
                mock.patch("sys.argv", ["thrifty-search"]), \
                mock.patch.dict("os.environ", {}, clear=True):
            server.main()
            self.assertFalse(mw._ROTATION_ON)


if __name__ == "__main__":
    unittest.main()
