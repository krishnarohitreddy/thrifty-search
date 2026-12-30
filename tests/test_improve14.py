"""Phase-3 round-14 fixes (batch-14 diagnosis).

Batch 14 (34/50): multi_part recovered to 64.3% with the
round-13 fixes live, but current_stable lost two office
questions whose records held the OFFICE article with the
holder's name nowhere in the surviving facts:

1. #782 European Council / #783 Interpol: the fetched text
   of the office article started mid-article (1975-2009
   history; duties of the post) - neither the lead take nor
   keyword scoring reaches the name sentence.
   -> extract.incumbent_sentence scans a whole text for the
   sentence naming the current holder; middleware pins it
   first into key_facts for role questions.
2. #798 water bear: the nickname form ('A water bear is the
   nickname of which microscopic animal?') matched no
   pattern and pooled pure noise.
   -> planner emits the nickname entity as a sub, same rule
   as the batch-12 animal-kind sub.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thrifty_search import extract  # noqa: E402
from thrifty_search.planner import plan_rules  # noqa: E402

COUNCIL_TEXT = (
    "From 1975 to 2009, the chair of the European Council was an "
    "unofficial position held by the head of state or government "
    "of the member state holding the rotating presidency. Since "
    "the Treaty of Lisbon, the president is elected by the "
    "European Council itself for a term of two and a half years. "
    "The current president is Antonio Costa, who took office on "
    "1 December 2024 after serving as prime minister of Portugal.")


class TestIncumbentSentence(unittest.TestCase):
    def test_finds_name_behind_history_chunk(self):
        s = extract.incumbent_sentence(COUNCIL_TEXT)
        self.assertIn("Costa", s)
        self.assertIn("current president", s)

    def test_empty_when_no_incumbent_marker(self):
        s = extract.incumbent_sentence(
            "The council was founded in 1974 as an informal forum. "
            "It meets at least twice every six months in Brussels.")
        self.assertEqual(s, "")

    def test_empty_when_marker_without_name(self):
        s = extract.incumbent_sentence(
            "The current rules were adopted in 2009 and are still "
            "in force today across all member states.")
        self.assertEqual(s, "")

    def test_empty_text(self):
        self.assertEqual(extract.incumbent_sentence(""), "")


class TestNicknameEntitySub(unittest.TestCase):
    def test_nickname_entity_becomes_sub(self):
        subs = plan_rules(
            "A water bear is the nickname of which microscopic "
            "animal?")
        self.assertIn("water bear", subs)

    def test_unrelated_question_unaffected(self):
        subs = plan_rules("What is the capital of France?")
        self.assertFalse(any("nickname" in s for s in subs))


if __name__ == "__main__":
    unittest.main()
