"""
Unit tests for hybrid.py — the DETERMINISTIC stages (Part A) must be
provably repeatable; the Part B tests only pin down the stand-in
heuristics' behaviour on the exact round-2 failure cases.

Run: python3 -m unittest test_hybrid -v
"""

import base64
import random
import unittest
from urllib.parse import quote

from thrifty_search import hybrid as H


def aclick(dest: str) -> str:
    """Build a Bing ad click-through URL the way Bing serves it:
    u = base64(url-encoded destination), whole value is the payload
    (it starts with 'a' naturally because 'https' encodes that way)."""
    u = base64.urlsafe_b64encode(quote(dest).encode()).decode().rstrip("=")
    assert u.startswith("aHR0")  # realistic shape, like real Bing ads
    return f"https://www.bing.com/aclick?ld=xyz&u={u}&rlid=1"

TV_SPEC = {"required": ["65"], "class_any": ["tv", "television", "uhd",
                                             "4k", "2160p", "qled", "oled"],
           "exclude": ["mount", "stand", "soundbar", "antenna", "remote",
                       "bezel"],
           "price_min": 150, "price_max": 500,
           "canonical": "65 inch 4K TV"}

SONY_SPEC = {"required": ["sony"], "model_regex": r"wh1000xm5",
             "class_any": ["headphone", "headphones", "wireless"],
             "exclude": ["case", "cover", "earpad", "cushion", "strap"],
             "price_min": 120, "price_max": 450,
             "canonical": "Sony WH-1000XM5 headphones"}


def offer(title, price, seller, via="bing_shop"):
    return {"title": title, "price": price, "seller": seller,
            "url": "https://example.com/x", "via": via}


class TestNormalizePrice(unittest.TestCase):
    def test_currency_forms(self):
        self.assertEqual(H.normalize_price("$1,299.99"), 1299.99)
        self.assertEqual(H.normalize_price("1299.99"), 1299.99)
        self.assertEqual(H.normalize_price(59.99), 59.99)
        self.assertEqual(H.normalize_price("$60"), 60.0)
        self.assertEqual(H.normalize_price("US $1,050.00 each"), 1050.0)

    def test_garbage(self):
        self.assertIsNone(H.normalize_price("free"))
        self.assertIsNone(H.normalize_price(None))
        self.assertIsNone(H.normalize_price(""))


class TestSpecMatch(unittest.TestCase):
    def test_model_regex_variants(self):
        for t in ["Sony WH-1000XM5 Wireless Headphones",
                  "Sony Wh-1000Xm5 Headphones",
                  "SONY WH1000XM5/B Wireless Industry-Leading"]:
            self.assertTrue(H.spec_match(t, SONY_SPEC), t)

    def test_model_regex_rejects_wrong_model(self):
        self.assertFalse(H.spec_match("Sony WH-1000XM4 Wireless Headphones",
                                      SONY_SPEC))

    def test_bezel_is_not_a_tv(self):
        # Round-2 failure #1: the $197.99 Samsung Frame *bezel* has the
        # brand + size but NO TV class token -> deterministic reject.
        self.assertFalse(H.spec_match(
            "Samsung 65-Inch The Frame Custom Bezel - Brown", TV_SPEC))
        self.assertFalse(H.spec_match(
            "Samsung 65-Inch The Frame Custo…", TV_SPEC))  # truncated too

    def test_real_tvs_pass(self):
        for t in ['Onn 65" Class 4K (2160P) Roku Smart TV',
                  'TCL 65" Class 4K (2160P) Smart LED TV',
                  "Samsung 65-Inch The Frame TV 4K QLED"]:
            self.assertTrue(H.spec_match(t, TV_SPEC), t)


