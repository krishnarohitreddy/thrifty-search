"""price_sellers.py: seller tiers judged by name only. Pure."""
import unittest

from thrifty_search import price_sellers as S


class TestSellerTier(unittest.TestCase):
    def test_tiers(self):
        cases = {
            S.TRUSTED: ("Walmart", "walmart.com", "  Best Buy ", "B&H Photo",
                        "B&H Photo-Video-Audio"),
            S.THIRD_PARTY: ("Walmart - Acme", "Amazon.com - Seller",
                            "eBay - someone", "Target | Acme",
                            "Best Buy – Acme"),
            S.MARKETPLACE: ("eBay", "Temu", "Back Market", "Amazon Resale"),
            S.UNKNOWN: ("", "Walmart Deals", "Walmart-Acme", "Amazon.com.br",
                        "Acme - Walmart", "Walmart (Acme)"),
        }
        for tier, names in cases.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(S.seller_tier(name), tier)

    def test_seller_key_ignores_case_punctuation_and_dot_com(self):
        self.assertEqual(S.seller_key("Sam's Club"), "samsclub")
        self.assertEqual(S.seller_key("BestBuy.com"),
                         S.seller_key("Best Buy"))

    def test_trusted_name_plus_non_latin_words_is_not_trusted(self):
        for name in ("Walmart 旗舰店", "Target Официальный"):
            with self.subTest(name=name):
                self.assertEqual(S.seller_tier(name), S.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
