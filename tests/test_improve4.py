"""
Unit tests for the round-4 resilience fixes (IMPROVEMENT-LOOP.md):
the centralised Wikimedia GET (429 backoff + Retry-After), and the
whole-question retry on an empty result. Deterministic, no network
(httpx and sleeps are monkeypatched).

Run: python3 -m unittest test_improve4 -v   (from tests/, or discover)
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


class TestWikiGetBackoff(unittest.TestCase):
    def setUp(self):
        self.orig_get = MW.httpx.get
        self.orig_sleep = MW.time.sleep
        MW.time.sleep = lambda s: None   # no real waiting in tests

    def tearDown(self):
        MW.httpx.get = self.orig_get
        MW.time.sleep = self.orig_sleep

    def test_retries_then_succeeds(self):
        # round 5 behaviour: ONE gentle retry (round 4's 3 retries
        # fed the throttle); 429 then 200 succeeds on the 2nd call
        MW._WIKI_FAILS[0] = 0
        MW._WIKI_DOWN_UNTIL[0] = 0.0
        seq = [FakeResp(429), FakeResp(200)]
        calls = []

        def fake_get(*a, **k):
            calls.append(1)
            return seq.pop(0)

        MW.httpx.get = fake_get
        r = MW._wiki_get({"action": "query"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(calls), 2)

    def test_gives_up_after_two_attempts(self):
        MW._WIKI_FAILS[0] = 0
        MW._WIKI_DOWN_UNTIL[0] = 0.0
        calls = []

        def fake_get(*a, **k):
            calls.append(1)
            return FakeResp(429)

        MW.httpx.get = fake_get
        r = MW._wiki_get({"action": "query"})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(len(calls), 2)

    def test_no_retry_on_success(self):
        calls = []

        def fake_get(*a, **k):
            calls.append(1)
            return FakeResp(200)

        MW.httpx.get = fake_get
        MW._wiki_get({"action": "query"})
        self.assertEqual(len(calls), 1)


class TestEmptyRetry(unittest.TestCase):
    def test_run_retries_once_on_empty(self):
        orig_once = MW._run_once
        orig_sleep = MW.time.sleep
        orig_get = MW._cache_get
        MW.time.sleep = lambda s: None
        MW._cache_get = lambda kind, key: None
        calls = []

        def fake_once(q, t0):
            calls.append(1)
            n = 0 if len(calls) == 1 else 3
            return {"n_records": n, "cache_hit": False,
                    "timings": {"total_ms": 1.0}}

        MW._run_once = fake_once
        try:
            res = MW.run("anything?", use_cache=False)
        finally:
            MW._run_once = orig_once
            MW.time.sleep = orig_sleep
            MW._cache_get = orig_get
        self.assertEqual(len(calls), 2)
        self.assertEqual(res["n_records"], 3)

    def test_run_does_not_retry_when_records_exist(self):
        orig_once = MW._run_once
        orig_get = MW._cache_get
        MW._cache_get = lambda kind, key: None
        calls = []

        def fake_once(q, t0):
            calls.append(1)
            return {"n_records": 2, "cache_hit": False,
                    "timings": {"total_ms": 1.0}}

        MW._run_once = fake_once
        try:
            MW.run("anything?", use_cache=False)
        finally:
            MW._run_once = orig_once
            MW._cache_get = orig_get
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
