"""
Unit tests for the round-3 improvement fixes (IMPROVEMENT-LOOP.md):
composition/superlative + percentage sentence bonuses, the causal
bonus for why/how questions, the lead positional prior, and the
per-sub-query keyword boost. Deterministic, no network.

Run: python3 -m unittest test_improve3 -v   (from tests/, or discover)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import extract as E


class TestCompositionBonus(unittest.TestCase):
    def test_composition_sentence_wins(self):
        # round-2 id 150: the Atmosphere of Earth topic sentences beat
        # the composition sentence that actually names nitrogen
        text = ("The atmosphere of Earth consists of a multi-layered "
                "gas mixture surrounding the planet Earth. "
                "The atmosphere of Earth is held in place by gravity "
                "and extends far above the surface of Earth. "
                "By volume, dry air contains 78% nitrogen and 21% "
                "oxygen, with the rest made up of other gases.")
        # production parameters: _merge_facts takes up to 2 lead
        # sentences in 340 chars — the composition sentence must be
        # among them (it need not beat the topic sentence outright)
        out = E.answer_sentences(
            text, "Which gas makes up most of Earth's atmosphere?",
            "gas makes up most of Earth atmosphere",
            limit=340, max_sentences=2)
        self.assertIn("nitrogen", out)

    def test_percentage_bonus(self):
        shape = E.question_shape("Which gas makes up most of air?")
        kw = {"gas", "air"}
        plain = E.score_sentence("Air is a gas mixture around us.",
                                 shape, kw)
        pct = E.score_sentence("Air contains 78% nitrogen gas.",
                               shape, kw)
        self.assertGreater(pct, plain)


class TestCausalBonus(unittest.TestCase):
    def test_causal_flag(self):
        self.assertTrue(E.question_shape("Why is the sky blue?")
                        ["causal"])
        self.assertTrue(E.question_shape("How do bees make honey?")
                        ["causal"])
        self.assertFalse(E.question_shape("What is the capital of "
                                          "France?")["causal"])

    def test_because_sentence_wins(self):
        text = ("Ice is water frozen into a solid state, typically "
                "forming at or below temperatures of 0 degrees. "
                "Ice floats on water because it is less dense than "
                "liquid water when it freezes and expands.")
        out = E.answer_sentences(text, "Why does ice float on water?",
                                 "ice float water", limit=200,
                                 max_sentences=1)
        self.assertIn("dense", out)


class TestLeadPriorAndSubBoost(unittest.TestCase):
    def test_first_sentence_prior(self):
        # both sentences score on keywords; the definitional first
        # sentence should win the single slot
        text = ("The Amazon River is a river in South America that "
                "carries more water than any other river. "
                "The river basin of the Amazon covers a vast area of "
                "the continent and many tributaries of the river.")
        out = E.answer_sentences(
            text, "Which river carries the most water in the world?",
            "river carries most water", limit=160, max_sentences=1)
        self.assertIn("carries more water", out)

    def test_answer_sentences_still_requires_signal(self):
        out = E.answer_sentences(
            "Completely unrelated words appear here in this sentence.",
            "What is the capital of France?", "capital France",
            limit=100, max_sentences=1, fallback=False)
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
