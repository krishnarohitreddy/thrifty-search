"""Category mode, cap parsing, bundle and variant rules, compact output. Offline."""
import json
import os
import unittest

from offline_support import OfflineTest, response

from thrifty_search import price_check as P
from thrifty_search import price_rules as R
from thrifty_search import server, spec


def item(title, price="$50.00", source="Best Buy", rating=4.5, count=1000, **extra):
    return {"title": title, "price": price, "source": source, "rating": rating,
            "ratingCount": count,
            "link": "https://www.google.com/search?q=x", **extra}


def rank(query, *items):
    return P.evaluate(query, {"shopping": list(items)})


class TestIntent(unittest.TestCase):
    def test_kinds_of_product_are_categories(self):
        for query in ("best earbuds under $50", "cheap robot vacuum for pet hair",
                      "wireless headphones", "best Sony headphones",
                      "what air fryer should i buy", "standing desk under $300",
                      "dog bed for large dogs", "best toys for 5 year old"):
            with self.subTest(query):
                self.assertIsNotNone(P.parse_category(query))

    def test_named_products_stay_exact(self):
        for query in ("Sony WH-1000XM5", "best price for Sony WH-1000XM5",
                      "cheap AirPods Pro 2", "cheapest Nintendo Switch OLED",
                      "Bose QuietComfort Ultra headphones under $400",
                      "Theragun Mini massage gun",
                      "Apple iPhone 15 Pro Max 256GB"):
            with self.subTest(query):
                self.assertIsNone(P.parse_category(query))

    def test_typos_are_read_without_rewriting_real_words(self):
        self.assertEqual(P.search_text("best wireles hedphones for runing"),
                         "wireless headphones for running")
        self.assertEqual(P.search_text("sonny WH-1000XM5"), "sony WH-1000XM5")
        self.assertIn("brita", P.search_text("Brita pitcher"))
        for query in ("Fitbit Charge 6", "Logitech MX Master 3S"):
            self.assertEqual(P.search_text(query), query)
        self.assertIn("powder", P.search_text("good protein powder"))


class TestCaps(unittest.TestCase):
    def test_cap_forms(self):
        for text, cap in (("x under $299.99", 299.99), ("x max $300", 300.0),
                          ("x $299.99 or less", 299.99), ("x under 40", 40.0),
                          ("x less than $1,200", 1200.0)):
            with self.subTest(text):
                self.assertEqual(P.parse_request(text).price_cap, cap)

    def test_sizes_and_capacities_are_not_caps(self):
        for text in ("iPhone 15 Pro Max 256GB", "laptop under 15 inch"):
            with self.subTest(text):
                self.assertIsNone(P.parse_request(text).price_cap)
        self.assertEqual(spec.build_spec("iPhone 15 Pro Max 256GB")["price_max"],
                         2500)
        self.assertEqual(spec.build_spec("headphones max $99.50")["price_max"],
                         99.5)


class TestCategoryRanking(unittest.TestCase):
    def test_review_weighting_beats_cheapness_and_thin_ratings(self):
        out = rank(
            "best headphones under $100",
            item("Zzz Headphones Nova", "$9.00", rating=5.0, count=3),
            item("Sony CH520 Headphones", "$40.00", rating=4.6, count=20000),
            item("JBL Tune Headphones", "$30.00", rating=4.5, count=9000),
            item("Anker Q20 Headphones", "$60.00", rating=4.4, count=5000),
        )
        self.assertEqual(out["mode"], "recommend")
        self.assertEqual([p["title"].split()[0] for p in out["picks"]],
                         ["Sony", "JBL", "Anker"])

    def test_excludes_what_cannot_be_recommended(self):
        bad = [
            item("Sony Headphones Case"),
            item("Sony Headphones Refurbished"),
            item("Sony Headphones Bundle"),
            item("Sony Headphones Pro", "$150.00"),
            item("Sony Headphones Market", source="eBay"),
            item("Sony Headphones Poor", rating=3.1),
        ]
        out = rank("best headphones under $100", *bad,
                   item("Sony CH520 Headphones"))
        self.assertEqual([p["title"] for p in out["picks"]],
                         ["Sony CH520 Headphones"])

    def test_one_entry_per_model_and_distinct_brands_first(self):
        out = rank(
            "best headphones",
            item("Sony CH520 Headphones Black", rating=4.8, count=900),
            item("Sony CH520 Headphones Blue", rating=4.8, count=900),
            item("Sony CH720 Headphones", rating=4.7, count=800),
            item("JBL Tune Headphones", rating=4.3, count=700),
            item("Anker Q20 Headphones", rating=4.2, count=600),
        )
        self.assertEqual([p["title"].split()[0] for p in out["picks"]],
                         ["Sony", "JBL", "Anker"])

    def test_refuses_when_nothing_is_under_the_cap(self):
        out = rank("best headphones under $20", item("Sony CH520 Headphones"))
        self.assertEqual(out["picks"], [])
        self.assertIn("lowest seen is $50", out["refusal"])


