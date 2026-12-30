"""
Unit tests for planner.py — the improved rule planner and the LLM
response parser. NO live calls: the LLM HTTP call is faked with
recorded-style responses via monkeypatching planner.httpx.post.

Run: python3 -m unittest test_planner -v   (from tests/, or discover)
"""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import planner as P


TRAP_QUESTIONS = [
    "How tall is the Shanghai Tower in metres?",
    "In what year did the Berlin Wall fall?",
    "In what year did World War I begin?",
    "What is the first element on the periodic table?",
    "What is the current capital of Australia?",
    "What is the current Pope of the Catholic Church?",
    "How many Earth days does Mercury take to orbit the Sun?",
    "What is the largest hot desert in the world?",
    "Who was the first President of the United States?",
    "Most of the Amazon rainforest is located in which country?",
]


class TestRulePlannerInvariants(unittest.TestCase):
    def test_no_single_word_subqueries_on_traps(self):
        for q in TRAP_QUESTIONS:
            subs = P.plan_rules(q)
            self.assertTrue(subs, q)
            for s in subs:
                self.assertGreaterEqual(len(s.split()), 2,
                                        f"{q!r} -> single-word sub {s!r}")

    def test_entity_phrase_survives(self):
        subs = [s.lower() for s in
                P.plan_rules("How tall is the Shanghai Tower in metres?")]
        self.assertTrue(any("shanghai tower" in s for s in subs), subs)
        subs = [s.lower() for s in
                P.plan_rules("In what year did the Berlin Wall fall?")]
        self.assertTrue(any("berlin wall" in s for s in subs), subs)
        subs = [s.lower() for s in
                P.plan_rules("What is the current capital of Australia?")]
        self.assertTrue(any("capital of australia" in s for s in subs), subs)

    def test_scaffolding_stripped_from_core(self):
        subs = P.plan_rules("In what year did the Berlin Wall fall?")
        core = subs[0].lower()  # first sub-query is the stripped core phrase
        self.assertFalse(core.startswith("in what year"), subs)
        self.assertFalse(any(s.lower() == "year" for s in subs), subs)
        subs = P.plan_rules("How tall is the Shanghai Tower in metres?")
        self.assertFalse(any(s.lower() == "tall" for s in subs), subs)
        self.assertFalse(subs[0].lower().startswith("how tall"), subs)

    def test_comparison_splitting(self):
        subs = P.plan_rules(
            "Which is taller, the Burj Khalifa or the Shanghai Tower?")
        low = [s.lower() for s in subs]
        self.assertTrue(any("burj khalifa" in s and "shanghai" not in s
                            for s in low), subs)
        self.assertTrue(any("shanghai tower" in s and "burj" not in s
                            for s in low), subs)
        # the compared attribute rides along on the per-side sub-queries
        self.assertTrue(any("burj khalifa height" in s for s in low), subs)

    def test_comparison_more_legs(self):
        subs = [s.lower() for s in P.plan_rules(
            "Which has more legs, a spider or an insect?")]
        self.assertTrue(any("spider" in s and "legs" in s for s in subs),
                        subs)
        self.assertTrue(any("insect" in s and "legs" in s for s in subs),
                        subs)

    def test_vs_comparison(self):
        subs = P.plan_rules("Burj Khalifa vs Shanghai Tower")
        self.assertGreaterEqual(len(subs), 2)
        for s in subs:
            self.assertGreaterEqual(len(s.split()), 2)

    def test_full_question_included(self):
        q = "What is the boiling point of water at sea level in Celsius?"
        subs = P.plan_rules(q)
        self.assertIn(q.rstrip("?"), subs)

    def test_definition_single_word_core_gets_context(self):
        subs = P.plan_rules("What is photosynthesis?")
        for s in subs:
            self.assertGreaterEqual(len(s.split()), 2, subs)
        self.assertTrue(any("photosynthesis" in s.lower() for s in subs))


