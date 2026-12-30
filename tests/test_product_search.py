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
                self.fake_post(answer)
                out = self.search()
                self.assertLessEqual(set(out), {"refusal", "near_misses"})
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

    def test_free_path_does_not_rank_a_category(self):
        out = json.loads(server.product_search("best headphones"))
        self.assertNotIn("pick", out)
        self.assertIn("SERPER_API_KEY", out["refusal"])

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
