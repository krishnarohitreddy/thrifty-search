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
import run_product_validation2 as validation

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


SCRIBE = {"id": 9, "kind": "exact", "query": "Kindle Scribe 64GB price"}
SCRIBE_PICK = {"title": "Kindle Scribe 64GB", "price": "$549.99",
               "seller": "Best Buy",
               "url": "https://www.google.com/shopping/product/1"
                      "?catalogid:456"}
SCRIBE_FEED = {"shopping": [
    {"title": "Kindle Scribe 64GB", "price": "$549.99", "source": "Best Buy",
     "link": "https://www.google.com/shopping/product/1?catalogid:456"}]}

BING_PAGE = """<html><head><title>Bose QC45</title></head><body>
<div data-price-display="$199.00"><a title="Best Buy"
href="https://www.bestbuy.com/x">Best Buy</a> Bose QC45 Headphones</div>
</body></html>"""
BOSE = {"id": 1, "kind": "exact", "query": "Bose QC45 price"}
BOSE_PICK = {"title": "Bose QC45", "price": 199, "seller": "Best Buy",
             "url": "https://www.bing.com/shop/productpage?q=qc45"}


class ProductValidation2Test(OfflineTest):
    def test_price_and_seller_parsing(self):
        self.assertEqual(validation.price_of("$1,299.00"), 1299.0)
        self.assertEqual(validation.price_of(199), 199.0)
        self.assertIsNone(validation.price_of("free"))
        self.assertEqual(validation.seller_key("Amazon.com"), "amazon")
        self.assertEqual(validation.seller_key("Best Buy"), "bestbuy")

    def test_condition_words(self):
        self.assertEqual(validation.condition_of("Quest 3 Refurbished"),
                         "refurbished")
        self.assertEqual(validation.condition_of("Quest 3 (Used)"), "used")
        self.assertEqual(validation.condition_of("Quest 3 Open Box"),
                         "open-box")
        self.assertEqual(validation.condition_of("Quest 3"), "new")

    def test_variants(self):
        self.assertEqual(validation.variants_of("Scribe 64 GB"), {"64gb"})
        self.assertEqual(validation.variants_of("TV 55 in"), {"55inch"})
        self.assertIn("20000mah",
                      validation.variants_of("20k power bank 20000mAh"))
        self.assertNotIn("4000mah", validation.variants_of("4K TV"))
        self.assertEqual(validation.variant_states({"64gb"}, {"64gb"}),
                         ["confirmed"])
        self.assertEqual(validation.variant_states({"64gb"}, {"128gb"}),
                         ["conflict"])
        self.assertEqual(validation.variant_states({"64gb"}, set()),
                         ["unstated"])

    def test_catalog_id(self):
        self.assertEqual(validation.catalog_id(SCRIBE_PICK["url"]), "456")
        self.assertIsNone(validation.catalog_id("https://example.com/x"))

    def test_feed_match_differs_and_absent(self):
        out = validation.verify_feed(SCRIBE_PICK, SCRIBE, SCRIBE_FEED)
        self.assertEqual(out["verdict"], "match")
        self.assertEqual(out["listing_price"], 549.99)
        feed = {"shopping": [{**SCRIBE_FEED["shopping"][0],
                              "price": "$449.99"}]}
        out = validation.verify_feed(SCRIBE_PICK, SCRIBE, feed)
        self.assertEqual(out["verdict"], "differs")
        out = validation.verify_feed(SCRIBE_PICK, SCRIBE, {"shopping": []})
        self.assertTrue(out["verdict"].startswith("differs: the pick is "
                                                  "absent"))

    def test_feed_unstated_variant_and_condition(self):
        feed = {"shopping": [{**SCRIBE_FEED["shopping"][0],
                              "title": "Kindle Scribe"}]}
        out = validation.verify_feed(SCRIBE_PICK, SCRIBE, feed)
        self.assertTrue(out["verdict"].startswith(
            "unverifiable: the listing title does not state"))
        feed = {"shopping": [{**SCRIBE_FEED["shopping"][0],
                              "title": "Kindle Scribe 64GB Refurbished"}]}
        out = validation.verify_feed(SCRIBE_PICK, SCRIBE, feed)
        self.assertTrue(out["verdict"].startswith("condition-mismatch"))

    def test_feed_ambiguous_and_missing(self):
        pick = {**SCRIBE_PICK, "url": "https://www.google.com/shopping/x"}
        item = {**SCRIBE_FEED["shopping"][0], "link": "https://g.example/1"}
        out = validation.verify_feed(pick, SCRIBE,
                                     {"shopping": [item, dict(item)]})
        self.assertTrue(out["verdict"].startswith(
            "unverifiable: several feed offers"))
        out = validation.verify_feed(SCRIBE_PICK, SCRIBE, None)
        self.assertTrue(out["verdict"].startswith("unverifiable"))

    def test_page_verdicts(self):
        def fetched(html):
            return mock.Mock(return_value=(BOSE_PICK["url"], html, 200))

        with mock.patch.object(validation, "fetch", fetched(BING_PAGE)):
            out = validation.verify(BOSE_PICK, BOSE)
        self.assertEqual(out["verdict"], "match")
        self.assertEqual(out["verified_via"], "listing page")

        dearer = BING_PAGE.replace("$199.00", "$229.00")
        with mock.patch.object(validation, "fetch", fetched(dearer)):
            self.assertEqual(validation.verify(BOSE_PICK, BOSE)["verdict"],
                             "differs")

        extra = ('<div data-price-display="$189.00"><a title="Best Buy" '
                 'href="https://www.bestbuy.com/y">Best Buy</a></div>')
        two = BING_PAGE.replace("</body>", extra + "</body>")
        with mock.patch.object(validation, "fetch", fetched(two)):
            verdict = validation.verify(BOSE_PICK, BOSE)["verdict"]
        self.assertTrue(verdict.startswith(
            "unverifiable: the pick's seller shows several"))

        other = BING_PAGE.replace("Best Buy", "Some Shop")
        with mock.patch.object(validation, "fetch", fetched(other)):
            verdict = validation.verify(BOSE_PICK, BOSE)["verdict"]
        self.assertTrue(verdict.startswith(
            "unverifiable: the pick's seller is not among"))

    def test_page_fetch_failures_are_reasons(self):
        with mock.patch.object(validation, "fetch",
                               side_effect=RuntimeError("boom")):
            verdict = validation.verify(BOSE_PICK, BOSE)["verdict"]
        self.assertTrue(verdict.startswith("unverifiable: listing fetch "
                                           "failed"))
        pick = {**BOSE_PICK, "url": None}
        self.assertEqual(validation.verify(pick, BOSE)["verdict"],
                         "unverifiable: pick carried no listing URL")

    def test_jsonld_offers(self):
        page = """<script type="application/ld+json">
{"@type": "Product", "name": "Bose QC45", "offers":
 {"price": "$199.00", "itemCondition": "https://schema.org/UsedCondition",
  "seller": {"name": "Best Buy"}}}</script>"""
        offers = validation.parse_jsonld_offers(page)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["price"], 199.0)
        self.assertEqual(offers[0]["seller"], "Best Buy")
        self.assertEqual(validation.condition_of(offers[0]["text"]), "used")

    def test_report_counts(self):
        row = {"id": 1, "kind": "exact", "query": "q", "pick": {"seller": "A"},
               "claimed_price": 10.0, "listing_price": 10.0,
               "pick_variant": "-", "pick_condition": "new",
               "page_variant": "-", "page_condition": "new",
               "verdict": "match", "verified_via": "listing page",
               "refusal": None}
        refused = {"id": 2, "kind": "exact", "query": "q2", "pick": None,
                   "verdict": None, "refusal": "no listing matched"}
        text = validation.report([row, refused], "KEYLESS")
        self.assertIn("2 questions, 1 returned a price.", text)
        self.assertIn("1 verified (1 via listing page), 1 matched", text)


if __name__ == "__main__":
    unittest.main()