class TestMultiPartEntityCarry(unittest.TestCase):
    """The rules run's multi-part flaw: second parts degraded to pronoun
    fragments ('it painted', 'he born'). Each part's sub-query must now
    carry the main entity from the first part."""

    def test_no_pronoun_fragments(self):
        for q in ("Who painted the Mona Lisa and in what century was it "
                  "painted?",
                  "Who was the first President of the United States and "
                  "in which state was he born?",
                  "Who is credited with inventing the telephone and in "
                  "which country was he born?",
                  "Who wrote Romeo and Juliet and in what century did he "
                  "write it?"):
            subs = [s.lower() for s in P.plan_rules(q)]
            for bad in ("it painted", "he born", "he write it"):
                self.assertNotIn(bad, subs, q)
            for s in subs:
                self.assertFalse(
                    s.startswith(("it ", "he ", "she ", "they ")),
                    f"{q!r} -> pronoun-led sub {s!r}")

    def test_mona_lisa_part_carries_entity_and_century(self):
        subs = P.plan_rules(
            "Who painted the Mona Lisa and in what century was it painted?")
        self.assertIn("Mona Lisa painted century", subs)

    def test_japan_capital_part(self):
        subs = P.plan_rules(
            "What is the currency of Japan and what is its capital?")
        self.assertIn("Japan capital", subs)

    def test_everest_continent_part(self):
        subs = P.plan_rules(
            "How high is Mount Everest and on which continent is it?")
        self.assertIn("Mount Everest continent", subs)

    def test_president_born_part_carries_entity(self):
        subs = [s.lower() for s in P.plan_rules(
            "Who was the first President of the United States and in "
            "which state was he born?")]
        self.assertTrue(any("united states" in s and "born" in s
                            for s in subs), subs)

    def test_telephone_born_part_carries_entity(self):
        subs = [s.lower() for s in P.plan_rules(
            "Who is credited with inventing the telephone and in which "
            "country was he born?")]
        self.assertTrue(any("telephone" in s and "born" in s
                            and "country" in s for s in subs), subs)


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            raise httpx.HTTPStatusError("fake", request=None, response=None)

    def json(self):
        return self._payload


def _chat_payload(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}]}


class TestLLMParser(unittest.TestCase):
    def _plan_with_content(self, content: str):
        with mock.patch.dict(os.environ,
                             {"LLM_PLANNER_API_KEY": "test-key-not-real",
                              "LLM_PLANNER_MODE": "llm"}, clear=False), \
             mock.patch.object(P.httpx, "post",
                               return_value=_FakeResp(_chat_payload(content))):
            return P.plan("How tall is the Shanghai Tower in metres?")

    def test_clean_json(self):
        res = self._plan_with_content(json.dumps({
            "sub_queries": ["Shanghai Tower height metres",
                            "Shanghai Tower 632 metres facts"],
            "intents": ["height of the tower", "confirm the figure"]}))
        self.assertEqual(res["mode"], "llm")
        self.assertFalse(res["fallback"])
        self.assertEqual(res["sub_queries"][0], "Shanghai Tower height metres")
        self.assertEqual(res["intents"][0], "height of the tower")
        self.assertEqual(res["model"], os.environ.get(
            "LLM_PLANNER_MODEL", P.DEFAULT_MODEL))

    def test_json_in_code_fence_and_prose(self):
        res = self._plan_with_content(
            'Here is the plan:\n```json\n'
            '{"sub_queries": ["Berlin Wall fall year", '
            '"Berlin Wall fell 1989"]}\n```')
        self.assertEqual(res["mode"], "llm")
        # 2 model subs + the full-question rider (round-1 fix)
        self.assertEqual(len(res["sub_queries"]), 3)
        self.assertEqual(res["sub_queries"][-1],
                         "How tall is the Shanghai Tower in metres")

    def test_plain_text_lines_fallback(self):
        res = self._plan_with_content(
            "1. Shanghai Tower height in metres\n"
            "2. Shanghai Tower tallest building China\n")
        self.assertEqual(res["mode"], "llm")
        self.assertEqual(res["sub_queries"][0],
                         "Shanghai Tower height in metres")

    def test_single_word_subqueries_dropped(self):
        res = self._plan_with_content(json.dumps(
            {"sub_queries": ["tall", "Shanghai Tower height"]}))
        # the single-word sub is dropped by the parser; the full
        # question rides along as the last sub (round-1 rider fix)
        self.assertEqual(res["sub_queries"],
                         ["Shanghai Tower height",
                          "How tall is the Shanghai Tower in metres"])

    def test_garbage_response_falls_back_to_rules(self):
        res = self._plan_with_content("I cannot help with that.")
        self.assertEqual(res["mode"], "rules")
        self.assertTrue(res["fallback"])
        self.assertTrue(res["error"])

    def test_http_error_falls_back_to_rules(self):
        with mock.patch.dict(os.environ,
                             {"LLM_PLANNER_API_KEY": "test-key-not-real",
                              "LLM_PLANNER_MODE": "llm"}, clear=False), \
             mock.patch.object(P.httpx, "post",
                               return_value=_FakeResp({}, status=401)):
            res = P.plan("What is the capital of France?")
        self.assertEqual(res["mode"], "rules")
        self.assertTrue(res["fallback"])

    def test_no_key_llm_mode_falls_back(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("LLM_PLANNER_API_KEY", "OPENAI_API_KEY")}
        env["LLM_PLANNER_MODE"] = "llm"
        with mock.patch.dict(os.environ, env, clear=True):
            res = P.plan("What is the capital of France?")
        self.assertEqual(res["mode"], "rules")
        self.assertTrue(res["fallback"])
        self.assertIn("no LLM planner API key", res["error"])

    def test_auto_mode_without_key_uses_rules_no_fallback_flag(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("LLM_PLANNER_API_KEY", "OPENAI_API_KEY",
                            "LLM_PLANNER_MODE")}
        with mock.patch.dict(os.environ, env, clear=True):
            res = P.plan("What is the capital of France?")
        self.assertEqual(res["mode"], "rules")
        self.assertFalse(res["fallback"])


