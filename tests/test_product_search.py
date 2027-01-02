"""product_search: Serper first, the free trust gate only when Serper errors.

Serper is faked at httpx.post and the free path at its live intake.
"""
import json
import os
import unittest
from unittest import mock

import httpx
from offline_support import OfflineTest, response

from thrifty_search import price_check as P
from thrifty_search import server

QUERY = "Sony WH-1000XM5"


def reply(*items):
    return response(P.SHOPPING_URL, data={"shopping": list(items)})


class Base(OfflineTest):
    def setUp(self):
        super().setUp()
        self.intake = self.patch(
            server.H, "_intake", mock.Mock(return_value=([], {})))

    def search(self):
        return json.loads(server.product_search(QUERY))


class TestWithSerperKey(Base):
    def setUp(self):
        super().setUp()
        os.environ["SERPER_API_KEY"] = "fake-serper-key"

    def test_serper_answer_is_used(self):
        self.fake_post(reply({"price": "$300.00", "source": "Target",
                              "title": "Sony WH-1000XM5 Headphones"}))
        out = self.search()
        self.assertEqual(out["source"], "serper_shopping")
        self.assertEqual(out["pick"]["price"], 300)
        self.intake.assert_not_called()

    def test_answer_with_nothing_passing_refuses_without_falling_back(self):
        answers = {
            "no offers": reply(),
            "only a marketplace": reply(
                {"price": "$200.00", "source": "eBay",
                 "title": "Sony WH-1000XM5"}),
        }
        for name, answer in answers.items():
            with self.subTest(name):
                for path in self.tmp.glob("shop_*"):
                    path.unlink()
                self.fake_post(answer, answer)
                out = self.search()
                self.assertLessEqual(set(out), {"refusal", "near_misses", "fallback"})
                self.assertLessEqual(len(out.get("near_misses", [])), 2)
                self.assertLess(len(json.dumps(out)) // 4, 120)
                self.assertTrue(out["refusal"].startswith("REFUSAL:"))
        self.intake.assert_not_called()

    def test_serper_error_falls_back_to_the_free_path(self):
        self.fake_post(return_value=response(P.SHOPPING_URL, 403, data={}))
        out = self.search()
        self.assertEqual(out["serper_error"],
                         "Serper returned HTTP 403")
        self.assertTrue(out["refusal"].startswith("REFUSAL:"))
        self.assertEqual(out["fallback"]["reason"], "no_offers")
        self.intake.assert_called()

    def test_serper_error_is_not_cached_with_the_fallback_answer(self):
        self.fake_post(side_effect=httpx.ConnectError("down"))
        first = self.search()
        calls = self.intake.call_count
        second = self.search()
        self.assertEqual(self.intake.call_count, calls)
        self.assertEqual(first["serper_error"], second["serper_error"])
        [stored] = self.cached_payloads("pq")
        self.assertNotIn("serper_error", stored["meta"])


class TestWithoutSerper(Base):
    def test_no_key_uses_only_the_free_path(self):
        post = self.fake_post()
        out = self.search()
        self.intake.assert_called()
        self.assertNotIn("serper_error", out)
        post.assert_not_called()

    def test_free_path_keeps_the_link_and_lists_the_pick_once(self):
        offers = [{"title": "Sony WH-1000XM5 Headphones", "price": price,
                   "seller": seller, "url": "https://www.bestbuy.com/x",
                   "via": "bing_shop"}
                  for price, seller in ((299.0, "Best Buy"), (305.0, "Walmart"))]
        self.intake.return_value = (offers, {})
        out = self.search()
        self.assertEqual(out["pick"]["url"], "https://www.bestbuy.com/x")
        self.assertEqual(out["alternatives"], [{"price": 305, "seller": "Walmart"}])

    def test_free_path_leads_with_the_store_asked_for(self):
        def offer(price, seller, title="YETI Rambler 30 oz Tumbler"):
            return {"title": title, "price": price, "seller": seller,
                    "url": f"https://www.{seller.lower().replace(' ', '')}.com/x",
                    "via": "bing_shop"}

        self.intake.return_value = (
            [offer(30.0, "Walmart"), offer(38.0, "Target")], {})
        out = json.loads(server.product_search("YETI Rambler 30 oz at Target"))
        self.assertEqual(out["pick"]["seller"], "Target")
        self.assertNotIn("caveat", out)
        self.intake.return_value = (
            [offer(600.0, "Walmart", "Samsung Galaxy S24 Phone")], {})
        out = json.loads(server.product_search(
            "Samsung Galaxy S24 128GB at Target"))
        self.assertEqual(out["pick"]["seller"], "Walmart")
        self.assertIn("no listing from Target", out["caveat"])
        self.assertIn("does not say 128gb", out["caveat"])

    def test_free_path_does_not_rank_a_category(self):
        out = json.loads(server.product_search("best headphones"))
        self.assertNotIn("pick", out)
        self.assertIn("SERPER_API_KEY", out["refusal"])
        self.assertEqual(out["fallback"]["reason"], "ranking_needs_key")
        self.assertEqual(out["fallback"]["query"], "best headphones")

    def free_refusal(self, query, *offers):
        self.intake.return_value = ([
            {"title": title, "price": 200.0, "seller": "eBay",
             "url": f"https://www.ebay.com/{n}", "via": "web_page"}
            for n, title in enumerate(offers)], {})
        return json.loads(server.product_search(query))["fallback"]

    def test_free_path_refusals_say_what_to_search_for(self):
        got = self.free_refusal(QUERY, "Sony WH-1000XM5 Headphones")
        self.assertEqual(got, {
            "reason": "no_trusted_seller",
            "tried": "Bing Shopping and web pages: 1 listing "
                     "(1 failed_trust_gate)",
            "query": "Sony WH-1000XM5 new price"})

    def test_free_path_names_the_condition_when_only_used_units_are_seen(self):
        got = self.free_refusal(QUERY, "Sony WH-1000XM5 Headphones (Renewed)")
        self.assertEqual(got["reason"], "condition_not_as_asked")

    def test_free_path_has_no_query_for_a_question_naming_no_product(self):
        got = self.free_refusal("cheapest one")
        self.assertEqual(got["reason"], "query_unclear")
        self.assertNotIn("query", got)

    def test_a_pick_carries_no_fallback(self):
        self.intake.return_value = ([
            {"title": "Sony WH-1000XM5 Headphones", "price": 299.0,
             "seller": "Best Buy", "url": "https://www.bestbuy.com/x",
             "via": "bing_shop"}], {})
        out = self.search()
        self.assertIn("pick", out)
        self.assertNotIn("fallback", out)

    def test_disabled_in_config_is_not_called(self):
        config = self.tmp / "off.toml"
        config.write_text("[sources.serper]\nenabled = false\n")
        os.environ["THRIFTY_SEARCH_CONFIG"] = str(config)
        os.environ["SERPER_API_KEY"] = "fake-serper-key"
        post = self.fake_post()
        self.search()
        self.intake.assert_called()
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
