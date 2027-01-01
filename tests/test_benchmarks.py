"""The benchmarks' scoring and bookkeeping, without any search."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from offline_support import OfflineTest

sys.path.insert(0, str(Path(__file__).parents[1] / "eval"))

import benchmark_common as common
import run_benchmark as web
import run_product_benchmark as product

SPEC = {"id": 1, "kind": "exact", "query": "q",
        "must": ["bose", "quietcomfort45/qc45"], "not": ["case"]}


class WebBenchmarkTest(OfflineTest):
    def test_default_questions_are_the_fifty_paired_ones(self):
        self.assertEqual(len(web.load_questions("fair50")), 50)
        self.assertEqual(len(web.load_questions("holdout", 3)), 3)

    def test_table_counts_and_lists_misses(self):
        rows = [{"id": 1, "pass": True, "tokens": 100},
                {"id": 2, "pass": False, "tokens": 300}]
        text = web.table({"engine": rows, "regular": rows})
        self.assertIn("| Thrifty Search | 1/2 | 50.0% | 200 |", text)
        self.assertIn("Regular search missed ids: 2", text)

    def test_isolation_drops_keys_and_extra_traffic(self):
        with mock.patch.dict(os.environ, {"SERPER_API_KEY": "x",
                                          "OPENAI_API_KEY": "y"}):
            common.isolate(str(self.tmp), keyless=True)
            self.assertNotIn("SERPER_API_KEY", os.environ)
            self.assertNotIn("OPENAI_API_KEY", os.environ)
            self.assertEqual(os.environ["THRIFTY_SEARCH_BLOCKLISTS"], "0")
            self.assertEqual(os.environ["THRIFTY_SEARCH_QUAD9"], "0")


class ProductBenchmarkTest(OfflineTest):
    def test_identity_check(self):
        self.assertTrue(product.right_product("Bose QC45 Headphones", SPEC))
        self.assertFalse(product.right_product("Case for Bose QC45", SPEC))
        self.assertFalse(product.right_product("Bose QC45 Refurbished", SPEC))
        self.assertFalse(product.right_product("Bose QC35", SPEC))

    def test_budget(self):
        spec = {**SPEC, "max_price": 100}
        pick = {"title": "Bose QC45", "price": 101}
        self.assertFalse(product.pick_is_right(pick, spec))
        self.assertTrue(product.pick_is_right({**pick, "price": 99}, spec))

    def test_baseline_price_must_sit_beside_the_product(self):
        self.assertTrue(product.mentions_price("Bose QC45 now $199.00", SPEC))
        self.assertFalse(product.mentions_price("Bose QC45" + " x" * 200
                                                + " $9", SPEC))

    def test_page_verdicts(self):
        pick = {"title": "Bose QC45", "price": 199}
        page = {"status": "ok", "products": [
            {"name": "Bose QC45 case", "price": "$199"},
            {"name": "Bose QC45", "price": "$229.00"}]}
        self.assertEqual(product.judge_page(page, pick, SPEC),
                         ("differs", 229.0))
        page["products"][1]["price"] = "$199.00"
        self.assertEqual(product.judge_page(page, pick, SPEC)[0], "match")
        for unread in ({"status": "blocked"}, {"status": "ok"}):
            verdict = product.judge_page(unread, pick, SPEC)[0]
            self.assertTrue(verdict.startswith("unverified"))

    def test_seller_domains(self):
        self.assertEqual(product.seller_domain("Best Buy"), "bestbuy.com")
        self.assertEqual(product.seller_domain("Amazon.com"), "amazon.com")
        self.assertEqual(product.seller_domain("B&H Photo"),
                         "bhphotovideo.com")

    def test_summary_keeps_unverified_apart(self):
        row = {"id": 1, "query": "q", "engine_found": True,
               "engine_right": True, "baseline_found": False,
               "engine_tokens": 100, "baseline_tokens": 900,
               "verdict": "unverified: page blocked"}
        text = product.summary([row])
        self.assertIn("0/0 checked; 1 unverified", text)
        self.assertEqual(product.misses([row]), "none")

    def test_question_set(self):
        rows = json.loads(product.QUESTIONS.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 50)
        self.assertEqual(len({r["id"] for r in rows}), 50)


if __name__ == "__main__":
    unittest.main()