class TestFilePlanner(unittest.TestCase):
    PLANS = {"What is the capital of France?":
             {"sub_queries": ["capital city of France",
                              "France national capital"],
              "intents": ["capital city", "confirmation"]}}

    def _with_plans_file(self):
        import tempfile
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(self.PLANS, f)
        f.close()
        return f.name

    def test_file_mode_hit(self):
        path = self._with_plans_file()
        with mock.patch.dict(os.environ,
                             {"LLM_PLANNER_MODE": "file",
                              "LLM_PLANNER_PLANS_FILE": path}, clear=False):
            res = P.plan("What is the capital of France?")
        self.assertEqual(res["mode"], "file")
        self.assertFalse(res["fallback"])
        self.assertEqual(res["sub_queries"][0], "capital city of France")
        self.assertEqual(res["intents"][0], "capital city")

    def test_file_mode_miss_falls_back_to_rules(self):
        path = self._with_plans_file()
        with mock.patch.dict(os.environ,
                             {"LLM_PLANNER_MODE": "file",
                              "LLM_PLANNER_PLANS_FILE": path}, clear=False):
            res = P.plan("How tall is the Shanghai Tower in metres?")
        self.assertEqual(res["mode"], "rules")
        self.assertTrue(res["fallback"])
        self.assertTrue(res["error"])

    def test_shipped_offline_plans_cover_suite(self):
        plans_path = os.path.join(os.path.dirname(__file__),
                                  "offline_plans.json")
        plans = json.load(open(plans_path))
        questions = json.load(open(os.path.join(
            os.path.dirname(__file__), "live_questions_100.json")))
        # the shipped plans cover the ORIGINAL 125 questions (ids
        # <= 125); the suite file has since grown in the improvement
        # loop, and those newer questions have no offline plans
        questions = [q for q in questions if q["id"] <= 125]
        self.assertEqual(len(plans), len(questions))
        for q in questions:
            self.assertIn(q["question"], plans)
            subs = plans[q["question"]]["sub_queries"]
            self.assertTrue(2 <= len(subs) <= 4, q["question"])
            for s in subs:
                self.assertGreaterEqual(len(s.split()), 2, s)


if __name__ == "__main__":
    unittest.main()
