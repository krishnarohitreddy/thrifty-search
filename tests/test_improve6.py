"""
Unit tests for the round-6 source-rotation fixes (IMPROVEMENT-LOOP.md):
per-question primary-engine rotation between Bing and Wikipedia,
per-engine pacing/breaker, thin-pool fallback, and engine outcome
accounting. Deterministic, no network (engine wrappers monkeypatched).

Run: python3 -m unittest test_improve6 -v   (from tests/, or discover)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import middleware as MW


def _reset_engine_state():
    for name in ("bing", "wiki"):
        MW._ENGINE_STATE[name] = {"fails": 0, "down_until": 0.0}
        MW.SOURCE_STATS[name] = {"calls": 0, "served": 0, "empty": 0,
                                  "errors": 0, "blocks": 0}
        MW._ENGINE_LAST[name] = 0.0
    MW._ROTATE_COUNTER[0] = 0


class RotationCase(unittest.TestCase):
    def setUp(self):
        _reset_engine_state()
        self.orig_interval = dict(MW._ENGINE_MIN_INTERVAL)
        MW._ENGINE_MIN_INTERVAL["bing"] = 0.0  # no real pacing in tests

    def tearDown(self):
        MW._ENGINE_MIN_INTERVAL.update(self.orig_interval)
        _reset_engine_state()


class TestPickPrimary(RotationCase):
    def test_alternates(self):
        self.assertEqual(MW._pick_primary(), "bing")
        self.assertEqual(MW._pick_primary(), "wiki")
        self.assertEqual(MW._pick_primary(), "bing")

    def test_skips_down_engine(self):
        MW._ENGINE_STATE["bing"]["down_until"] = \
            MW.time.monotonic() + 60
        self.assertEqual(MW._pick_primary(), "wiki")
        self.assertEqual(MW._pick_primary(), "wiki")


class TestEngineBreaker(RotationCase):
    def test_breaker_trips_after_fail_limit(self):
        for _ in range(MW._ENGINE_FAIL_LIMIT):
            MW._engine_note("bing", "empty")
        self.assertTrue(MW._engine_down("bing"))
        self.assertFalse(MW._engine_gate("bing"))
        self.assertEqual(MW.SOURCE_STATS["bing"]["blocks"], 1)
        self.assertEqual(MW.SOURCE_STATS["bing"]["empty"],
                         MW._ENGINE_FAIL_LIMIT)

    def test_success_resets_fails(self):
        for _ in range(MW._ENGINE_FAIL_LIMIT - 1):
            MW._engine_note("wiki", "error")
        MW._engine_note("wiki", "ok")
        self.assertEqual(MW._ENGINE_STATE["wiki"]["fails"], 0)
        for _ in range(MW._ENGINE_FAIL_LIMIT - 1):
            MW._engine_note("wiki", "error")
        self.assertFalse(MW._engine_down("wiki"))


BING = [{"title": "Paris", "url": "https://en.wikipedia.org/wiki/Paris",
         "snippet": "capital of France", "source": "bing"}]
WIKI = [{"title": "Paris", "url": "https://en.wikipedia.org/wiki/Paris",
         "snippet": "capital and largest city", "source": "wiki"},
        {"title": "France", "url": "https://en.wikipedia.org/wiki/France",
         "snippet": "country in Europe", "source": "wiki"}]


class TestSearchAllRotation(RotationCase):
    def _patch(self, bing, wiki):
        orig_b, orig_w = MW._bing_cached, MW._wiki_primary
        MW._bing_cached = lambda q: list(bing)
        MW._wiki_primary = lambda q: list(wiki)
        self.addCleanup(setattr, MW, "_bing_cached", orig_b)
        self.addCleanup(setattr, MW, "_wiki_primary", orig_w)

    def test_wiki_primary_thin_pool_falls_back_to_bing(self):
        bing_extra = [{"title": "Eiffel Tower",
                       "url": "https://en.wikipedia.org/wiki/Eiffel_Tower",
                       "snippet": "landmark in Paris", "source": "bing"}]
        self._patch(bing_extra, WIKI[:1])
        pool = MW._search_all("capital of France", fact=True,
                              primary="wiki")
        self.assertEqual([r["title"] for r in pool],
                         ["Paris", "Eiffel Tower"])

    def test_wiki_primary_full_pool_skips_bing(self):
        calls = []
        orig_b = MW._bing_cached
        MW._bing_cached = lambda q: calls.append(q) or list(BING)
        self.addCleanup(setattr, MW, "_bing_cached", orig_b)
        orig_w = MW._wiki_primary
        MW._wiki_primary = lambda q: list(WIKI) + [
            {"title": "Seine", "url": "https://en.wikipedia.org/wiki/Seine",
             "snippet": "river", "source": "wiki"}]
        self.addCleanup(setattr, MW, "_wiki_primary", orig_w)
        pool = MW._search_all("capital of France", fact=True,
                              primary="wiki")
        self.assertEqual(len(pool), 3)
        self.assertEqual(calls, [])             # Bing never called

    def test_bing_primary_merges_wiki_supplement(self):
        self._patch(BING, WIKI)
        pool = MW._search_all("capital of France", fact=True,
                              primary="bing")
        self.assertEqual([r["title"] for r in pool], ["Paris", "France"])

    def test_bing_primary_non_fact_skips_supplement(self):
        self._patch(BING, WIKI)
        pool = MW._search_all("buy shoes", fact=False, primary="bing")
        self.assertEqual([r["title"] for r in pool], ["Paris"])


class TestEngineWrappers(RotationCase):
    def test_bing_cached_notes_empty_and_caches(self):
        orig_search = MW.search_bing
        orig_get, orig_put = MW._cache_get, MW._cache_put
        store = {}
        MW.search_bing = lambda q, n=6: []
        MW._cache_get = lambda kind, key: store.get(key)
        MW._cache_put = lambda kind, key, v: store.__setitem__(key, v)
        try:
            self.assertEqual(MW._bing_cached("nothing"), [])
            self.assertEqual(MW.SOURCE_STATS["bing"]["empty"], 1)
            # second call is a cache hit: no new live-call accounting
            self.assertEqual(MW._bing_cached("nothing"), [])
            self.assertEqual(MW.SOURCE_STATS["bing"]["calls"], 1)
        finally:
            MW.search_bing = orig_search
            MW._cache_get, MW._cache_put = orig_get, orig_put

    def test_bing_cached_gate_closed_returns_empty(self):
        MW._ENGINE_STATE["bing"]["down_until"] = \
            MW.time.monotonic() + 60
        orig_get = MW._cache_get
        MW._cache_get = lambda kind, key: None
        try:
            self.assertEqual(MW._bing_cached("anything"), [])
        finally:
            MW._cache_get = orig_get
        self.assertEqual(MW.SOURCE_STATS["bing"]["calls"], 0)


if __name__ == "__main__":
    unittest.main()
