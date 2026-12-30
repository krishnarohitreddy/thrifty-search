"""Phase-3 round-15 fixes (batch-15 diagnosis).

Batch 15 (34/50): current_stable hit 5/5 with the incumbent
scan live, but two selection mechanics remained:

1. #838 (2024 Champions League final): the event article was
   in the records; the winner is named in its lead's THIRD
   sentence and the fact-question lead take stopped at two.
   -> middleware: fact questions now take 3 lead sentences /
   420 chars (the pre-batch-13 role parameters).
2. #842 (first President of Ireland): 'Who was the first...'
   matched no role pattern, so the office article got the
   shallow fact take and Hyde's name (lead sentence ~4)
   never surfaced.
   -> extract.question_shape: first-holder questions are
   role-shaped (deep lead take + incumbent scan; the
   planner's incumbent sub keeps its own 'who is the'
   pattern and is unaffected).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thrifty_search import extract  # noqa: E402

FINAL_LEAD = (
    "The 2024 UEFA Champions League final was the final match of "
    "the 2023-24 UEFA Champions League, the 69th season of "
    "Europe's premier club football tournament organised by UEFA. "
    "It was played at Wembley Stadium in London, England, on "
    "1 June 2024. Real Madrid defeated Borussia Dortmund 2-0 to "
    "win a record-extending fifteenth European Cup title.")


class TestFirstHolderRole(unittest.TestCase):
    def test_first_holder_is_role_shaped(self):
        shape = extract.question_shape(
            "Who was the first President of Ireland?")
        self.assertTrue(shape.get("role"))

    def test_current_holder_still_role_shaped(self):
        shape = extract.question_shape(
            "Who is the President of Ireland?")
        self.assertTrue(shape.get("role"))

    def test_plain_fact_question_not_role_shaped(self):
        shape = extract.question_shape(
            "What is the capital of Ireland?")
        self.assertFalse(shape.get("role"))


class TestFactLeadDepth(unittest.TestCase):
    def test_winner_sentence_reachable_at_new_parameters(self):
        picked = extract.answer_sentences(
            FINAL_LEAD,
            "Which team won the UEFA Champions League final in "
            "2024?", "UEFA Champions League final 2024",
            limit=420, max_sentences=3)
        self.assertIn("Real Madrid", picked)

    def test_new_take_retains_at_least_as_much(self):
        old = extract.answer_sentences(
            FINAL_LEAD,
            "Which team won the UEFA Champions League final in "
            "2024?", "UEFA Champions League final 2024",
            limit=340, max_sentences=2)
        new = extract.answer_sentences(
            FINAL_LEAD,
            "Which team won the UEFA Champions League final in "
            "2024?", "UEFA Champions League final 2024",
            limit=420, max_sentences=3)
        self.assertGreaterEqual(len(new), len(old))


if __name__ == "__main__":
    unittest.main()
