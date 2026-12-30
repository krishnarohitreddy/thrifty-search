"""
Unit tests for the round-7 fixes (IMPROVEMENT-LOOP.md):
(1) the per-sub-query floor in the token-budget trim — a sub-query
keeps at least 2 records while another sub has a surplus, so the
second half of a multi-part question can't be trimmed out whole;
(2) Wikimedia page fetches use the descriptive product UA (the
browser UA drew robot-policy 429s on article pages in round 6).
Deterministic, no network (httpx monkeypatched).

Run: python3 -m unittest test_improve7 -v   (from tests/, or discover)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import middleware as MW


def _rec(sub, n):
    return {"title": f"Title {sub} {n}", "url": f"https://x.example/{sub}{n}",
            "snippet": "s" * 200, "key_facts": "k" * 380,
            "sub_query": sub}


class TestBudgetFloor(unittest.TestCase):
    def setUp(self):
        self.orig_budget = MW.TOKEN_BUDGET

    def tearDown(self):
        MW.TOKEN_BUDGET = self.orig_budget

    def test_surplus_sub_loses_records_first(self):
        records = ([_rec("A", i) for i in range(4)]
                   + [_rec("B", i) for i in range(2)]
                   + [_rec("C", i) for i in range(2)])
        payload = {"question": "q", "records": records}
        MW.TOKEN_BUDGET = 1100
        MW._enforce_budget(payload)
        counts = {}
        for r in payload["records"]:
            counts[r["sub_query"]] = counts.get(r["sub_query"], 0) + 1
        # B and C were at the floor and untouched; A gave up its surplus
        self.assertEqual(counts, {"A": 2, "B": 2, "C": 2})
        self.assertLessEqual(MW.est_tokens(__import__("json").dumps(payload)),
                             1100)

    def test_floor_yields_when_every_sub_is_at_it(self):
        records = [_rec("A", 0), _rec("A", 1), _rec("B", 0), _rec("B", 1)]
        payload = {"question": "q", "records": records}
        MW.TOKEN_BUDGET = 200   # unreachable without breaking the floor
        MW._enforce_budget(payload)
        self.assertEqual(len(payload["records"]), 1)


class TestWikiPageUA(unittest.TestCase):
    def _capture(self, url):
        seen = {}

        class FakeResp:
            text = ("<html><body><article><p>Readable article text "
                    "for extraction testing purposes.</p></article>"
                    "</body></html>")

        orig = MW._safefetch.fetch

        def fake_fetch(u, headers, timeout, **kw):
            seen["headers"] = headers
            return FakeResp()

        MW._safefetch.fetch = fake_fetch
        try:
            MW.fetch_extract(url)
        finally:
            MW._safefetch.fetch = orig
        return seen["headers"]

    def test_wikipedia_page_uses_product_ua(self):
        self.assertEqual(
            self._capture("https://en.wikipedia.org/wiki/Paris"),
            MW.WIKI_UA)

    def test_other_page_uses_browser_ua(self):
        self.assertEqual(self._capture("https://example.com/page"), MW.UA)


if __name__ == "__main__":
    unittest.main()
