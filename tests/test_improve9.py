"""Phase-3 round-9 planner fixes (batch-9 diagnosis).

Batch 9's multi_part fails (#502/#507/#513) shared one mechanic: a
compound question's FIRST part never got a dedicated sub-query — it
rode only inside the whole-question core, whose pool the more
distinctive second half (currency / language) dominated, so the
country article never entered the records and the capital half was
unanswerable. And #504 showed the creator-biography gap: work-focused
subs never surface the author's own article, where the born-country
half lives. These tests pin the two planner changes.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thrifty_search.planner import MAX_SUBS, plan_rules  # noqa: E402


class TestPartZeroSub(unittest.TestCase):
    def test_capital_currency_gets_capital_sub(self):
        subs = plan_rules(
            "What is the capital of Norway and what is its currency?")
        self.assertIn("capital of Norway", subs)

    def test_capital_language_gets_capital_sub(self):
        subs = plan_rules(
            "What is the capital of Portugal and what language is "
            "mainly spoken there?")
        self.assertIn("capital of Portugal", subs)

    def test_second_part_sub_kept(self):
        subs = plan_rules(
            "What is the capital of Norway and what is its currency?")
        self.assertIn("Norway currency", subs)

    def test_existing_part_sub_unchanged(self):
        # regression: the round-1..8 part-sub shape still appears
        subs = plan_rules(
            "Who painted the Mona Lisa and in what century was it "
            "painted?")
        self.assertIn("Mona Lisa painted century", subs)


class TestCreatorSub(unittest.TestCase):
    def test_author_sub_for_wrote_born(self):
        subs = plan_rules(
            "Who wrote the novel The Hobbit and in which country "
            "was he born?")
        self.assertIn("The Hobbit author", subs)

    def test_composer_sub_for_composed_nationality(self):
        subs = plan_rules(
            "Who composed the ballet Swan Lake and what was his "
            "nationality?")
        self.assertIn("Swan Lake composer", subs)

    def test_no_creator_sub_without_born_or_nationality(self):
        subs = plan_rules(
            "Who wrote the novel The Hobbit and in what year was "
            "it published?")
        self.assertNotIn("The Hobbit author", subs)

    def test_no_creator_sub_without_creation_verb(self):
        subs = plan_rules(
            "What is the capital of Norway and what is its "
            "currency?")
        self.assertFalse(any(s.endswith(" author") for s in subs))


class TestInvariants(unittest.TestCase):
    def test_subs_within_cap_and_never_single_word(self):
        for q in (
            "What is the capital of Norway and what is its currency?",
            "Who wrote the novel The Hobbit and in which country "
            "was he born?",
            "Who painted the Mona Lisa and in what century was it "
            "painted?",
        ):
            subs = plan_rules(q)
            self.assertLessEqual(len(subs), MAX_SUBS)
            self.assertTrue(all(len(s.split()) >= 2 for s in subs))

    def test_single_part_question_shape_unchanged(self):
        subs = plan_rules("What is the capital of France?")
        self.assertEqual(
            subs, ["capital of France", "What is the capital of France"])


if __name__ == "__main__":
    unittest.main()
