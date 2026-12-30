"""Phase-3 round-16 fix (batch-16 diagnosis).

Batch 16 (36/50): current_stable 5/5 again, but both
inverted-form traps failed - 'A prairie dog is not really
a dog; what kind of animal is it?' (#895) and the peanut
question (#898) match none of the trap patterns (the
batch-12 animal-kind sub expects the entity at the END of
the question; the batch-14 nickname sub expects the
nickname form). Pools filled with category-word noise and
the entity articles never entered. Rounds 17-18's trap
sets use this inverted form throughout, so the planner
now emits the bare entity as a sub for it too, under the
same two-word rule.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thrifty_search.planner import plan_rules  # noqa: E402


class TestInvertedTrapSub(unittest.TestCase):
    def test_prairie_dog_entity_sub(self):
        subs = plan_rules(
            "A prairie dog is not really a dog; what kind of "
            "animal is it?")
        self.assertIn("prairie dog", subs)

    def test_single_word_entity_gets_suffix(self):
        subs = plan_rules(
            "A peanut is not really a nut; what kind of plant "
            "food is it?")
        self.assertIn("peanut animal", subs)

    def test_not_a_true_variant(self):
        subs = plan_rules(
            "A coconut is not a true nut; what kind of fruit "
            "is it botanically?")
        self.assertIn("coconut animal", subs)

    def test_koala_form(self):
        subs = plan_rules(
            "A koala bear is not really a bear; what kind of "
            "animal is it?")
        self.assertIn("koala bear", subs)

    def test_the_article_variant(self):
        # Batch 17, #946: 'The Tasmanian tiger was not really a
        # tiger...' - the 'The' lead slipped the a/an-only
        # pattern; the article set now includes 'the'.
        subs = plan_rules(
            "The Tasmanian tiger was not really a tiger; what "
            "kind of animal was it?")
        self.assertIn("Tasmanian tiger", subs)

    def test_unrelated_question_unaffected(self):
        subs = plan_rules("What is the capital of France?")
        self.assertFalse(any(s.endswith(" animal") for s in subs))


if __name__ == "__main__":
    unittest.main()
