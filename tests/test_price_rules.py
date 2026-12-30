"""price_rules.py: does a listing title offer the product asked for? Pure."""
import unittest

from thrifty_search import price_rules as R

# (query, title, expected rejection reason or None for "accepted")
CASES = {
    "accepted": [
        ("Sony WH-1000XM5",
         "Sony WH-1000XM5 Wireless Noise Canceling Headphones - Black", None),
        ("Sony WH-1000XM5", "Sony WH 1000XM5 Headphones", None),
        ("Apple AirPods Pro 2",
         "Apple AirPods Pro 2 with MagSafe Charging Case (USB-C)", None),
        ("Apple AirPods Pro 2", "Apple AirPods Pro (2nd Generation)", None),
        ("Ninja AF101", "Ninja AF101 Air Fryer 4 Quart", None),
        ("Samsung 990 Pro 2TB", "Samsung 990 Pro 2000GB SSD", None),
        ("TCL 65 TV", "TCL 65-inch 4K TV", None),
    ],
    "condition": [
        ("Ninja AF101", "Ninja AF101 Air Fryer (Renewed)",
         "used_or_refurbished"),
        ("Ninja AF101", "Ninja AF101 Air Fryer Open Box",
         "used_or_refurbished"),
        ("used Ninja AF101", "Ninja AF101 Air Fryer",
         "condition_not_as_asked"),
        ("used Ninja AF101", "Ninja AF101 Air Fryer - Used", None),
    ],
    "not the item": [
        ("Ninja AF101", "Ninja AF101 Air Fryer - $15/mo",
         "financing_or_plan_price"),
        ("Sony WH-1000XM5", "Case for Sony WH-1000XM5", "accessory_or_part"),
        ("Ninja AF101", "Ninja AF101 Air Fryer Liners", "accessory_or_part"),
        ("Ninja AF101", "Ninja AF101 Air Fryer Bundle", "bundle"),
        ("Logitech MK270", "Logitech MK270 Keyboard and Mouse", "bundle"),
    ],
    "a different product": [
        ("Sony WH-1000XM5", "Sony WH-1000XM4 Headphones", "model_mismatch"),
        ("Sony WH-1000XM5", "Acme WH-1000XM5 Headphones", "brand_missing"),
        ("Apple iPhone 15 256GB", "Apple iPhone 15 128GB",
         "capacity_or_size_conflict"),
        ("Apple iPhone 15", "Apple iPhone 15 Plus", "variant_added"),
        ("Apple iPhone 15 Pro", "Apple iPhone 15", "variant_missing"),
        ("Nintendo Switch OLED Zelda", "Nintendo Switch OLED",
         "query_word_missing"),
    ],
}


class TestRejectionReason(unittest.TestCase):
    def test_each_rule_gives_its_reason(self):
        for group, cases in CASES.items():
            for query, title, expected in cases:
                with self.subTest(group, query=query, title=title):
                    got = R.rejection_reason(
                        R.parse_query(query), title, "Amazon")
                    self.assertEqual(got, expected)

    def test_condition_stated_only_in_the_seller_name_counts(self):
        got = R.rejection_reason(R.parse_query("Ninja AF101"),
                                 "Ninja AF101 Air Fryer", "Amazon Resale")
        self.assertEqual(got, "used_or_refurbished")

    def test_brand_store_may_leave_its_brand_out_of_the_title(self):
        got = R.rejection_reason(R.parse_query("Dyson V15"),
                                 "V15 Detect Vacuum", "Dyson.com")
        self.assertIsNone(got)


class TestParseQuery(unittest.TestCase):
    def test_splits_brand_model_variant_and_capacity(self):
        q = R.parse_query("Apple iPhone 15 Pro 256GB")
        self.assertEqual(
            (q.brand, q.models, q.words, q.variants, q.measures),
            ("apple", ("15",), ("iphone",), {"pro"}, {"storage": {256.0}}))

    def test_nothing_identifying_gives_no_brand_or_model(self):
        for text in ("", "wireless headphones"):
            with self.subTest(text=text):
                q = R.parse_query(text)
                self.assertEqual((q.brand, q.models), (None, ()))


if __name__ == "__main__":
    unittest.main()
