"""meta.savings on web_search and product_search payloads.

The per-call estimate reuses the request log's fixed browsing
baseline, so what a caller sees per call matches what the usage
report totals by day. All offline: the search path and the shopping
intake are faked.
"""
import json
import os
import unittest
from unittest import mock

from offline_support import OfflineTest, response

from thrifty_search import price_check as P
from thrifty_search import request_log
from thrifty_search import server

QUESTION = "capital of Australia"
BASELINE = request_log.BASELINE_TOKENS


def record(title="Canberra"):
    return {"title": title, "url": "https://example.org/canberra",
            "snippet": "Canberra is the capital city of Australia.",
            "sub_query": QUESTION}


def found(records, tokens=10):
    return {"question": QUESTION, "cache_hit": False,
            "payload": {"question": QUESTION, "records": records},
            "payload_tokens_est": tokens, "n_records": len(records),
            "sub_queries": [QUESTION], "planner": {"mode": "rules"},
            "timings": {"total_ms": 1.0}}


def check_consistent(savings):
    """The three figures agree with each other and with the baseline."""
    assert savings["browsing_equiv_tokens"] == BASELINE
    assert savings["saved_tokens"] == max(
        0, BASELINE - savings["approx_tokens"])


class TestHelper(unittest.TestCase):
    def test_uses_the_report_baseline(self):
        self.assertEqual(
            server._savings(591),
            {"approx_tokens": 591, "browsing_equiv_tokens": BASELINE,
             "saved_tokens": BASELINE - 591})

    def test_never_negative_and_never_raises(self):
        self.assertEqual(server._savings(BASELINE + 5)["saved_tokens"], 0)
        for bad in (None, "x"):
            out = server._savings(bad)
            self.assertEqual(out["approx_tokens"], 0)
            self.assertEqual(out["saved_tokens"], 0)


class TestWebSearch(OfflineTest):
    def answer_with(self, result):
        patcher = mock.patch.object(server.fallback, "answer",
                                    return_value=result)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_savings_on_a_normal_answer(self):
        self.answer_with(found([record()]))
        out = json.loads(server.web_search(QUESTION))
        savings = out["meta"]["savings"]
        self.assertEqual(savings["approx_tokens"],
                         out["meta"]["approx_tokens"])
        self.assertGreater(savings["browsing_equiv_tokens"],
                           savings["approx_tokens"])
        check_consistent(savings)

    def test_line_copies_the_saved_figure(self):
        self.answer_with(found([record()]))
        out = json.loads(server.web_search(QUESTION))
        saved = out["meta"]["savings"]["saved_tokens"]
        self.assertEqual(out["savings_line"],
                         f"Tokens saved (estimate): {saved:,}")

    def test_no_claim_with_a_notice(self):
        self.answer_with({**found([record()]), "notice": "Stale."})
        out = json.loads(server.web_search(QUESTION))
        self.assertNotIn("savings_line", out)
        self.assertNotIn("savings", out["meta"])

    def test_failed_search_has_no_meta_and_does_not_crash(self):
        self.answer_with({"question": QUESTION, "cache_hit": False,
                          "payload": {"question": QUESTION, "records": []},
                          "payload_tokens_est": 0, "failed": True,
                          "notice": "Search failed. Do not guess.",
                          "planner": {"mode": "rules"},
                          "timings": {"total_ms": 1.0}})
        out = json.loads(server.web_search(QUESTION))
        self.assertEqual(out["records"], [])
        self.assertNotIn("meta", out)
        self.assertNotIn("savings_line", out)


class TestProductSearch(OfflineTest):
    def setUp(self):
        super().setUp()
        self.intake = self.patch(
            server.H, "_intake", mock.Mock(return_value=([], {})))

    def test_full_refusal_claims_no_saving(self):
        with mock.patch.dict(os.environ,
                             {"THRIFTY_SEARCH_PRODUCT_DETAIL": "1"}):
            out = json.loads(server.product_search("Sony WH-1000XM5"))
        self.assertTrue(out["refusal"])
        self.assertNotIn("savings", out["meta"])
        self.assertNotIn("savings_line", out)

    def test_compact_refusal_has_no_meta_and_does_not_crash(self):
        out = json.loads(server.product_search("Sony WH-1000XM5"))
        self.assertTrue(out["refusal"].startswith("REFUSAL:"))
        self.assertNotIn("meta", out)
        self.assertNotIn("savings_line", out)

    def test_line_on_the_compact_reply(self):
        with mock.patch.dict(os.environ,
                             {"SERPER_API_KEY": "fake-serper-key"}):
            self.fake_post(response(P.SHOPPING_URL, data={"shopping": [
                {"price": "$300.00", "source": "Target",
                 "title": "Sony WH-1000XM5 Headphones"}]}))
            out = json.loads(server.product_search("Sony WH-1000XM5"))
        self.assertRegex(out["savings_line"],
                         r"^Tokens saved \(estimate\): [\d,]+$")

    def test_savings_on_the_serper_payload(self):
        env = {"SERPER_API_KEY": "fake-serper-key",
               "THRIFTY_SEARCH_PRODUCT_DETAIL": "1"}
        with mock.patch.dict(os.environ, env):
            self.fake_post(response(P.SHOPPING_URL, data={"shopping": [
                {"price": "$300.00", "source": "Target",
                 "title": "Sony WH-1000XM5 Headphones"}]}))
            out = json.loads(server.product_search("Sony WH-1000XM5"))
        self.assertEqual(out["source"], "serper_shopping")
        check_consistent(out["meta"]["savings"])
        self.assertGreater(out["meta"]["savings"]["approx_tokens"], 0)
        self.assertIn("savings_line", out)


if __name__ == "__main__":
    unittest.main()
