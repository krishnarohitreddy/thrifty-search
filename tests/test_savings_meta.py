"""meta.savings and savings_line on web_search and product_search replies.

The estimate compares a reply with the text of the pages that call itself
opened; a call that opened none claims nothing. All offline: the search
path, the page reader and the shopping intake are faked.
"""
import json
import os
import unittest
from unittest import mock

from offline_support import OfflineTest, response

from thrifty_search import middleware as mw
from thrifty_search import price_check as P
from thrifty_search import server

QUESTION = "capital of Australia"
BROWSED = 5000


def record(title="Canberra"):
    return {"title": title, "url": "https://example.org/canberra",
            "snippet": "Canberra is the capital city of Australia.",
            "sub_query": QUESTION}


def found(records, tokens=10, browsed=BROWSED):
    return {"question": QUESTION, "cache_hit": False,
            "payload": {"question": QUESTION, "records": records},
            "payload_tokens_est": tokens, "n_records": len(records),
            "browsing_tokens": browsed,
            "sub_queries": [QUESTION], "planner": {"mode": "rules"},
            "timings": {"total_ms": 1.0}}


def check_consistent(savings, browsed):
    """The three figures agree with each other and with the pages read."""
    assert savings["browsing_equiv_tokens"] == browsed
    assert savings["saved_tokens"] == max(
        0, browsed - savings["approx_tokens"])


class TestBrowsingTokens(unittest.TestCase):
    def test_counts_the_first_three_pages_that_were_read(self):
        self.assertEqual(mw.browsing_tokens([400, 0, 800, 1200, 9999]), 600)

    def test_no_page_read_is_zero(self):
        self.assertEqual(mw.browsing_tokens([]), 0)
        self.assertEqual(mw.browsing_tokens([0, 0]), 0)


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
        check_consistent(savings, BROWSED)

    def test_line_copies_the_used_and_saved_figures(self):
        self.answer_with(found([record()]))
        out = json.loads(server.web_search(QUESTION))
        savings = out["meta"]["savings"]
        self.assertEqual(out["savings_line"],
                         f"Thrifty Search tokens (estimate): "
                         f"{savings['approx_tokens']:,} used, "
                         f"{savings['saved_tokens']:,} saved")

    def test_no_claim_when_no_page_was_opened(self):
        for browsed in (0, None):
            self.answer_with(found([record()], browsed=browsed))
            out = json.loads(server.web_search(QUESTION))
            self.assertTrue(out["records"])
            self.assertNotIn("savings_line", out)
            self.assertNotIn("savings", out["meta"])

    def test_no_line_when_nothing_was_saved(self):
        self.answer_with(found([record()], browsed=1))
        out = json.loads(server.web_search(QUESTION))
        self.assertEqual(out["meta"]["savings"]["saved_tokens"], 0)
        self.assertNotIn("savings_line", out)

    def test_figure_follows_the_pages_and_survives_the_cache(self):
        self.patch(mw, "_search_all", mock.Mock(return_value=[
            {"title": f"Canberra {i}", "url": f"https://example.org/{i}",
             "snippet": "Canberra is the capital city of Australia.",
             "source": "bing"} for i in range(3)]))
        self.patch(mw, "_prefetch_extracts", mock.Mock())
        page = "Canberra is the capital city of Australia. " * 200
        self.patch(mw, "fetch_extract", mock.Mock(return_value=page))
        first = json.loads(server.web_search(QUESTION))
        check_consistent(first["meta"]["savings"], 3 * len(page) // 4)
        self.assertIn("savings_line", first)
        again = json.loads(server.web_search(QUESTION))
        self.assertTrue(again["meta"]["cache_hit"])
        self.assertEqual(again["savings_line"], first["savings_line"])

    def test_a_long_page_is_capped_and_a_blocked_one_ignored(self):
        self.patch(mw, "_search_all", mock.Mock(return_value=[
            {"title": "Canberra", "url": "https://example.org/long",
             "snippet": "Canberra is the capital city of Australia.",
             "source": "bing"},
            {"title": "Canberra city", "url": "https://example.org/blocked",
             "snippet": "Canberra is the capital city of Australia.",
             "source": "bing"}]))
        self.patch(mw, "_prefetch_extracts", mock.Mock())
        long = "Canberra is the capital city of Australia. " * 5000
        self.patch(mw, "fetch_extract", lambda url, max_chars=6000: (
            "Access denied. " * 500 if "blocked" in url else long)[:max_chars])
        out = json.loads(server.web_search(QUESTION))
        check_consistent(out["meta"]["savings"], mw.BROWSED_PAGE_CHARS // 4)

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

    def offer(self):
        return [{"title": "Sony WH-1000XM5 Headphones", "price": 300.0,
                 "seller": "Target", "url": "https://www.target.com/p/x",
                 "via": "web_page"}]

    def test_pages_opened_for_prices_are_counted(self):
        self.intake.side_effect = lambda *_: (
            self.offer(), {"page_chars": [8000, 4000]})
        for detail in ("0", "1"):
            with mock.patch.dict(os.environ,
                                 {"THRIFTY_SEARCH_PRODUCT_DETAIL": detail}):
                out = json.loads(server.product_search("Sony WH-1000XM5"))
            self.assertRegex(out["savings_line"],
                             r"^Thrifty Search tokens \(estimate\): "
                             r"[\d,]+ used, [\d,]+ saved$")
        self.assertNotIn("browsing_tokens", out["meta"])
        check_consistent(out["meta"]["savings"],
                         out["meta"]["savings"]["browsing_equiv_tokens"])
        self.assertGreaterEqual(
            out["meta"]["savings"]["browsing_equiv_tokens"], 3000)

    def test_a_reply_cached_by_an_older_version_claims_nothing(self):
        self.intake.return_value = (self.offer(), {})
        server.product_search("Sony WH-1000XM5")
        hit = mw._cache_get("pq", "Sony WH-1000XM5")
        hit["meta"].pop("browsing_tokens")
        hit["meta"]["savings"] = {"saved_tokens": 8000}
        mw._cache_put("pq", "Sony WH-1000XM5", hit)
        with mock.patch.dict(os.environ,
                             {"THRIFTY_SEARCH_PRODUCT_DETAIL": "1"}):
            out = json.loads(server.product_search("Sony WH-1000XM5"))
        self.assertTrue(out["meta"]["cache_hit"])
        self.assertNotIn("savings", out["meta"])
        self.assertNotIn("savings_line", out)

    def test_serper_prices_open_no_page_so_claim_nothing(self):
        for detail in ("0", "1"):
            env = {"SERPER_API_KEY": "fake-serper-key",
                   "THRIFTY_SEARCH_PRODUCT_DETAIL": detail}
            with mock.patch.dict(os.environ, env):
                self.fake_post(response(P.SHOPPING_URL, data={"shopping": [
                    {"price": "$300.00", "source": "Target",
                     "title": "Sony WH-1000XM5 Headphones"}]}))
                out = json.loads(server.product_search("Sony WH-1000XM5"))
            self.assertNotIn("savings_line", out)
            self.assertNotIn("savings", out.get("meta", {}))


if __name__ == "__main__":
    unittest.main()
