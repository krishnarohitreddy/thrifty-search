import os
import unittest
from unittest import mock

from thrifty_search import llm_assist as A


class FakeClient(A.HaikuClient):
    def __init__(self, reply):
        super().__init__(log_path=None)
        self.reply = reply

    def call(self, system, user, max_tokens=300, tag=""):
        return self.reply


RECS = [{"title": "A", "snippet": "x", "key_facts": "", "sub_query": "s"},
        {"title": "B", "snippet": "y", "key_facts": "", "sub_query": "s"},
        {"title": "C", "snippet": "z", "key_facts": "", "sub_query": "s"}]

FETCHED = [{"title": "Shanghai Tower", "url": "https://x/1",
            "lead": "The Shanghai Tower is 632 metres tall.",
            "page": "It opened in 2016 and has 128 floors."},
           {"title": "Other", "url": "https://x/2",
            "lead": "Nothing relevant here.", "page": ""}]


class TestLlmAssist(unittest.TestCase):
    def test_rank_returns_full_permutation(self):
        order = A.rank_records(FakeClient("[2, 0, 1]"), "q?", RECS)
        self.assertEqual(order, [2, 0, 1])

    def test_rank_completes_partial_reply(self):
        order = A.rank_records(FakeClient("[1]"), "q?", RECS)
        self.assertEqual(sorted(order), [0, 1, 2])
        self.assertEqual(order[0], 1)

    def test_rank_falls_back_on_garbage(self):
        order = A.rank_records(FakeClient("no json here"), "q?", RECS)
        self.assertEqual(order, [0, 1, 2])

    def test_repair_mapping(self):
        out = A.repair_queries(
            FakeClient('{"0": "Shanghai Tower height metres"}'),
            "How tall is the Shanghai Tower?",
            ["tall Shanghai Tower"])
        self.assertEqual(out, {0: "Shanghai Tower height metres"})

    def test_repair_ignores_bad_keys(self):
        out = A.repair_queries(FakeClient('{"5": "x", "0": ""}'),
                               "q?", ["a", "b"])
        self.assertEqual(out, {})

    def test_cost_math(self):
        self.assertAlmostEqual(A.cost_usd(1_000_000, 1_000_000), 6.0)

    def test_extract_keeps_verbatim_quote(self):
        reply = ('[{"source": 0, "quote": '
                 '"The Shanghai Tower is 632 metres tall."}]')
        out = A.extract_quotes(FakeClient(reply),
                               "How tall is the Shanghai Tower?",
                               FETCHED)
        self.assertEqual(
            out, [(0, "The Shanghai Tower is 632 metres tall.")])

    def test_extract_drops_unverified_quote(self):
        # paraphrase / invented text must never enter a record
        reply = ('[{"source": 0, "quote": '
                 '"The tower stands about 630 meters high."}]')
        out = A.extract_quotes(FakeClient(reply), "q?", FETCHED)
        self.assertEqual(out, [])

    def test_extract_drops_bad_source_index(self):
        reply = ('[{"source": 9, "quote": '
                 '"The Shanghai Tower is 632 metres tall."}]')
        out = A.extract_quotes(FakeClient(reply), "q?", FETCHED)
        self.assertEqual(out, [])

    def test_extract_empty_on_garbage_reply(self):
        out = A.extract_quotes(FakeClient("no json"), "q?", FETCHED)
        self.assertEqual(out, [])

    def test_extract_no_sources_no_call(self):
        out = A.extract_quotes(FakeClient("[]"), "q?", [])
        self.assertEqual(out, [])

    def test_assist_gate_default_off(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(A.assist_enabled())
        with mock.patch.dict(os.environ, {"LLM_ASSIST": "on"}):
            self.assertFalse(A.assist_enabled())   # no key, no calls
        with mock.patch.dict(os.environ, {"LLM_ASSIST": "on",
                                          "ANTHROPIC_API_KEY": "test-key"}):
            self.assertTrue(A.assist_enabled())
        with mock.patch.dict(os.environ, {"LLM_ASSIST": "off"}):
            self.assertFalse(A.assist_enabled())


if __name__ == "__main__":
    unittest.main()