class TestHardFilter(unittest.TestCase):
    def test_accessory_keyword_rejected(self):
        kept, rej = H.hard_filter(
            [offer('TCL 65" 4K TV Wall Mount Bracket', 249.99, "Walmart")],
            TV_SPEC)
        self.assertEqual(kept, [])
        self.assertEqual(rej[0]["reason"], "accessory_or_junk_keyword")

    def test_price_band(self):
        kept, rej = H.hard_filter(
            [offer('Onn 65" 4K Roku TV', 99.0, "Walmart")], TV_SPEC)
        self.assertEqual(kept, [])
        self.assertEqual(rej[0]["reason"], "price_out_of_band")

    def test_seller_side_exclusion(self):
        # Round-2 hotel failure: excludes were title-only in round 2, so
        # an Etsy gift card titled like a hotel survived. Seller counts.
        spec = {"required": ["chicago"],
                "class_any": ["hotel", "inn", "suites", "motel"],
                "seller_exclude": ["etsy", "giftly", "giftory"],
                "price_min": 30, "price_max": 600}
        kept, rej = H.hard_filter(
            [offer("Hotel Lincoln - Chicago", 35.0, "Etsy")], spec)
        self.assertEqual(kept, [])
        self.assertEqual(rej[0]["reason"], "excluded_seller")

    def test_dedup_keeps_lowest_per_product_seller(self):
        a = offer('Onn 65" Class 4K Roku TV', 210.0, "Walmart")
        b = offer('Onn 65" Class 4K Roku TV', 196.0, "Walmart")
        kept, rej = H.hard_filter([a, b], TV_SPEC)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["price"], 196.0)
        self.assertEqual(rej[0]["reason"], "duplicate_higher_price")


class TestDeterminism(unittest.TestCase):
    OFFERS = [
        offer('Onn 65" Class 4K (2160P) Roku Smart TV', 196.0, "eBay"),
        offer("Samsung 65-Inch The Frame Custom Bezel", 197.99, "Samsung"),
        offer('TCL 65" Class 4K Smart LED TV', 216.0, "TCL", "bing_shop_ad"),
        offer('TCL 65" Class 4K Smart LED TV', 229.99, "Target"),
        offer('Westinghouse 65" 4K UHD Roku TV', 329.99, "BJs wholesale"),
        offer('LG 65" 4K UHD TV', 329.99, "Abt Electronics"),
    ]

    def test_pick_is_shuffle_invariant(self):
        base = H.run_core(list(self.OFFERS), TV_SPEC)
        for seed in range(25):
            shuffled = list(self.OFFERS)
            random.Random(seed).shuffle(shuffled)
            again = H.run_core(shuffled, TV_SPEC)
            self.assertEqual(base["raw_cheapest"], again["raw_cheapest"])
            self.assertEqual(base["trusted_pick"], again["trusted_pick"])

    def test_bezel_never_the_pick(self):
        core = H.run_core(list(self.OFFERS), TV_SPEC)
        self.assertNotIn("Bezel", core["raw_cheapest"]["title"])
        self.assertTrue(any(r["offer"]["title"].startswith("Samsung 65")
                            and r["reason"] == "spec_mismatch"
                            for r in core["rejected"]))


