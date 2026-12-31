"""The page-eval harness's bookkeeping, without reading any page."""
import json
import sys
import unittest
from pathlib import Path

from offline_support import OfflineTest

sys.path.insert(0, str(Path(__file__).parents[1] / "eval"))

import run_page_eval as ev


class PageEvalTest(OfflineTest):
    def test_shards_split_the_list(self):
        sites = self.tmp / "sites.txt"
        sites.write_text("# c\na.example\nhttps://b.example/x\n\nc.example\n"
                         "a.example\n")
        with sites.open("a") as fh:
            fh.write("https://a.example/deeper\n")
        every = ev.load_sites(sites, "1/1")
        self.assertEqual(every, ["https://a.example/", "https://b.example/x",
                                 "https://c.example/",
                                 "https://a.example/deeper"])
        shards = [ev.load_sites(sites, f"{i}/3") for i in (1, 2, 3)]
        self.assertEqual(sorted(sum(shards, [])), sorted(every))
        self.assertEqual(sum(any("a.example" in u for u in s) for s in shards),
                         1)
        with self.assertRaises(SystemExit):
            ev.load_sites(sites, "3/2")

    def test_resume_and_rerun_never_retry_a_block(self):
        out = self.tmp / "out.jsonl"
        rows = [{"url": "u1", "outcome": "error"},
                {"url": "u2", "outcome": "blocked"},
                {"url": "u1", "outcome": "timeout"}]
        out.write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"ur')
        done = ev.load_results([out])
        self.assertEqual(done["u1"]["outcome"], "timeout")
        self.assertEqual(ev.to_read(["u1", "u2", "u3"], done, set()), ["u3"])
        self.assertEqual(ev.to_read(["u1", "u2", "u3"], done,
                                    {"timeout", "blocked"}), ["u1", "u3"])

    def test_summary(self):
        record = {"url": "u", "outcome": "browser", "seconds": 2.0,
                  "tokens": 100, "non_public_reached": [], "rss_mb": 80}
        text = ev.summarise([record] * 8)
        self.assertIn("browser", text)
        self.assertIn("non-public address: 0", text)


if __name__ == "__main__":
    unittest.main()
