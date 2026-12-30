"""
Unit tests for the round-1 improvement fixes (IMPROVEMENT-LOOP.md):
Wikipedia full-text supplement + merge, title-vs-entity adjustment,
the round-1 collision additions, the how-many / what-are scaffolding,
and the full-question rider for LLM/file plans.
All deterministic, no network (httpx is monkeypatched where needed).

Run: python3 -m unittest test_improve1 -v   (from tests/, or discover)
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import extract as E
from thrifty_search import middleware as MW
from thrifty_search import planner as P


class TestWikipediaFulltext(unittest.TestCase):
    def test_parse_and_strip(self):
        class FakeResp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"query": {"search": [
                    {"title": "Nile",
                     "snippet": "the <span class='searchmatch'>Nile</span>"
                                " flows through Egypt &amp; Sudan"},
                    {"title": "River",
                     "snippet": "A river is a natural flow"}]}}

        orig = MW.httpx.get
        MW.httpx.get = lambda *a, **k: FakeResp()
        try:
            out = MW.search_wikipedia_fulltext("river flows through Egypt")
        finally:
            MW.httpx.get = orig
        self.assertEqual(out[0]["title"], "Nile")
        self.assertEqual(out[0]["url"],
                         "https://en.wikipedia.org/wiki/Nile")
        self.assertNotIn("<span", out[0]["snippet"])
        self.assertIn("Egypt & Sudan", out[0]["snippet"])

    def test_search_all_merges_and_dedupes(self):
        bing = [{"title": "River", "url": "https://en.wikipedia.org/wiki/River",
                 "snippet": "generic"}]
        wiki = [{"title": "River", "url": "https://en.wikipedia.org/wiki/River",
                 "snippet": "generic"},
                {"title": "Nile", "url": "https://en.wikipedia.org/wiki/Nile",
                 "snippet": "flows through Egypt"}]
        orig_b, orig_w = MW._search_cached, MW._wiki_cached
        MW._search_cached = lambda q: list(bing)
        MW._wiki_cached = lambda q: list(wiki)
        try:
            merged = MW._search_all("river flows through Egypt", fact=True)
            plain = MW._search_all("river flows through Egypt", fact=False)
        finally:
            MW._search_cached, MW._wiki_cached = orig_b, orig_w
        self.assertEqual([r["title"] for r in merged], ["River", "Nile"])
        self.assertEqual([r["title"] for r in plain], ["River"])


class TestTitleAdjust(unittest.TestCase):
    def test_partial_entity_title_demoted(self):
        adj = E.title_adjust("Mona - Wikipedia",
                             "Who painted the Mona Lisa?")
        self.assertLess(adj, 0)

    def test_full_entity_title_boosted(self):
        adj = E.title_adjust("Mona Lisa - Wikipedia",
                             "Who painted the Mona Lisa?")
        self.assertGreater(adj, 0)

    def test_berlin_wall_partial_demoted(self):
        self.assertLess(E.title_adjust(
            "Berlin - Wikipedia",
            "In what year did the Berlin Wall fall?"), 0)
        self.assertGreater(E.title_adjust(
            "Berlin Wall - Wikipedia",
            "In what year did the Berlin Wall fall?"), 0)

    def test_french_language_partial_demoted(self):
        self.assertLess(E.title_adjust(
            "French language - Wikipedia",
            "In what year did the French Revolution begin?"), 0)

    def test_no_span_no_effect(self):
        self.assertEqual(E.title_adjust(
            "Canberra - Wikipedia",
            "What is the capital of Australia?"), 0.0)
        self.assertEqual(E.title_adjust("", "Who painted the Mona Lisa?"),
                         0.0)


class TestRound1Collisions(unittest.TestCase):
    def test_fast_com_speed_of_light(self):
        self.assertLess(E.rank_adjust(
            "https://fast.com/", "What is the speed of light in a vacuum?"),
            0)
        self.assertEqual(E.rank_adjust(
            "https://fast.com/", "How do I test my internet speed?"), 0.0)

    def test_gasbuddy_science_gas(self):
        self.assertLess(E.rank_adjust(
            "https://www.gasbuddy.com/",
            "Which gas do plants absorb from the air?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.gasbuddy.com/", "Where are the cheapest gas prices "
            "near me?"), 0.0)

    def test_super_com_super_bowl(self):
        self.assertLess(E.rank_adjust(
            "https://www.super.com/",
            "The Super Bowl is the championship game of which sport?"), 0)

    def test_chiefs_chief_executive(self):
        self.assertLess(E.rank_adjust(
            "https://www.chiefs.com/",
            "Who is the chief executive officer of Microsoft?"), 0)

    def test_oracle_java_island(self):
        self.assertLess(E.rank_adjust(
            "https://www.oracle.com/java/",
            "Java is an island in which country?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.oracle.com/java/",
            "Where can I download Java for software development?"), 0.0)

    def test_amazon_prime_minister(self):
        self.assertLess(E.rank_adjust(
            "https://www.amazon.com/",
            "Who is the Prime Minister of the United Kingdom?"), 0)

    def test_baike_current(self):
        self.assertLess(E.rank_adjust(
            "https://baike.baidu.com/item/current",
            "What is the current capital of Australia?"), 0)


class TestPlannerScaffolds(unittest.TestCase):
    def test_how_many_stripped(self):
        subs = P.plan_rules(
            "How many players does a football (soccer) team have on the "
            "field at once?")
        self.assertTrue(any("players" in s and not s.lower().startswith(
            "how many") for s in subs), subs)
        self.assertTrue(all(len(s.split()) >= 2 for s in subs))

    def test_how_many_mercury(self):
        subs = P.plan_rules(
            "How many Earth days does Mercury take to orbit the Sun?")
        self.assertTrue(any("Mercury" in s and "orbit" in s
                            for s in subs), subs)

    def test_what_are_the_stripped(self):
        subs = P.plan_rules("What are the three primary colours of light?")
        self.assertIn("three primary colours of light", subs)


class TestRider(unittest.TestCase):
    def _plan_with_file(self, plans, question):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(plans, f)
        old = {k: os.environ.get(k) for k in
               ("LLM_PLANNER_MODE", "LLM_PLANNER_PLANS_FILE")}
        os.environ["LLM_PLANNER_MODE"] = "file"
        os.environ["LLM_PLANNER_PLANS_FILE"] = path
        try:
            return P.plan(question)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            os.unlink(path)

    def test_rider_appended_to_file_plan(self):
        q = "What is the capital of Australia?"
        res = self._plan_with_file({q: ["capital city Australia"]}, q)
        self.assertEqual(res["mode"], "file")
        self.assertIn("What is the capital of Australia",
                      res["sub_queries"])

    def test_rider_not_duplicated(self):
        q = "What is the capital of Australia?"
        res = self._plan_with_file(
            {q: ["capital city Australia",
                 "What is the capital of Australia"]}, q)
        self.assertEqual(
            res["sub_queries"].count("What is the capital of Australia"), 1)

    def test_rider_skipped_when_full(self):
        q = "What is the capital of Australia?"
        res = self._plan_with_file(
            {q: ["capital city Australia", "Australia capital city",
                 "Canberra Australia", "Australia seat of government"]}, q)
        self.assertEqual(len(res["sub_queries"]), 4)
        self.assertNotIn("What is the capital of Australia",
                         res["sub_queries"])


if __name__ == "__main__":
    unittest.main()
