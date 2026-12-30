"""
Unit tests for the round-5 load-reduction fixes (IMPROVEMENT-LOOP.md):
the Wikimedia circuit breaker — after repeated 429s, wiki calls are
skipped instantly (Bing-only service) instead of feeding a retry
storm. Deterministic, no network (httpx and sleeps monkeypatched).

Run: python3 -m unittest test_improve5 -v   (from tests/, or discover)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import middleware as MW


class FakeResp:
    def __init__(self, status, headers=None):
        self.status_code = status
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return {}


class TestCircuitBreaker(unittest.TestCase):
    def setUp(self):
        self.orig_get = MW.httpx.get
        self.orig_sleep = MW.time.sleep
        MW.time.sleep = lambda s: None
        MW._WIKI_FAILS[0] = 0
        MW._WIKI_DOWN_UNTIL[0] = 0.0

    def tearDown(self):
        MW.httpx.get = self.orig_get
        MW.time.sleep = self.orig_sleep
        MW._WIKI_FAILS[0] = 0
        MW._WIKI_DOWN_UNTIL[0] = 0.0

    def test_breaker_trips_after_fail_limit(self):
        calls = []

        def fake_get(*a, **k):
            calls.append(1)
            return FakeResp(429)

        MW.httpx.get = fake_get
        # each _wiki_get makes up to 2 attempts; the breaker should
        # trip once consecutive 429s reach the limit
        for _ in range(10):
            MW._wiki_get({"action": "query"})
            if MW._WIKI_DOWN_UNTIL[0] > 0:
                break
        self.assertGreater(MW._WIKI_DOWN_UNTIL[0], 0)
        # while open, calls are skipped without touching the network
        n = len(calls)
        r = MW._wiki_get({"action": "query"})
        self.assertEqual(len(calls), n)
        self.assertEqual(r.status_code, 429)
        with self.assertRaises(RuntimeError):
            r.raise_for_status()

    def test_success_resets_failures(self):
        MW.httpx.get = lambda *a, **k: FakeResp(429)
        MW._wiki_get({"action": "query"})
        self.assertGreater(MW._WIKI_FAILS[0], 0)
        MW.httpx.get = lambda *a, **k: FakeResp(200)
        MW._wiki_get({"action": "query"})
        self.assertEqual(MW._WIKI_FAILS[0], 0)


if __name__ == "__main__":
    unittest.main()
