"""
Regression tests for the fixes from the iterative question batches
(results/iteration-summary.md). All HTTP is faked.
"""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import httpx

from thrifty_search import coding, extract, instant, news, planner, weather
from thrifty_search import middleware as mw

NOW = datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc)


class TestPlannerQueries(unittest.TestCase):
    def test_keywords_replace_a_wordy_question(self):
        subs = planner.plan_rules("What do you call a baby echidna?")
        self.assertEqual(subs[0], "baby echidna")
        self.assertNotIn("What do you call a baby echidna", subs)

    def test_contraction_is_not_read_as_the_who(self):
        subs = planner.plan_rules("Who's the mayor of New York City?")
        self.assertEqual(subs[0], "New York City mayor")

    def test_possessive_office_names_the_owner_first(self):
        subs = planner.plan_rules("Who is Ireland's head of state at the moment?")
        self.assertEqual(subs[0], "Ireland head of state")
        self.assertIn("head of state of Ireland incumbent", subs)

    def test_measure_survives_in_a_later_part(self):
        subs = planner.plan_rules(
            "When was the Eiffel Tower completed and how tall is it?")
        self.assertIn("Eiffel Tower height", subs)

    def test_leading_creation_verb_moves_behind_the_name(self):
        subs = planner.plan_rules(
            "Who designed the Sydney Opera House and what country was he from?")
        self.assertIn("Sydney Opera House designed", subs)

    def test_tool_comparison_keeps_both_sides(self):
        subs = planner.plan_rules(
            "git merge vs git rebase: what's the difference?")
        self.assertEqual(subs[0], "git merge vs git rebase")

    def test_either_or_comparison_splits_the_sides(self):
        subs = planner.plan_rules(
            "Is the Pacific or the Atlantic deeper on average?")
        self.assertEqual(subs[:2], ["Pacific depth", "Atlantic depth"])

    def test_rescue_query_puts_the_subject_first(self):
        self.assertTrue(planner.rescue_query(
            "What is the collective noun for a group of flamingos?"
        ).startswith("flamingos"))


class TestCodingDetection(unittest.TestCase):
    def test_tasks_that_name_no_language(self):
        for question in (
                "How to revert a commit that has already been pushed",
                "How do I see which process is listening on port 8080 on my mac?",
                "What flag makes curl follow redirects?"):
            with self.subTest(question):
                self.assertTrue(coding.is_coding(question))

    def test_everyday_how_to_is_not_coding(self):
        self.assertFalse(coding.is_coding("How do I get tar off my car?"))


class TestLateBatchFixes(unittest.TestCase):
    def test_past_tense_question_is_searched_by_keywords(self):
        subs = planner.plan_rules(
            "What was the original name of New York City under Dutch rule?")
        self.assertTrue(subs[0].startswith("New York City"))

    def test_whats_new_with_is_news_but_new_in_is_not(self):
        intent = news.detect(
            "Can you tell me what's new with the European Union?")
        self.assertEqual(intent.topic, "european union")
        self.assertIsNone(news.detect("What is new with Python 3.14?"))
        self.assertIsNone(news.detect("What is new in Django?"))


class TestLiveRoutes(unittest.TestCase):
    def test_follow_up_why_keeps_the_story_topic(self):
        intent = news.detect(
            "latest news on Cuba strike: why did Trump order it")
        self.assertEqual(intent.topic, "cuba strike")
        self.assertIn("trump", intent.boost)

    def test_news_without_the_word_news(self):
        cases = {
            "What's going on in Ukraine today?": "ukraine",
            "what happened with OpenAI this week": "openai",
            "Any updates on the war in Gaza?": "war gaza",
            "What's the latest on the Russia talks?": "russia talks",
            "What did Trump announce today?": "trump",
        }
        for question, topic in cases.items():
            with self.subTest(question):
                self.assertEqual(news.detect(question).topic, topic)

    def test_background_questions_are_not_news(self):
        for question in ("What happened in the French Revolution?",
                         "What's going on with my code today?",
                         "Why is the sky blue?"):
            with self.subTest(question):
                self.assertIsNone(news.detect(question))

    def test_multi_word_topic_matches_words_and_ranks_the_rest(self):
        def item(title, n):
            return news.Headline(title, f"https://x/{n}", "", "BBC News", NOW)

        feed = [item("Gaza aid arrives", 1), item("War in Gaza goes on", 2),
                item("War film wins prize", 3)]
        with mock.patch.object(news, "_gather", return_value=([[], feed],
                                                              False)):
            found, _ = news.headlines("war gaza", NOW)
        self.assertEqual([h.title for h in found],
                         ["War in Gaza goes on", "Gaza aid arrives"])

    def test_reversed_exchange_rate_wording(self):
        rates = {"rates": {"JPY": 150.0}, "date": "2026-12-28"}
        with mock.patch.object(instant, "_cached_json",
                               return_value=(rates, False)):
            result = instant.lookup("How many Japanese yen is 250 US dollars?")
        self.assertIn("250 USD = 37,500.0000 JPY",
                      result["payload"]["records"][0]["snippet"])

    def test_umbrella_question_is_a_weather_question(self):
        intent = weather.detect("Do I need an umbrella in London today?")
        self.assertEqual(intent.location, "London")


class TestWikipedia(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(mw, "CACHE_DIR", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(mw._WIKI_DOWN_UNTIL.__setitem__, 0, 0.0)
        mw._WIKI_DOWN_UNTIL[0] = 0.0

    @staticmethod
    def reply(status, payload=None, headers=None):
        return httpx.Response(
            status, json=payload or {}, headers=headers,
            request=httpx.Request("GET", "https://en.wikipedia.org/w/api.php"))

    def test_search_returns_leads_in_one_call_and_caches_them(self):
        pages = {"query": {"pages": {
            "2": {"index": 2, "title": "Jollof rice", "extract": "A dish."},
            "1": {"index": 1, "title": "Thieboudienne",
                  "extract": "The national dish of Senegal."}}}}
        with mock.patch.object(mw.httpx, "get",
                               return_value=self.reply(200, pages)) as get:
            found = mw._wiki_cached("Senegal national dish")
            lead = mw._extract_cached("Thieboudienne")
        self.assertEqual(get.call_count, 1)
        self.assertEqual([r["title"] for r in found],
                         ["Thieboudienne", "Jollof rice"])
        self.assertEqual(lead, "The national dish of Senegal.")

    def test_throttled_search_is_not_cached_and_not_retried(self):
        throttled = self.reply(429, headers={"Retry-After": "58"})
        with mock.patch.object(mw.httpx, "get",
                               return_value=throttled) as get:
            self.assertEqual(mw._wiki_cached("tittle"), [])
        self.assertEqual(get.call_count, 1)
        self.assertIsNone(mw._cache_get("sq", "wiki:tittle"))


class TestSearchPool(unittest.TestCase):
    def test_bing_is_asked_for_strict_safesearch(self):
        with mock.patch.object(mw.httpx, "get") as get:
            get.return_value.text = ""
            mw.search_bing("Berkshire Hathaway CEO")
        self.assertEqual(get.call_args.kwargs["params"]["adlt"], "strict")

    def test_first_word_junk_is_detected(self):
        junk = [[{"title": "National Car Rental", "url": "https://a",
                  "snippet": "Rent a car."}]]
        self.assertTrue(mw._pool_is_junk(["national", "dish", "senegal"],
                                         junk))

    def test_possessive_office_question_is_a_role_question(self):
        self.assertTrue(
            extract.question_shape("who is mexico's president")["role"])


if __name__ == "__main__":
    unittest.main()
