"""
run_live_tests stores the FULL records per question (the whole `response`
payload, same shape the live request log stores), not just the first
record's excerpt.

Motivating case: round 5, "What is the capital of Canada?" — record #1
was a "Capital punishment in Canada" article (word-sense collision)
while the pass came from "Ottawa" in a lower record; with only the
excerpt stored, the pass was unverifiable from the run file.

Offline only: the MCP session is faked, no live calls are made.

Run: python3 -m unittest test_runner_records -v  (from tests/)
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import run_live_tests as RLT


# The Canada case, as a server payload: the answer ("Ottawa") is in
# record #2; record #1 is the wrong-sense collision article.
CANADA_RECORDS = [
    {"title": "Capital punishment in Canada",
     "url": "https://en.wikipedia.org/wiki/Capital_punishment_in_Canada",
     "snippet": "Capital punishment in Canada dates to Canada's "
                "earliest history...",
     "key_facts": []},
    {"title": "Ottawa",
     "url": "https://en.wikipedia.org/wiki/Ottawa",
     "snippet": "Ottawa is the capital city of Canada.",
     "key_facts": ["Ottawa is the capital city of Canada."]},
]
CANADA_PAYLOAD = {
    "question": "What is the capital of Canada?",
    "records": CANADA_RECORDS,
    "meta": {"cache_hit": False, "approx_tokens": 518, "n_records": 2,
             "planner_mode": "rules", "planner_ms": 3.1,
             "timings_ms": {"total_ms": 5900.0}},
}
CANADA_SPEC = {"id": 3, "category": "capitals_geography",
               "question": "What is the capital of Canada?",
               "expect_all": [], "expect_any": ["Ottawa"]}


class _FakeContent:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _FakeResult:
    def __init__(self, payload):
        self.content = [_FakeContent(json.dumps(payload))]


class _FakeSession:
    """Stands in for the MCP ClientSession — no network, no server."""

    def __init__(self, payload):
        self._payload = payload

    async def call_tool(self, name, args):
        assert name == "web_search"
        return _FakeResult(self._payload)


class TestCallWebSearchStoresFullResponse(unittest.TestCase):
    def test_full_records_and_payload_returned(self):
        r = asyncio.run(RLT.call_web_search(
            _FakeSession(CANADA_PAYLOAD), CANADA_SPEC["question"]))
        self.assertTrue(r["ok"])
        # every record, verbatim, in order — not just record #1
        self.assertEqual(r["records"], CANADA_RECORDS)
        # the stored response is the exact payload the server returned
        self.assertEqual(r["response"], CANADA_PAYLOAD)
        self.assertEqual(r["n_records"], 2)


class TestBuildRowStoresFullRecords(unittest.TestCase):
    def _fake_r(self, **over):
        r = {"ok": True, "wall_ms": 5973.6, "server_total_ms": 5900.0,
             "cache_hit": False, "approx_tokens": 518, "n_records": 2,
             "records": CANADA_RECORDS, "response": CANADA_PAYLOAD,
             "sub_queries": ["capital of Canada"], "planner_mode": "rules",
             "planner_ms": 3.1, "primary_engine": "wiki",
             "engine_served": {"wiki": 1}, "source_stats": None,
             "error": None}
        r.update(over)
        return r

    def test_row_stores_all_records_verbatim(self):
        row = RLT.build_row(CANADA_SPEC, self._fake_r(), passed=True)
        self.assertEqual(row["response"], CANADA_PAYLOAD)
        self.assertEqual(row["response"]["records"], CANADA_RECORDS)
        # the answer-carrying record (#2) is in the stored data
        self.assertIn("Ottawa",
                      row["response"]["records"][1]["snippet"])
        # row must stay JSON-serialisable for the run file
        json.dumps(row)

    def test_back_compat_fields_unchanged(self):
        row = RLT.build_row(CANADA_SPEC, self._fake_r(), passed=True)
        self.assertEqual(row["n_records"], 2)
        self.assertEqual(row["top_domains"], ["en.wikipedia.org"])
        # excerpt still describes ONLY the first record
        self.assertTrue(row["excerpt_first_record"]
                        .startswith("Capital punishment in Canada"))
        self.assertTrue(row["pass"])

    def test_error_row_stores_no_response(self):
        r = self._fake_r(ok=False, records=[], response=None,
                         n_records=0, error="TimeoutError: boom")
        row = RLT.build_row(CANADA_SPEC, r, passed=False)
        self.assertIsNone(row["response"])
        self.assertEqual(row["excerpt_first_record"], "(no records)")
        self.assertFalse(row["pass"])


if __name__ == "__main__":
    unittest.main()
