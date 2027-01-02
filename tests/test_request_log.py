"""
Unit tests for request_log.py — the per-call observability JSONL log.

Covers: the log line shape (exact keys, saved_tokens_est math against
the pages the call opened, floored at 0), the
stored `response` payload (the exact payload the server returned,
stored verbatim), the $THRIFTY_SEARCH_LOG path override, and the
never-break guarantee (append failures return False instead of
raising — including an unserialisable response).

Run: python3 -m unittest test_request_log -v  (from tests/, or discover)
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from thrifty_search import request_log as RL


class TestSavedTokensEst(unittest.TestCase):
    def test_savings_math(self):
        self.assertEqual(RL.saved_tokens_est(413, 5000), 4587)
        self.assertEqual(RL.saved_tokens_est(0, 5000), 5000)

    def test_never_negative(self):
        self.assertEqual(RL.saved_tokens_est(5000, 5000), 0)
        self.assertEqual(RL.saved_tokens_est(20000, 5000), 0)

    def test_nothing_measured_is_no_claim(self):
        for browsed in (None, 0, "lots"):
            self.assertIsNone(RL.saved_tokens_est(413, browsed))
        self.assertIsNone(RL.saved_tokens_est(None, 5000))


class TestMakeEntry(unittest.TestCase):
    def test_exact_keys_in_order(self):
        payload = {"question": "What is the capital of Australia?",
                   "records": [{"title": "Canberra - Wikipedia",
                                "url": "https://en.wikipedia.org/wiki/Canberra",
                                "snippet": "Canberra is the capital city…",
                                "key_facts": "capital city of Australia"}],
                   "meta": {"approx_tokens": 416, "cache_hit": False}}
        e = RL.make_entry("What is the capital of Australia?",
                          planner_mode="rules", planner_ms=1.0,
                          records_returned=3, approx_tokens=416,
                          cache_hit=False, latency_ms=120.5,
                          timestamp="2026-12-28T00:00:00+00:00",
                          response=payload, browsing_tokens=5000)
        self.assertEqual(e["browsing_tokens"], 5000)
        self.assertEqual(list(e.keys()), list(RL.ENTRY_KEYS))
        self.assertEqual(e["query"], "What is the capital of Australia?")
        self.assertEqual(e["planner_mode"], "rules")
        self.assertEqual(e["records_returned"], 3)
        self.assertEqual(e["approx_tokens"], 416)
        self.assertEqual(e["saved_tokens_est"], 5000 - 416)
        self.assertIs(e["cache_hit"], False)
        self.assertEqual(e["latency_ms"], 120.5)
        # the response payload is stored verbatim, records + meta
        self.assertEqual(e["response"], payload)
        self.assertEqual(e["response"]["records"][0]["title"],
                         "Canberra - Wikipedia")
        self.assertEqual(e["response"]["meta"]["approx_tokens"], 416)

    def test_defaults_and_timestamp_generated(self):
        e = RL.make_entry("q")
        self.assertTrue(e["timestamp"])          # auto-filled, ISO-ish
        self.assertIn("T", e["timestamp"])
        self.assertIsNone(e["planner_mode"])
        self.assertIsNone(e["browsing_tokens"])
        self.assertIsNone(e["saved_tokens_est"])
        self.assertIsNone(e["response"])         # no payload -> null


class TestAppendEntry(unittest.TestCase):
    def test_writes_one_valid_json_line(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sub" / "requests.jsonl"   # parent auto-made
            e = RL.make_entry("q1", approx_tokens=100)
            self.assertTrue(RL.append_entry(e, path=p))
            self.assertTrue(RL.append_entry(
                RL.make_entry("q2", approx_tokens=200,
                              browsing_tokens=5000), path=p))
            lines = p.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            got = [json.loads(x) for x in lines]
            self.assertEqual(got[0]["query"], "q1")
            self.assertEqual(got[1]["saved_tokens_est"], 4800)

    def test_unwritable_path_returns_false_never_raises(self):
        with tempfile.TemporaryDirectory() as td:
            # a directory as the "file" path -> open() fails
            self.assertFalse(RL.append_entry(RL.make_entry("q"), path=td))

    def test_open_raising_returns_false(self):
        with mock.patch("builtins.open", side_effect=OSError("disk full")):
            self.assertFalse(RL.append_entry(
                RL.make_entry("q"), path="/tmp/whatever/requests.jsonl"))

    def test_unserialisable_entry_returns_false(self):
        with tempfile.TemporaryDirectory() as td:
            bad = {"timestamp": "t", "query": object()}
            self.assertFalse(RL.append_entry(bad, path=Path(td) / "x.jsonl"))

    def test_log_request_end_to_end_and_never_raises(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "requests.jsonl"
            self.assertTrue(RL.log_request(
                "hello", planner_mode="rules", planner_ms=2.0,
                records_returned=5, approx_tokens=300, cache_hit=True,
                latency_ms=42.0, path=p))
            got = json.loads(p.read_text(encoding="utf-8").strip())
            self.assertEqual(list(got.keys()), list(RL.ENTRY_KEYS))
            self.assertIs(got["cache_hit"], True)
        # and a hopeless path still does not raise
        self.assertFalse(RL.log_request("q", path="/proc/nope/x.jsonl"))

    def test_user_question_is_capped_and_blank_is_none(self):
        self.assertIsNone(RL.make_entry("q", user_question="  ")["user_question"])
        self.assertIsNone(RL.make_entry("q")["user_question"])
        long = RL.make_entry("q", user_question="x" * 5000)["user_question"]
        self.assertEqual(len(long), RL.log_retention.MAX_QUERY_CHARS)

    def test_response_round_trips_through_jsonl_verbatim(self):
        payload = {"question": "q?",
                   "records": [{"title": "T", "url": "https://x.org/",
                                "snippet": "s", "key_facts": "f"}],
                   "meta": {"approx_tokens": 300, "n_records": 1}}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "requests.jsonl"
            self.assertTrue(RL.log_request(
                "q?", records_returned=1, approx_tokens=300,
                response=payload, path=p))
            got = json.loads(p.read_text(encoding="utf-8").strip())
            self.assertEqual(got["response"], payload)

    def test_unserialisable_response_returns_false_never_raises(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "requests.jsonl"
            self.assertFalse(RL.log_request(
                "q", response={"records": [object()]}, path=p))
            self.assertFalse(p.exists())   # nothing half-written


class TestLogPath(unittest.TestCase):
    def test_env_override(self):
        with mock.patch.dict(os.environ,
                             {"THRIFTY_SEARCH_LOG": "/tmp/custom/log.jsonl"}):
            self.assertEqual(RL.log_path(), Path("/tmp/custom/log.jsonl"))

    def test_default_path(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("THRIFTY_SEARCH_LOG", None)
            os.environ.pop("THRIFTY_SEARCH_HOME", None)
            p = RL.log_path()
            self.assertEqual(p.name, "requests.jsonl")
            self.assertEqual(p.parent.name, "thrifty-search")


class TestServerWiring(unittest.TestCase):
    """server.web_search appends exactly one well-shaped line per call,
    and a broken log target leaves the search result untouched."""

    def _fake_res(self):
        return {
            "question": "What is the capital of Australia?",
            "cache_hit": False,
            "payload": {"records": [{"url": "https://en.wikipedia.org/x"}]},
            "payload_tokens_est": 416,
            "browsing_tokens": 5000,
            "n_records": 1,
            "sub_queries": ["capital of Australia"],
            "planner": {"mode": "rules", "planner_ms": 1.0,
                        "requested_mode": "auto", "model": None,
                        "fallback": False, "error": None},
            "primary_engine": "bing",
            "engine_served": "bing",
            "source_stats": {},
            "timings": {"total_ms": 123.4},
        }

    def test_web_search_logs_one_line(self):
        from thrifty_search import server
        with tempfile.TemporaryDirectory() as td:
            logp = Path(td) / "requests.jsonl"
            with mock.patch.dict(os.environ,
                                 {"THRIFTY_SEARCH_LOG": str(logp)}), \
                 mock.patch.object(server.mw, "run",
                                   return_value=self._fake_res()):
                out = json.loads(server.web_search("capital of Australia?"))
            self.assertEqual(out["meta"]["approx_tokens"], 416)
            lines = logp.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            got = json.loads(lines[0])
            self.assertEqual(list(got.keys()), list(RL.ENTRY_KEYS))
            self.assertEqual(got["approx_tokens"], 416)
            self.assertEqual(got["saved_tokens_est"], 5000 - 416)
            self.assertEqual(got["latency_ms"], 123.4)
            self.assertEqual(got["planner_mode"], "rules")
            # the stored response is exactly the payload returned to
            # the caller — same records, same meta footer
            self.assertEqual(got["response"], out)
            self.assertEqual(got["response"]["records"],
                             [{"url": "https://en.wikipedia.org/x"}])
            self.assertEqual(got["response"]["meta"]["n_records"], 1)

    def test_the_users_question_is_logged_with_the_search(self):
        from thrifty_search import server
        with tempfile.TemporaryDirectory() as td:
            logp = Path(td) / "requests.jsonl"
            with mock.patch.dict(os.environ,
                                 {"THRIFTY_SEARCH_LOG": str(logp)}), \
                 mock.patch.object(server.mw, "run",
                                   return_value=self._fake_res()):
                server.web_search("capital of Australia?",
                                  user_question="Which city is Australia's "
                                                "capital?")
                server.web_search("capital of Australia?")
            first, second = map(json.loads,
                                logp.read_text(encoding="utf-8").splitlines())
        self.assertEqual(first["user_question"],
                         "Which city is Australia's capital?")
        self.assertIsNone(second["user_question"])

    def test_broken_log_target_does_not_break_search(self):
        from thrifty_search import server
        with mock.patch.dict(os.environ,
                             {"THRIFTY_SEARCH_LOG": "/proc/nope/x.jsonl"}), \
             mock.patch.object(server.mw, "run",
                               return_value=self._fake_res()):
            out = json.loads(server.web_search("capital of Australia?"))
        self.assertEqual(out["question"],
                         "What is the capital of Australia?")


if __name__ == "__main__":
    unittest.main()
