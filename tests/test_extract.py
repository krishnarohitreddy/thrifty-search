"""
Unit tests for extract.py — the intake/extraction layer: question
shape, answer-sentence scoring, snippet-as-source, dictionary demotion,
the brand-collision table, and the authoritative-source boost.
All deterministic, no network.

Run: python3 -m unittest test_extract -v   (from tests/, or discover)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import extract as E


class TestQuestionShape(unittest.TestCase):
    def test_measure_shape(self):
        s = E.question_shape("How tall is the Shanghai Tower in metres?")
        self.assertIn("measure", s["wants"])
        self.assertFalse(s["is_definition"])

    def test_year_shape(self):
        s = E.question_shape("In what year did the Berlin Wall fall?")
        self.assertIn("year", s["wants"])

    def test_person_shape(self):
        s = E.question_shape("Who wrote Pride and Prejudice?")
        self.assertIn("person", s["wants"])

    def test_definition_shapes(self):
        self.assertTrue(E.question_shape(
            "What does serendipity mean?")["is_definition"])
        self.assertTrue(E.question_shape(
            "What is photosynthesis?")["is_definition"])
        self.assertTrue(E.question_shape(
            "What is the meaning of life?")["is_definition"])

    def test_capital_question_is_not_definition(self):
        s = E.question_shape("What is the capital of France?")
        self.assertFalse(s["is_definition"])
        self.assertIn("place", s["wants"])


class TestAnswerSentences(unittest.TestCase):
    def test_measure_picks_number_unit_sentence(self):
        text = ("Shanghai is a big city in China with many tall buildings "
                "and a long history of trade. The Shanghai Tower is 632 "
                "metres tall, making it the tallest building in China. "
                "Many tourists visit the city every year for shopping.")
        out = E.answer_sentences(text, "How tall is the Shanghai Tower "
                                       "in metres?", "Shanghai Tower height")
        self.assertIn("632 metres", out)

    def test_year_picks_year_sentence(self):
        text = ("The wall was a barrier in the city for many years and "
                "divided families on both sides. The Berlin Wall fell in "
                "1989 after weeks of protests across the country.")
        out = E.answer_sentences(text, "In what year did the Berlin Wall "
                                       "fall?", "Berlin Wall fall")
        self.assertIn("1989", out)

    def test_person_picks_name_span_sentence(self):
        text = ("The novel was published in two volumes in the early "
                "nineteenth century to quiet acclaim. Jane Austen wrote "
                "the novel Pride and Prejudice while living in Hampshire.")
        out = E.answer_sentences(text, "Who wrote Pride and Prejudice?",
                                 "Pride and Prejudice author")
        self.assertIn("Jane Austen", out)

    def test_value_sentence_scores_above_generic(self):
        shape = E.question_shape("How tall is the Shanghai Tower in metres?")
        kw = {"shanghai", "tower"}
        generic = E.score_sentence(
            "Shanghai Tower is a famous landmark in the city.", shape, kw)
        valued = E.score_sentence(
            "The Shanghai Tower is 632 metres tall.", shape, kw)
        self.assertGreater(valued, generic)

    def test_snippet_as_source(self):
        # The answer lives only in the snippet-shaped text (short,
        # answer-first) — exactly the round-4 failure shape, where the
        # fetched article text misses it.
        snippet = ("The ampere is the SI unit of electric current, "
                   "named after Andre-Marie Ampere.")
        out = E.answer_sentences(snippet, "What unit is used to measure "
                                         "electric current?",
                                 "electric current unit", fallback=False)
        self.assertIn("ampere", out.lower())

    def test_no_fallback_returns_empty_when_nothing_scores(self):
        out = E.answer_sentences(
            "Completely unrelated words about cooking and gardening.",
            "How tall is the Shanghai Tower in metres?",
            "Shanghai Tower height", fallback=False)
        self.assertEqual(out, "")

    def test_fallback_returns_leading_text(self):
        out = E.answer_sentences(
            "Completely unrelated words about cooking and gardening.",
            "How tall is the Shanghai Tower in metres?",
            "Shanghai Tower height", fallback=True)
        self.assertTrue(out.startswith("Completely unrelated"))


class TestDomainRanking(unittest.TestCase):
    def test_dictionary_demoted_on_fact_question(self):
        adj = E.rank_adjust("https://www.merriam-webster.com/dictionary/tall",
                            "How tall is the Shanghai Tower in metres?")
        self.assertLess(adj, 0)

    def test_dictionary_not_demoted_on_definition_question(self):
        adj = E.rank_adjust("https://www.merriam-webster.com/dictionary/x",
                            "What does serendipity mean?")
        self.assertEqual(adj, 0)
        adj2 = E.rank_adjust("https://www.dictionary.com/browse/happy",
                             "What is the meaning of happiness?")
        self.assertEqual(adj2, 0)

    def test_authoritative_boost_on_fact_question(self):
        adj = E.rank_adjust("https://en.wikipedia.org/wiki/Paris",
                            "What is the capital of France?")
        self.assertGreater(adj, 0)
        adj_gov = E.rank_adjust("https://www.nasa.gov/missions",
                                "How far is the Moon from Earth?")
        self.assertGreater(adj_gov, 0)

    def test_collision_capitalone(self):
        self.assertLess(E.rank_adjust(
            "https://www.capitalone.com/",
            "What is the capital of France?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.capitalone.com/",
            "How do I log in to my Capital One credit card?"), 0)

    def test_collision_primevideo(self):
        self.assertLess(E.rank_adjust(
            "https://www.primevideo.com/",
            "Who is the Prime Minister of the United Kingdom?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.primevideo.com/",
            "What movies can I watch on Prime Video this weekend?"), 0)

    def test_collision_speedtest(self):
        self.assertLess(E.rank_adjust(
            "https://www.speedtest.net/",
            "What is the speed of light in a vacuum?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.speedtest.net/",
            "How can I test my internet speed at home?"), 0)

    def test_collision_ramtrucks(self):
        self.assertLess(E.rank_adjust(
            "https://www.ramtrucks.com/",
            "How much RAM does this laptop have?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.ramtrucks.com/",
            "What is the towing capacity of the Ram 1500 truck?"), 0)

    def test_collision_fossil(self):
        self.assertLess(E.rank_adjust(
            "https://www.fossil.com/",
            "What is the oldest fossil ever found?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.fossil.com/",
            "Where can I buy a Fossil watch near me?"), 0)

    def test_collision_microsoft_surface(self):
        self.assertLess(E.rank_adjust(
            "https://www.microsoft.com/en-us/surface",
            "What surface is Wimbledon played on?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.microsoft.com/en-us/surface",
            "What is the price of the Microsoft Surface Pro?"), 0)

    def test_collision_java_island(self):
        self.assertLess(E.rank_adjust(
            "https://www.java.com/en/",
            "Java is an island in which country?"), 0)
        self.assertEqual(E.rank_adjust(
            "https://www.java.com/en/",
            "Where can I download Java for programming?"), 0)

    def test_neutral_domain_untouched(self):
        self.assertEqual(E.rank_adjust(
            "https://example.com/some/page",
            "What is the capital of France?"), 0)


if __name__ == "__main__":
    unittest.main()