class TestExactRules(unittest.TestCase):
    def test_bundles_form_factors_and_editions_are_rejected(self):
        cases = [
            ("PlayStation 5 console", "Sony PlayStation 5 Console with Madden", "bundle"),
            ("PlayStation 5 console", "PlayStation 5 Console Digital", "variant_added"),
            ("Nintendo Switch OLED", "Nintendo Switch OLED with Mario Kart", "bundle"),
            ("Sony WH-1000XM5", "Sony WH-1000XM5 Headphones 2 Year Protection Plan", "bundle"),
            ("Sonos Era 100 speaker", "Sonos Era 100 Smart Speakers", "bundle"),
            ("Bose QuietComfort Ultra headphones",
             "Bose QuietComfort Ultra Earbuds", "wrong_form_factor"),
            ("Sonos Era 100", "Sonos Era 100 SL", "variant_added"),
            ("Logitech MX Master 3S", "Logitech MX Master 3S for Business",
             "special_edition"),
            ("Instant Pot Duo", "Star Wars Instant Pot Duo", "special_edition"),
        ]
        for query, title, reason in cases:
            with self.subTest(title):
                self.assertEqual(
                    R.rejection_reason(R.parse_query(query), title, "Target"), reason)

    def test_usual_spellings_of_the_asked_product_are_accepted(self):
        cases = [
            ("PS5 console", "Sony PlayStation 5 Slim Console"),
            ("Nintendo Switch OLED",
             "Nintendo Switch OLED Console with Blue and Red Joy-Con"),
            ("Apple AirPods Pro 2", "AirPods Pro 2"),
            ("KitchenAid KSM150 mixer", "KitchenAid Mixer KSM150PSER"),
            ("DeWalt DCD771C2 drill kit", "DeWalt 20V MAX Drill Kit DCD771C2"),
        ]
        for query, title in cases:
            with self.subTest(title):
                self.assertIsNone(
                    R.rejection_reason(R.parse_query(query), title, "Target"))

    def test_bundle_majority_does_not_drop_the_usual_price(self):
        title = "Nintendo Switch OLED"
        out = rank(title,
                   item(title, "$290.00", "GameStop"),
                   item(title, "$320.00", "Retro Games"),
                   item(title, "$540.00", "Macy's"),
                   item(title, "$570.00", "HSN"))
        self.assertEqual(out["trusted_pick"]["price"], 290.0)

    def test_refusal_names_near_misses_without_picking_them(self):
        out = P.compact(rank("Ninja AF101", item("Ninja Air Fryer")))
        self.assertNotIn("pick", out)
        self.assertEqual(out["near_misses"][0]["why_not"], "model_mismatch")


