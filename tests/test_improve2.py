"""
Unit tests for the round-2 improvement fixes (IMPROVEMENT-LOOP.md):
Wikipedia lead extracts, the wiki-source ranking bonus inputs, and
the short-headword title demotion. Deterministic, no network
(httpx is monkeypatched where needed).

Run: python3 -m unittest test_improve2 -v   (from tests/, or discover)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import extract as E
from thrifty_search import middleware as MW


class TestWikiExtract(unittest.TestCase):
    def test_parse_extract(self):
        class FakeResp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"query": {"pages": {"123": {
                    "title": "Jane Austen",
                    "extract": "Jane Austen was an English writer "
                               "known for her six novels."}}}}

        orig = MW.httpx.get
        MW.httpx.get = lambda *a, **k: FakeResp()
        try:
            out = MW.wiki_extract("Jane Austen")
        finally:
            MW.httpx.get = orig
        self.assertIn("English writer", out)

    def test_missing_page_returns_empty(self):
        class FakeResp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"query": {"pages": {"-1": {"title": "Nope"}}}}

        orig = MW.httpx.get
        MW.httpx.get = lambda *a, **k: FakeResp()
        try:
            self.assertEqual(MW.wiki_extract("Nope"), "")
        finally:
            MW.httpx.get = orig

    def test_opensearch_parse(self):
        class FakeResp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return ["pride and prejudice",
                        ["Pride and Prejudice", "Jane Austen"],
                        ["1813 novel by Jane Austen", "English writer"],
                        ["https://en.wikipedia.org/wiki/Pride_and_Prejudice",
                         "https://en.wikipedia.org/wiki/Jane_Austen"]]

        orig = MW.httpx.get
        MW.httpx.get = lambda *a, **k: FakeResp()
        try:
            out = MW.search_wikipedia_titles("Pride and Prejudice")
        finally:
            MW.httpx.get = orig
        self.assertEqual(out[0]["title"], "Pride and Prejudice")
        self.assertEqual(out[1]["url"],
                         "https://en.wikipedia.org/wiki/Jane_Austen")

    def test_wiki_title_from_url(self):
        self.assertEqual(
            MW._wiki_title("https://en.wikipedia.org/wiki/Mona_Lisa"),
            "Mona Lisa")
        self.assertEqual(
            MW._wiki_title("https://en.m.wikipedia.org/wiki/Pope_Leo_XIV"),
            "Pope Leo XIV")
        self.assertEqual(MW._wiki_title("https://www.bbc.com/news"), "")


class TestShortHeadword(unittest.TestCase):
    def test_numeral_trap_demoted(self):
        self.assertLess(E.title_adjust(
            "3 - Wikipedia",
            "What are the three primary colours of light?"), 0)

    def test_subject_short_title_kept(self):
        self.assertEqual(E.title_adjust(
            "CO - Wikipedia", "What does CO stand for in chemistry?"),
            0.0)

    def test_pi_kept(self):
        self.assertEqual(E.title_adjust(
            "Pi - Wikipedia", "What is the value of pi in mathematics?"),
            0.0)

    def test_longer_headword_untouched(self):
        self.assertEqual(E.title_adjust(
            "Force - Wikipedia",
            "Which force keeps the planets in orbit around the Sun?"),
            0.0)


class TestIncumbentScoring(unittest.TestCase):
    def test_role_flag_set(self):
        self.assertTrue(E.question_shape(
            "Who is the Chancellor of Germany?")["role"])
        self.assertTrue(E.question_shape(
            "Who is the current Pope of the Catholic Church?")["role"])
        self.assertFalse(E.question_shape(
            "What is the capital of France?")["role"])

    def test_incumbent_sentence_outranks_history(self):
        q = "Who is the Chancellor of Germany?"
        shape = E.question_shape(q)
        kws = {"chancellor", "germany"}
        hist = E.score_sentence(
            "Ten people have served as chancellor of the Federal "
            "Republic of Germany, the first being Konrad Adenauer "
            "from 1949 to 1963.", shape, kws)
        inc = E.score_sentence(
            "The incumbent chancellor is Friedrich Merz, who took "
            "office in May 2025.", shape, kws)
        self.assertGreater(inc, hist)

    def test_answer_sentences_prefers_incumbent(self):
        text = ("Ten people have served as chancellor of Germany, the "
                "first being Konrad Adenauer from 1949 to 1963. "
                "The office was created in 1949 in West Germany. "
                "The incumbent chancellor is Friedrich Merz, who took "
                "office on 6 May 2025 after the election.")
        out = E.answer_sentences(text, "Who is the Chancellor of "
                                 "Germany?", "Chancellor of Germany",
                                 limit=200, max_sentences=1)
        self.assertIn("Merz", out)


class TestAnswerSentencesDepth(unittest.TestCase):
    def test_three_sentences_when_limit_allows(self):
        text = ("Alpha beta gamma delta epsilon zeta eta theta. "
                "The tower is 632 metres tall and stands in Shanghai. "
                "It was completed in 2015 after years of building work. "
                "The tower has 128 floors above the ground level here.")
        out = E.answer_sentences(
            text, "How tall is the Shanghai Tower in metres?",
            "Shanghai Tower height", limit=560, max_sentences=3)
        self.assertIn("632 metres", out)
        self.assertGreaterEqual(out.count("."), 2)


if __name__ == "__main__":
    unittest.main()
