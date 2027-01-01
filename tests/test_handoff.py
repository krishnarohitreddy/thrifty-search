"""The `fallback` field of a refusal: reason, what was tried, next query."""
import unittest

from test_price_check import QUERY, TITLE, item, shopping

from thrifty_search import price_check as P


def fallback(query, *items):
    return P.evaluate(query, shopping(*items))["fallback"]


class TestReason(unittest.TestCase):
    def test_exact_refusals(self):
        cases = {
            "no_offers": (QUERY, ()),
            "no_trusted_seller": (QUERY, (item(source="eBay"),)),
            "condition_not_as_asked":
                (QUERY, (item(title=f"{TITLE} (Refurbished)"),)),
            "over_price_cap": (f"{QUERY} under $100", (item(),)),
            "no_matching_listing": (QUERY, (item(title="Sony WH-CH520"),)),
            "variant_not_confirmed":
                ("Kindle Scribe 64GB", (item(title="Kindle Scribe 32GB"),)),
        }
        for reason, (query, items) in cases.items():
            with self.subTest(reason):
                self.assertEqual(fallback(query, *items)["reason"], reason)

    def test_a_used_listing_of_another_model_is_not_a_condition_problem(self):
        got = fallback(QUERY, item(title="Sony WH-CH520 (Refurbished)"))
        self.assertEqual(got["reason"], "no_matching_listing")

    def test_new_units_only_when_a_refurbished_one_was_asked_for(self):
        got = fallback(f"refurbished {QUERY}", item())
        self.assertEqual(got["reason"], "condition_not_as_asked")
        self.assertNotIn("new", got["query"].split())

    def test_odd_price_from_a_title_silent_on_capacity(self):
        got = fallback(
            "Kindle Scribe 64GB",
            item("$100.00", title="Kindle Scribe"),
            item("$400.00", "eBay", title="Kindle Scribe 64GB"))
        self.assertEqual(got["reason"], "variant_not_confirmed")

    def test_category_refusals(self):
        rated = {"rating": 4.5, "ratingCount": 2}
        earbuds = {**item("$80.00", title="Soundcore Earbuds"), **rated}
        cases = {
            "no_offers": ("best earbuds under $50", ()),
            "over_price_cap": ("best earbuds under $50", (earbuds,)),
            "too_few_ratings": ("best earbuds", (earbuds,)),
            "no_matching_listing":
                ("best earbuds", (item(title="Earbuds (Renewed)"),)),
        }
        for reason, (query, items) in cases.items():
            with self.subTest(reason):
                got = fallback(query, *items)
                self.assertEqual((got["reason"], got["query"]), (reason, query))

    def test_an_answer_has_none(self):
        self.assertIsNone(fallback(QUERY, item()))
        self.assertNotIn("fallback", P.compact(
            P.evaluate(QUERY, shopping(item()))))


class TestQuery(unittest.TestCase):
    def test_keeps_seller_and_cap_and_asks_for_a_new_unit(self):
        cases = {
            f"cheapest {QUERY}?": f"{QUERY} new price",
            f"{QUERY} under $300 at Target":
                f"{QUERY} new price at Target under $300",
            f"{QUERY} under $299.99": f"{QUERY} new price under $299.99",
            f"{QUERY} new": f"{QUERY} new price",
            f"used {QUERY}": f"used {QUERY} price",
            "best earbuds under $50?": "best earbuds under $50",
        }
        for query, expected in cases.items():
            with self.subTest(query):
                self.assertEqual(P.fallback_query(query), expected)

    def test_nothing_to_search_for(self):
        for query in ("", "the", "cheapest one", "price of it?"):
            with self.subTest(query):
                self.assertEqual(P.fallback_query(query), "")
        self.assertEqual(P.check("x" * 300)["fallback"],
                         {"reason": "query_unclear"})


class TestTried(unittest.TestCase):
    def test_counts_listings_and_names_the_top_three_reasons(self):
        got = fallback(
            QUERY, *[item(source="eBay")] * 3,
            *[item(title=f"{TITLE} (Renewed)")] * 2,
            *[item(title="Sony WH-CH520")] * 2, item("free"))
        self.assertEqual(
            got["tried"], "Google Shopping: 8 listings (3 marketplace, "
            "2 used_or_refurbished, 2 model_mismatch)")

    def test_compact_reply_passes_it_on_and_stays_small(self):
        out = P.compact(P.evaluate(QUERY, shopping(item(source="eBay"))))
        self.assertEqual(out["fallback"]["query"], f"{QUERY} new price")
        self.assertLess(len(str(out)) // 4, 100)


if __name__ == "__main__":
    unittest.main()