class TestQualityLayerOnRound2Failures(unittest.TestCase):
    """Part B stand-in heuristics vs the exact round-2 failure data."""

    def test_airpods_110_flagged_not_crowned(self):
        offers = [
            # Title as Bing actually serves it (truncated at "Magsaf…")
            # — the quality layer, not the keyword filter, must catch it.
            offer("Apple Airpods Pro 2nd Gen Magsaf…", 110.0, "Apple"),
            offer("Apple Airpods Pro 2nd Generation", 110.0, "eBay",
                  "bing_shop_ad"),
            offer("Airpods Pro 2nd Generation Brand New", 117.99,
                  "PricePretzel US"),
            offer("Apple Airpods Pro (2Nd Generation) Wireless", 259.99,
                  "Walmart"),
            offer("Apple Airpods Pro 2 Wireless Earbuds", 262.95,
                  "Amazon.com"),
        ]
        spec = {"required": ["airpods", "pro"],
                "class_any": ["generation", "gen", "magsafe", "earbuds"],
                "exclude": ["case", "tips", "cover", "strap"],
                "price_min": 110, "price_max": 280,
                "canonical": "Apple AirPods Pro 2nd generation"}
        core = H.run_core(offers, spec)
        cheap = [o for o in core["offers"] if o["price"] == 110.0]
        self.assertTrue(cheap and all(not o["trusted"] for o in cheap))
        self.assertGreaterEqual(core["trusted_pick"]["price"], 200.0)

    def test_dyson_outlier_flagged_mainstream_crowned(self):
        offers = [
            offer("Dyson V8 Animal Cord-Free Cordless Vacuum", 101.59,
                  "Dyson"),
            offer("Used Dyson V10 Animal - Body Only", 119.99, "eBay",
                  "bing_shop_ad"),
            offer("Dyson V8 Cyclone Cordless Stick Vacuum", 289.98, "QVC"),
            offer("Dyson V8 Cyclone Cordless Stick Vacuum", 299.99,
                  "Target"),
            offer("Dyson V8 Cordless Vacuum", 375.0, "Amazon.com"),
            offer("Dyson V8 Cyclone (Newest Model)", 399.99, "Best Buy"),
        ]
        # No class_any for Dyson: the model regex IS the class signal
        # (round-2 titles are truncated — "Cord-Free Cordle…" contains
        # neither "vacuum" nor a complete "cordless").
        spec = {"required": ["dyson"], "model_regex": r"v(8|10|11|12|15)",
                "exclude": ["filter", "charger", "dock", "attachment"],
                "price_min": 80, "price_max": 900,
                "canonical": "Dyson cordless vacuum"}
        core = H.run_core(offers, spec)
        by_price = {o["price"]: o for o in core["offers"]}
        self.assertFalse(by_price[101.59]["trusted"])
        self.assertFalse(by_price[119.99]["trusted"])  # used + body only
        self.assertEqual(core["trusted_pick"]["price"], 289.98)
        self.assertEqual(core["trusted_pick"]["seller"], "QVC")

    def test_destination_domain_decoding(self):
        self.assertEqual(
            H.destination_domain(aclick("https://www.temu.com/ul/x.html")),
            "temu.com")
        self.assertEqual(
            H.destination_domain("https://www.walmart.com/ip/123"), "walmart.com")
        # Bing productdetails pages carry no destination -> unverifiable
        self.assertIsNone(H.destination_domain(
            "https://www.bing.com/shop/productdetails?q=x&goid=1"))
        self.assertIsNone(H.destination_domain(""))

    def test_seller_misattribution_poisons_nothing(self):
        # Round-3 live finding: ads CLAIM 'Apple' but land on Temu /
        # PricePretzel, and a swarm of them dragged the 'first-party'
        # median to $120 so $110 junk scored as normal. Verified domains
        # must decide the tier, not the claimed seller string.
        spec = {"required": ["airpods", "pro"],
                "class_any": ["generation", "gen", "magsafe", "earbuds"],
                "feature_any": ["2nd", "pro2"],
                "exclude": ["tips", "cover", "strap"],
                "price_min": 110, "price_max": 280,
                "canonical": "Apple AirPods Pro 2nd generation"}
        offers = [
            offer("Apple Airpods Pro 2nd Generation", 249.99, "Apple"),
            offer("Apple Airpods Pro (2Nd Generation) Wireless", 259.99,
                  "Walmart"),
            offer("Apple Airpods Pro 2 Wireless Earbuds", 262.95,
                  "Amazon.com"),
            offer("Apple Airpods Pro 2nd Gen Magsaf…", 110.0, "Apple"),
            {**offer("Apple Airpods Pro 2nd Generation W…", 119.0, "Apple",
                     "bing_shop_ad"),
             "url": aclick("https://us.pricepretzel.com/us/detail/123")},
        ]
        offers[0]["url"] = "https://www.apple.com/shop/buy-airpods"
        offers[1]["url"] = "https://www.walmart.com/ip/456"
        offers[2]["url"] = "https://www.amazon.com/dp/B0CHWRXH8B"
        core = H.run_core(offers, spec)
        by_price = {o["price"]: o for o in core["offers"]}
        self.assertFalse(by_price[110.0]["trusted"])
        self.assertFalse(by_price[119.0]["trusted"])
        self.assertTrue(any("seller_misattribution" in f
                            for f in by_price[119.0]["flags"]))
        self.assertEqual(core["trusted_pick"]["price"], 249.99)

    def test_fuzzy_similarity(self):
        self.assertGreater(
            H.fuzzy_similarity("Apple Airpods Pro 2nd Generation USB-C",
                               "Apple AirPods Pro 2nd generation"), 0.6)
        self.assertLess(
            H.fuzzy_similarity("Samsung 65-Inch The Frame Custom Bezel",
                               "65 inch 4K TV"), 0.45)


if __name__ == "__main__":
    unittest.main()
