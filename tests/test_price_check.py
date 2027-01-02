"""price_check.py: request parsing, evaluation and the Serper call (faked)."""
import os
import time
import unittest

import httpx
from offline_support import OfflineTest, response

from thrifty_search import price_check as P

QUERY = "Sony WH-1000XM5"
TITLE = "Sony WH-1000XM5 Wireless Headphones"


def item(price="$300.00", source="Best Buy", title=TITLE,
         link="https://www.google.com/shopping/product/1"):
    return {"price": price, "source": source, "title": title, "link": link}


def shopping(*items):
    return {"shopping": list(items)}


def reply(*items):
    return response(P.SHOPPING_URL, data=shopping(*items))


class TestParseRequest(unittest.TestCase):
    def test_splits_product_cap_and_seller(self):
        cases = {
            "what is the cheapest price for Sony WH-1000XM5?":
                (QUERY, None, None),
            "Sony WH-1000XM5 under $300": (QUERY, 300.0, None),
            "Sony WH-1000XM5 under $1,000": (QUERY, 1000.0, None),
            "Sony WH-1000XM5 $500 or less on Best Buy?":
                (QUERY, 500.0, "Best Buy"),
            "Apple iPhone 15 Pro Max 256GB":
                ("Apple iPhone 15 Pro Max 256GB", None, None),
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                got = P.parse_request(query)
                self.assertEqual(
                    (got.product, got.price_cap, got.seller), expected)

    def test_cap_with_cents(self):
        got = P.parse_request("Sony WH-1000XM5 under $299.99")
        self.assertEqual((got.product, got.price_cap), (QUERY, 299.99))

    def test_cap_with_cents_or_less(self):
        got = P.parse_request("Sony WH-1000XM5 $299.99 or less")
        self.assertEqual((got.product, got.price_cap), (QUERY, 299.99))

    def test_max_dollar_amount_is_a_cap(self):
        got = P.parse_request("Sony WH-1000XM5 max $300")
        self.assertEqual((got.product, got.price_cap), (QUERY, 300.0))


class TestEvaluate(unittest.TestCase):
    def test_cheapest_trusted_offer_wins_over_a_cheaper_untrusted_one(self):
        out = P.evaluate(QUERY, shopping(
            item("$320.00", "Target"), item("$300.00", "Best Buy"),
            item("$250.00", "eBay")))
        self.assertEqual(out["trusted_pick"]["seller"], "Best Buy")
        self.assertEqual([o["price"] for o in out["offers_passed_gate"]],
                         [300.0, 320.0])
        self.assertEqual(out["raw_cheapest_gate_off"]["rejected_because"],
                         "marketplace")
        self.assertEqual(out["untrusted_offers"][0]["reason"], "marketplace")
        self.assertIs(out["trusted_pick"]["seller_verified"], False)
        self.assertIsNone(out["refusal"])

    def test_far_cheaper_trusted_offer_is_flagged_not_picked(self):
        out = P.evaluate(QUERY, shopping(
            item("$90.00", "Walmart"), item("$300.00", "Target"),
            item("$320.00", "Best Buy")))
        self.assertEqual(out["trusted_pick"]["price"], 300.0)
        self.assertEqual([o["price"] for o in out["flagged_outliers"]],
                         [90.0])
        self.assertEqual(out["rejection_reasons"], {"price_outlier": 1})
        self.assertEqual(out["raw_cheapest_gate_off"]["rejected_because"],
                         "price_outlier")

    def test_price_cap_and_wanted_seller(self):
        out = P.evaluate(
            "Sony WH-1000XM5 under $310 at Target",
            shopping(item("$300.00", "Target.com"), item("$299.00"),
                     item("$350.00", "Walmart")))
        self.assertEqual(out["target_seller_pick"]["price"], 300.0)
        self.assertEqual(out["rejection_reasons"], {"over_price_cap": 1})

    def test_the_store_asked_for_leads_even_when_dearer(self):
        query = "YETI Rambler 30 oz tumbler at {}"
        title = "YETI Rambler 30 oz Tumbler"
        cheap = item("$30.00", "Cabela's", title)
        for store, source in (("Target", "Target"),
                              ("Home Depot", "The Home Depot")):
            out = P.compact(P.evaluate(
                query.format(store), shopping(cheap, item("$38.00", source, title))))
            self.assertEqual(out["pick"]["seller"], source)
            self.assertEqual(out["alternatives"],
                             [{"price": 30, "seller": "Cabela's"}])
            self.assertNotIn("caveat", out)

    def test_a_price_from_another_store_says_so(self):
        out = P.compact(P.evaluate(
            "YETI Rambler 30 oz tumbler at Target",
            shopping(item("$30.00", "Cabela's", "YETI Rambler 30 oz Tumbler"))))
        self.assertEqual(out["pick"]["seller"], "Cabela's")
        self.assertIn("no listing from Target passed", out["caveat"])

    def test_unstated_size_is_said_and_a_title_that_states_it_wins(self):
        query = "Kindle Scribe 64GB"
        silent = item("$390.00", "Target", "Amazon Kindle Scribe")
        stated = item("$400.00", "Walmart", "Amazon Kindle Scribe 64-GB")
        out = P.compact(P.evaluate(query, shopping(silent)))
        self.assertIn("title does not say 64gb", out["caveat"])
        out = P.compact(P.evaluate(query, shopping(silent, stated)))
        self.assertEqual(out["pick"]["seller"], "Walmart")
        self.assertNotIn("caveat", out)
        self.assertEqual(out["alternatives"], [
            {"price": 390, "seller": "Target", "unstated": "64gb"}])

    def test_over_the_cap_still_names_the_lowest_price(self):
        out = P.evaluate(
            "Kindle Scribe 64GB under $50",
            shopping(item("$390.00", "Target", "Amazon Kindle Scribe"),
                     item("$400.00", "Walmart", "Amazon Kindle Scribe 64GB")))
        self.assertIn("matching price seen is $390", out["refusal"])

    def test_a_ranked_pick_marks_a_size_its_title_leaves_out(self):
        def rated(title, seller):
            return {**item("$90.00", seller, title), "rating": 4.7,
                    "ratingCount": 900}

        out = P.compact(P.evaluate(
            "Lodge 6 quart enameled Dutch oven",
            shopping(rated("Lodge Enameled Dutch Oven", "Target"))))
        self.assertEqual(out["picks"][0]["unstated"], "6 quart")
        out = P.compact(P.evaluate(
            "Lodge 6 quart enameled Dutch oven",
            shopping(rated("Lodge 6-Qt Enameled Dutch Oven", "Target"))))
        self.assertNotIn("unstated", out["picks"][0])

    def test_only_plain_dollar_prices_are_used(self):
        bad = ["$20/mo", "$10 - $20", "€299.00", "299.00", "$0", "", None, 299]
        out = P.evaluate(QUERY, shopping(
            *(item(price) for price in bad), item("$1,299.99"), "junk"))
        self.assertEqual(out["n_trusted"], 1)
        self.assertEqual(out["trusted_pick"]["price"], 1299.99)
        self.assertEqual(out["rejection_reasons"],
                         {"malformed_offer": 1, "unreadable_price": len(bad)})

    def test_only_https_google_links_are_passed_on(self):
        for link in ("http://google.com/x", "https://google.com.evil.example",
                     "https://google.com@evil.example/x", "https://[bad",
                     None, 5):
            with self.subTest(link=link):
                out = P.evaluate(QUERY, shopping(item(link=link)))
                self.assertIsNone(out["trusted_pick"]["url"])

    def test_control_characters_are_stripped_from_third_party_text(self):
        out = P.evaluate(QUERY, shopping(item(
            title="Sony\x1b WH-1000XM5\n\u202e Headphones")))
        self.assertTrue(out["trusted_pick"]["title"].isprintable())

    def test_refuses_and_says_why(self):
        cases = {
            "no offers": (shopping(), "returned no offers"),
            "nothing passes": (shopping(item(source="eBay")),
                               "no listing matched"),
        }
        for name, (data, message) in cases.items():
            with self.subTest(name):
                out = P.evaluate(QUERY, data)
                self.assertIsNone(out["trusted_pick"])
                self.assertEqual(out["offers_passed_gate"], [])
                self.assertIn(message, out["refusal"])


class TestCheckAndFetch(OfflineTest):
    KEY = "fake-serper-key"

    def setUp(self):
        super().setUp()
        os.environ["SERPER_API_KEY"] = self.KEY

    def test_sends_the_documented_request(self):
        post = self.fake_post(reply(item()))
        P.check("Sony WH-1000XM5 under $400 at Best Buy")
        post.assert_called_once_with(
            P.SHOPPING_URL, json={"q": QUERY, "gl": "us", "num": 40},
            headers={"X-API-KEY": self.KEY}, timeout=P.TIMEOUT)

    def test_repeat_is_served_from_cache(self):
        post = self.fake_post(reply(item()))
        first, second = P.check(QUERY), P.check(QUERY + " under $400")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(
            (first["meta"]["cache_hit"], second["meta"]["cache_hit"]),
            (False, True))

    def test_expired_cache_is_fetched_again(self):
        post = self.fake_post(reply(item("$300.00")), reply(item("$280.00")))
        P.check(QUERY)
        old = time.time() - 24 * 3600
        for path in self.tmp.glob("shop_*.json"):
            os.utime(path, (old, old))
        self.assertEqual(P.check(QUERY)["trusted_pick"]["price"], 280.0)
        self.assertEqual(post.call_count, 2)

    def asked(self, post):
        return [call.kwargs["json"]["q"] for call in post.call_args_list]

    def test_a_refusal_gets_one_reworded_search(self):
        used = item("$150.00", "eBay")
        cases = {
            "Sony WH-1000XM5 wireless headphones": "sony wh1000xm5",
            "Sonos Move 2": "Sonos Move 2 new",
        }
        for query, second in cases.items():
            with self.subTest(query):
                good = item(title="Sony WH-1000XM5" if "Sony" in query else query)
                post = self.fake_post(reply(used), reply(used, good))
                out = P.check(query)
                self.assertEqual(out["trusted_pick"]["seller"], "Best Buy")
                self.assertEqual(self.asked(post), [query, second])
                self.assertEqual(out["meta"]["searches"], [query, second])
                self.assertEqual(len(out["untrusted_offers"]),
                                 1 if "Sony" in query else 0)

    def test_a_missing_store_gets_one_search_that_names_it(self):
        post = self.fake_post(reply(item("$280.00")),
                              reply(item("$300.00", "Target")))
        out = P.check(QUERY + " at Target")
        self.assertEqual(out["trusted_pick"]["seller"], "Target")
        self.assertEqual(self.asked(post), [QUERY, QUERY + " Target"])

    def test_no_second_search_when_it_cannot_help(self):
        cases = {
            QUERY: item(),
            QUERY + " under $100": item(),
            QUERY + " on eBay": item(),
            "best headphones under $50": item(),
        }
        for query, found in cases.items():
            with self.subTest(query):
                for path in self.tmp.glob("shop_*"):
                    path.unlink()
                post = self.fake_post(reply(found), reply(found))
                P.check(query)
                self.assertEqual(post.call_count, 1)
        os.environ[P.RETRY_ENV] = "0"
        post = self.fake_post(reply())
        self.assertTrue(P.check("Bose QuietComfort 45")["refusal"])
        self.assertEqual(post.call_count, 1)

    def test_a_failed_second_search_keeps_the_first_answer(self):
        self.fake_post(reply(item()), httpx.ReadTimeout("slow"))
        out = P.check(QUERY + " at Target")
        self.assertEqual(out["trusted_pick"]["seller"], "Best Buy")
        self.assertIn("no listing from Target", out["caveat"])

    def test_useless_queries_refuse_without_spending_credits(self):
        post = self.fake_post()
        for query in ("", "   ", "x" * (P.MAX_QUERY_LENGTH + 1),
                      "the"):
            with self.subTest(query=query[:30]):
                self.assertTrue(
                    P.check(query)["refusal"].startswith("REFUSAL:"))
        post.assert_not_called()

    def test_every_failure_raises_serper_error_and_caches_nothing(self):
        url = P.SHOPPING_URL
        failures = {
            "HTTP 403": response(url, 403, data={}),
            "HTTP 429": response(url, 429, data={}),
            "HTTP 500": response(url, 500, data={}),
            "ReadTimeout": httpx.ReadTimeout("slow"),
            "ConnectError": httpx.ConnectError("down"),
            "JSONDecodeError": response(url, text="<html>"),
            "no shopping list": response(url, data={"message": "x"}),
        }
        post = self.fake_post()
        for expected, failure in failures.items():
            with self.subTest(expected):
                post.side_effect = [failure]
                with self.assertRaisesRegex(P.SerperError, expected):
                    P.check(QUERY)
        self.assertEqual(list(self.tmp.glob("shop_*")), [])

    def test_unwritable_cache_still_answers(self):
        self.fake_post(reply(item()))
        self.patch(P.mw, "_cache_put",
                   unittest.mock.Mock(side_effect=PermissionError("no")))
        self.assertEqual(P.check(QUERY)["trusted_pick"]["price"], 300.0)


if __name__ == "__main__":
    unittest.main()
