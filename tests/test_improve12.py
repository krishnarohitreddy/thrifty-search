"""Phase-3 round-12 fix (batch-12 diagnosis).

'What kind of animal is a mountain lion?' matches no scaffolding
pattern in the rules planner, so the plan collapsed to the raw
question alone — one sub, and a poor search query. Batch 12's
lead_word_traps went 0/4 on entertainment-noise pools (Lion King
characters, horror films) while the entity's own article
('Cougar', 'Firefly') never entered the pool. The planner now
emits the bare entity as a sub for the 'what kind of X is a Y'
shape.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thrifty_search.planner import plan_rules  # noqa: E402


class TestAnimalKindEntitySub(unittest.TestCase):
    def test_multiword_entity_sub(self):
        subs = plan_rules("What kind of animal is a mountain lion?")
        self.assertIn("mountain lion", subs)

    def test_single_word_entity_gets_animal_suffix(self):
        subs = plan_rules("What kind of animal is a firefly?")
        self.assertIn("firefly animal", subs)

    def test_cuttlefish_shape(self):
        subs = plan_rules("What kind of animal is a cuttlefish?")
        self.assertIn("cuttlefish animal", subs)

    def test_creature_variant(self):
        subs = plan_rules("What kind of creature is a sea anemone?")
        self.assertTrue(any("sea anemone" in s for s in subs))

    def test_unrelated_question_unaffected(self):
        subs = plan_rules("What is the capital of France?")
        self.assertEqual(
            subs, ["capital of France", "What is the capital of France"])


if __name__ == "__main__":
    unittest.main()