class TestUnseenQueryFindings(unittest.TestCase):
    def test_generic_needs_are_recommended(self):
        for query in ("air fryer for a family of 4", "car seat for newborn",
                      "standing desk 55 inch", "24 pack AA rechargeable batteries",
                      "replacement filter for Brita pitcher",
                      "case for iPhone 15 Pro", "Moccamaster coffee maker"):
            with self.subTest(query):
                self.assertIsNotNone(P.parse_category(query))

    def test_replacement_part_keeps_accessories(self):
        out = rank("replacement filter for Brita pitcher",
                   item("Brita Replacement Water Filter for Pitchers"),
                   item("Brita Water Pitcher"))
        self.assertIn("Filter", out["picks"][0]["title"])

    def test_accessory_must_fit_the_model(self):
        out = rank("case for iPhone 15", item("Spigen Case for iPhone 14"),
                   item("Spigen Case for iPhone 15"))
        self.assertEqual([p["title"] for p in out["picks"]],
                         ["Spigen Case for iPhone 15"])

    def test_plain_product_is_not_a_sub_variant(self):
        query = "Crocs Classic Clog"
        out = rank(query,
                   item("Crocs Women's Classic Floral Clog", "$30.00", "Target"),
                   item("Crocs Kids Classic Clog", "$25.00", "Target"),
                   item("Crocs Women's Classic Clog", "$40.00", "Kohl's"),
                   item("Crocs Classic Clog", "$50.00", "Zappos"))
        self.assertEqual(out["trusted_pick"]["price"], 50.0)
        only = rank(query, item("Crocs Women's Classic Clog", "$40.00"))
        self.assertIn("women", P.compact(only)["caveat"])

    def test_left_out_format_word_is_a_caveat_and_a_conflict_is_refused(self):
        query = "Atomic Habits hardcover"
        out = P.compact(rank(query, item("Atomic Habits", "$14.00", "Target")))
        self.assertEqual(out["pick"]["price"], 14)
        self.assertIn("hardcover", out["caveat"])
        out = rank(query, item("Atomic Habits Paperback", source="Target"),
                   item("Atomic Habits Workbook", source="Target"))
        self.assertIsNone(out["trusted_pick"])
        self.assertIsNone(
            R.rejection_reason(R.parse_query("Fitbit i.d. band 3"),
                               "Fitbit ID Band 3", "Target"))

    def test_carrier_priced_phone_is_excluded_or_caveated(self):
        query = "Apple iPhone 16 128GB"
        for title in ("Apple iPhone 16 128GB with activation",
                      "Apple iPhone 16 128GB (Verizon)",
                      "Apple iPhone 16 128GB Carrier Locked"):
            with self.subTest(title):
                self.assertIsNone(rank(query, item(title, "$400.00"))["trusted_pick"])
        full = "Apple iPhone 16 128GB Unlocked"
        out = P.compact(rank(query, item("Apple iPhone 16 128GB", "$400.00"),
                             item(full, "$800.00", "Shop A"),
                             item(full, "$820.00", "Shop B")))
        self.assertIn("carrier", out["caveat"])

    def test_silent_capacity_at_an_odd_price_is_dropped(self):
        query = "Apple iPhone 16 256GB"
        out = rank(query, item("Apple iPhone 16", "$500.00"),
                   item("Apple iPhone 16 256GB", "$900.00", "Target"))
        self.assertEqual(out["trusted_pick"]["price"], 900.0)

    def test_prices_have_two_decimals(self):
        out = P.compact(rank("Sony WH-1000XM5",
                             item("Sony WH-1000XM5", "$299.99", "Target"),
                             item("Sony WH-1000XM5", "$300.01", "Walmart"),
                             item("Sony WH-1000XM5", "$310.00", "Kohl's"),
                             item("Sony WH-1000XM5", "$320.00", "Best Buy")))
        self.assertEqual(out["typical_price"], 305.0)


class TestVersionsBrandsAndReviews(unittest.TestCase):
    def test_other_languages_editions_and_regions_are_skipped(self):
        query = "Atomic Habits paperback"
        for title in ("Atomic Habits (Spanish Edition) Paperback",
                      "Atomic Habits Edición Especial, incluye curso",
                      "Atomic Habits Anniversary Paperback",
                      "Atomic Habits Large Print", "Atomic Habits Course Included",
                      "Atomic Habits Japanese Version", "Atomic Habits - Audiobook",
                      "Atomic Habits: Hábitos Atómicos",
                      "Atomic Habits: Pequenos Hábitos da Vida"):
            with self.subTest(title):
                out = rank(query, item(title, "$9.00", "Target"),
                           item("Atomic Habits Paperback", "$14.00", "Walmart"))
                self.assertEqual(out["trusted_pick"]["price"], 14.0)
        self.assertIsNone(R.rejection_reason(
            R.parse_query("Atomic Habits Spanish Edition"),
            "Atomic Habits (Spanish Edition)", "Target"))

    def test_recommendations_skip_imports(self):
        out = rank("best headphones",
                   item("Sony CH520 Headphones Japan Version"),
                   item("JBL Tune Headphones"))
        self.assertEqual([p["title"] for p in out["picks"]], ["JBL Tune Headphones"])

    def test_parts_must_name_the_brand_they_fit(self):
        out = rank("replacement filter for Zerowater pitcher",
                   item("Purely Pitcher Replacement Filter"),
                   item("Replacement Filter for ZeroWater Pitcher"))
        self.assertEqual([p["title"] for p in out["picks"]],
                         ["Replacement Filter for ZeroWater Pitcher"])

    def test_thinly_rated_listings_are_not_used_as_padding(self):
        out = rank("best headphones", item("Sony CH520 Headphones"),
                   item("Zzz Headphones", rating=5.0, count=1))
        self.assertEqual(len(out["picks"]), 1)


