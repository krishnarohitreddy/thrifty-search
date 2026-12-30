"""Phase-3 round-11 fixes (batch-11 diagnosis).

Batch 11 lost three current_stable questions (#632 Commonwealth
SG, #634 ICC Chairman, #635 Archbishop of Canterbury) with the
OFFICE article in the records and the holder's name nowhere in
the surviving text: office articles carry the name in the
infobox (stripped) or several sentences into the lead, behind
the definitional ones. Two changes:

1. Planner: role questions ('Who is the <office>...?') gain an
   '<office> incumbent' sub, giving the holder's biography
   article a route into the pool.
2. Middleware: for role-shaped questions the lead take in
   _merge_facts widens to 3 sentences / 420 chars. The widening
   is exercised here through extract.answer_sentences with the
   role parameters on Canterbury-shaped lead text (the nested
   _merge_facts itself is covered by the live batches).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thrifty_search import extract  # noqa: E402
from thrifty_search.planner import plan_rules  # noqa: E402

CANTERBURY_LEAD = (
    "The Archbishop of Canterbury is the senior bishop and primate "
    "of the Church of England. In this capacity, they are the "
    "diocesan bishop of the diocese of Canterbury, the metropolitan "
    "of the province of Canterbury, and the ceremonial head of the "
    "worldwide Anglican Communion. Ecclesial functions aside, the "
    "archbishop is also one of the 26 Anglican bishops who sit in "
    "the House of Lords as a Lord Spiritual. The 106th archbishop "
    "is Dame Sarah Mullally, who was confirmed on 28 January 2026 "
    "and is the first woman to hold the office.")


class TestIncumbentSub(unittest.TestCase):
    def test_role_question_gets_incumbent_sub(self):
        subs = plan_rules("Who is the Archbishop of Canterbury?")
        self.assertIn("Archbishop of Canterbury incumbent", subs)

    def test_role_question_with_of_phrase(self):
        subs = plan_rules(
            "Who is the President of the International Court of "
            "Justice?")
        self.assertTrue(any(s.endswith("incumbent") for s in subs))

    def test_no_incumbent_sub_for_non_role_who(self):
        subs = plan_rules(
            "Who wrote the novel The Hobbit and in which country "
            "was he born?")
        self.assertFalse(any(s.endswith("incumbent") for s in subs))

    def test_no_incumbent_sub_for_fact_question(self):
        subs = plan_rules("What is the capital of France?")
        self.assertFalse(any("incumbent" in s for s in subs))


class TestRoleLeadDepth(unittest.TestCase):
    def test_name_sentence_reachable_at_role_parameters(self):
        picked = extract.answer_sentences(
            CANTERBURY_LEAD, "Who is the Archbishop of Canterbury?",
            "Archbishop of Canterbury", limit=420, max_sentences=3)
        self.assertIn("Mullally", picked)

    def test_role_shape_detected(self):
        shape = extract.question_shape(
            "Who is the Archbishop of Canterbury?")
        self.assertTrue(shape.get("role"))


if __name__ == "__main__":
    unittest.main()
