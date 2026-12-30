"""Tier resolution + meta plumbing (Dec 28, 2026: the decision
that both measured configurations ship as customer tiers).

Pins:
  - default tier is core; THRIFTY_SEARCH_TIER=pro selects pro
  - LLM_ASSIST stays an explicit override in both directions
  - unrecognised values fall back to core (the key-free tier)
  - llm_assist.assist_enabled() follows the tier resolution
  - the web_search response meta carries the serving tier, and
    the payload handed to the request log carries it too
"""
import json
import os
import unittest
from unittest import mock

from thrifty_search import llm_assist as A
from thrifty_search import tiers as T

TIER_ENV_KEYS = ("THRIFTY_SEARCH_TIER", "LLM_ASSIST")


def env(**kw):
    """patch.dict over a clean slate for the two tier env vars."""
    base = {k: v for k, v in os.environ.items() if k not in TIER_ENV_KEYS}
    base.update(kw)
    return mock.patch.dict(os.environ, base, clear=True)


class TestTierResolution(unittest.TestCase):
    def test_default_is_core(self):
        with env():
            self.assertEqual(T.current_tier(), "core")
            self.assertFalse(T.assist_enabled())

    def test_tier_pro_enables_assist(self):
        with env(THRIFTY_SEARCH_TIER="pro"):
            self.assertEqual(T.current_tier(), "pro")
            self.assertTrue(T.assist_enabled())

    def test_tier_core_explicit(self):
        with env(THRIFTY_SEARCH_TIER="core"):
            self.assertEqual(T.current_tier(), "core")
            self.assertFalse(T.assist_enabled())

    def test_tier_value_is_case_and_space_tolerant(self):
        with env(THRIFTY_SEARCH_TIER=" Pro "):
            self.assertEqual(T.current_tier(), "pro")

    def test_unknown_tier_falls_back_to_core(self):
        with env(THRIFTY_SEARCH_TIER="enterprise"):
            self.assertEqual(T.current_tier(), "core")
            self.assertFalse(T.assist_enabled())

    def test_llm_assist_on_overrides_core_tier(self):
        with env(THRIFTY_SEARCH_TIER="core", LLM_ASSIST="on"):
            self.assertEqual(T.current_tier(), "pro")
            self.assertTrue(T.assist_enabled())

    def test_llm_assist_off_overrides_pro_tier(self):
        with env(THRIFTY_SEARCH_TIER="pro", LLM_ASSIST="off"):
            self.assertEqual(T.current_tier(), "core")
            self.assertFalse(T.assist_enabled())

    def test_llm_assist_alone_still_works(self):
        # pre-tier behaviour: the flag by itself selects the stack
        with env(LLM_ASSIST="on"):
            self.assertEqual(T.current_tier(), "pro")
        with env(LLM_ASSIST="off"):
            self.assertEqual(T.current_tier(), "core")

    def test_llm_assist_other_values_fall_through_to_tier(self):
        with env(THRIFTY_SEARCH_TIER="pro", LLM_ASSIST="yes"):
            self.assertEqual(T.current_tier(), "pro")
        with env(LLM_ASSIST="yes"):
            self.assertEqual(T.current_tier(), "core")

    def test_assist_gate_delegates_to_tiers(self):
        with env(THRIFTY_SEARCH_TIER="pro", ANTHROPIC_API_KEY="test-key"):
            self.assertTrue(A.assist_enabled())
        with env(THRIFTY_SEARCH_TIER="pro", LLM_ASSIST="off",
                 ANTHROPIC_API_KEY="test-key"):
            self.assertFalse(A.assist_enabled())
        with env():
            self.assertFalse(A.assist_enabled())


FAKE_RES = {
    "question": "What is the capital of Australia?",
    "payload": {"records": [
        {"title": "Canberra", "url": "https://en.wikipedia.org/wiki/Canberra",
         "snippet": "Canberra is the capital city of Australia.",
         "key_facts": "", "sub_query": "capital of Australia"}]},
    "cache_hit": False,
    "payload_tokens_est": 123,
    "n_records": 1,
    "sub_queries": ["capital of Australia"],
    "planner": {"mode": "rules", "planner_ms": 1.0},
    "timings": {"total_ms": 5.0},
    "primary_engine": "bing",
    "assist": None,
    "engine_served": {"bing": 1},
    "source_stats": {},
}


class TestMetaCarriesTier(unittest.TestCase):
    def _call_web_search(self, res):
        from thrifty_search import server
        logged = {}

        def fake_log(*args, **kwargs):
            logged.update(kwargs)
            return True

        with mock.patch.object(server.mw, "run", return_value=res), \
                mock.patch.object(server.request_log, "log_request",
                                  side_effect=fake_log):
            out = json.loads(server.web_search("capital of Australia?"))
        return out, logged

    def test_meta_tier_from_run_result(self):
        with env(THRIFTY_SEARCH_TIER="pro"):
            res = dict(FAKE_RES, tier=T.current_tier())
            out, logged = self._call_web_search(res)
        self.assertEqual(out["meta"]["tier"], "pro")
        # the request log stores the response verbatim -> tier flows
        self.assertEqual(logged["response"]["meta"]["tier"], "pro")

    def test_meta_tier_defaults_to_core(self):
        with env():
            res = dict(FAKE_RES, tier=T.current_tier())
            out, _ = self._call_web_search(res)
        self.assertEqual(out["meta"]["tier"], "core")

    def test_meta_tier_falls_back_when_result_lacks_it(self):
        # results cached before tiers existed have no "tier" key
        with env(THRIFTY_SEARCH_TIER="pro"):
            out, _ = self._call_web_search(dict(FAKE_RES))
        self.assertEqual(out["meta"]["tier"], "pro")


if __name__ == "__main__":
    unittest.main()