class TestWorksPlatformsAndParts(unittest.TestCase):
    def test_a_sequel_is_not_the_asked_book(self):
        out = rank("Dune paperback",
                   item("Children of Dune Paperback", "$8.00", "Target"),
                   item("Dune Messiah", "$9.00", "Target"),
                   item("Dune by Frank Herbert (Paperback)", "$11.00", "Walmart"))
        self.assertEqual(out["trusted_pick"]["price"], 11.0)

    def test_a_game_is_exact_and_on_the_asked_platform(self):
        query = "Hollow Knight Switch"
        self.assertIsNone(P.parse_category(query))
        out = rank(query,
                   item("Hollow Knight - Nintendo Switch 2 Edition", "$10.00"),
                   item("Hollow Knight (Japan Import) Switch", "$11.00"),
                   item("Hollow Knight Silksong - Nintendo Switch", "$12.00"),
                   item("Hollow Knight - PlayStation 4", "$13.00"),
                   item("Hollow Knight - Nintendo Switch", "$15.00"))
        self.assertEqual(out["trusted_pick"]["price"], 15.0)
        for query in ("Nintendo Switch OLED", "Nintendo Switch 2 console"):
            self.assertFalse(R.is_game_query(query))

    def test_base_game_comes_instead_of_themed_editions(self):
        out = rank("Monopoly board game",
                   item("Monopoly Fortnite Edition Board Game", count=9000),
                   item("Hasbro Gaming Monopoly Classic Board Game", count=50))
        self.assertEqual([p["title"] for p in out["picks"]],
                         ["Hasbro Gaming Monopoly Classic Board Game"])

    def test_variant_words_are_not_the_classic_game(self):
        out = rank("Monopoly board game",
                   item("Monopoly Jackpot Card Game", count=9000),
                   item("Monopoly Vintage Bookshelf Board Game", count=8000),
                   item("Monopoly Board Game", "$20.00", count=300),
                   item("Hasbro Monopoly Classic Game", "$15.00", "Walmart", count=1400))
        self.assertEqual(out["picks"][0]["title"], "Hasbro Monopoly Classic Game")
        self.assertFalse([p for p in out["picks"]
                          if "Jackpot" in p["title"] or "Bookshelf" in p["title"]])
        only = rank("Monopoly board game", item("Monopoly Jackpot Card Game"))
        self.assertIn("variant", only["picks"][0]["why"])

    def test_non_us_shops_are_not_recommended(self):
        for seller in ("Popcultcha", "Toys R Us.com.au", "Argos"):
            with self.subTest(seller):
                out = rank("Monopoly board game",
                           item("Monopoly Board Game", source=seller))
                self.assertEqual(out["picks"], [])

    def test_packs_of_parts_are_allowed_and_refusals_name_listings(self):
        query = "replacement filter for Dyson V8"
        out = rank(query, item("Filter Replacement for Dyson V8 2 Pack"))
        self.assertEqual(len(out["picks"]), 1)
        named = rank(query, item("Filter for Dyson V8 Deluxe Vacuum"))
        self.assertEqual(len(named["picks"]), 1)
        thin = P.compact(rank(query, item("Filter for Dyson V8", count=2)))
        self.assertEqual(thin["near_misses"][0]["why_not"], "too few ratings to rank")


class TestCompactOutput(OfflineTest):
    def setUp(self):
        super().setUp()
        os.environ["SERPER_API_KEY"] = "fake-serper-key"

    def test_output_is_small_and_has_no_empties(self):
        link = "https://www.google.com/search?ibp=oshop&q=x&prds=" + "1" * 140
        for query, budget in (("Sony WH-1000XM5", 350), ("best headphones", 500)):
            with self.subTest(query):
                offers = [
                    {**item(f"{brand} WH-1000XM5 Headphones " + "long " * 20,
                            source=seller, count=900 + i), "link": link}
                    for i, (brand, seller) in enumerate(
                        [("Sony", "Target"), ("JBL", "Walmart"), ("Anker", "Kohl's")])
                ]
                self.fake_post(response(P.SHOPPING_URL, data={"shopping": offers}))
                text = server.product_search(query)
                self.assertLess(len(text) / 4, budget)
                self.assertNotIn("\n", text)
                out = json.loads(text)
                self.assertNotIn("rejection_reasons", out)
                self.assertFalse([k for k, v in out.items() if v in (None, "", [])])


if __name__ == "__main__":
    unittest.main()
