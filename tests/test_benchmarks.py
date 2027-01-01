"""The benchmarks' scoring and bookkeeping, without any search."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from offline_support import OfflineTest

sys.path.insert(0, str(Path(__file__).parents[1] / "eval"))

import benchmark_common as common
import run_benchmark as web

class WebBenchmarkTest(OfflineTest):
    def test_default_questions_are_the_fifty_paired_ones(self):
        self.assertEqual(len(web.load_questions("fair50")), 50)
        self.assertEqual(len(web.load_questions("holdout", 3)), 3)

    def test_table_counts_and_lists_misses(self):
        rows = [{"id": 1, "pass": True, "tokens": 100},
                {"id": 2, "pass": False, "tokens": 300}]
        text = web.table({"engine": rows, "regular": rows})
        self.assertIn("| Thrifty Search | 1/2 | 50.0% | 200 |", text)
        self.assertIn("Regular search missed ids: 2", text)

    def test_isolation_drops_keys_and_extra_traffic(self):
        with mock.patch.dict(os.environ, {"SERPER_API_KEY": "x",
                                          "OPENAI_API_KEY": "y"}):
            common.isolate(str(self.tmp), keyless=True)
            self.assertNotIn("SERPER_API_KEY", os.environ)
            self.assertNotIn("OPENAI_API_KEY", os.environ)
            self.assertEqual(os.environ["THRIFTY_SEARCH_BLOCKLISTS"], "0")
            self.assertEqual(os.environ["THRIFTY_SEARCH_QUAD9"], "0")


if __name__ == "__main__":
    unittest.main()
