"""Automatic cleanup, request log limits, reset and the report row cap."""
import json
import os
import stat
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest import mock

from offline_support import OfflineTest

from thrifty_search import housekeeping, log_retention, report, reset
from thrifty_search import middleware as mw
from thrifty_search import request_log as RL


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


class Base(OfflineTest):
    def setUp(self):
        super().setUp()
        self.log = self.tmp / "requests.jsonl"

    def queries(self):
        return [json.loads(x)["query"]
                for x in self.log.read_text().splitlines()]

    def add(self, query, days=0, **fields):
        entry = RL.make_entry(query, timestamp=ago(days), **fields)
        self.assertTrue(RL.append_entry(entry, path=self.log))


class RetentionTest(Base):
    def test_old_and_unreadable_lines_are_dropped(self):
        self.log.write_text("junk\\n")
        os.environ["THRIFTY_SEARCH_LOG_MAX_DAYS"] = "1000"
        self.add("ancient", days=40)
        os.environ["THRIFTY_SEARCH_LOG_MAX_DAYS"] = "30"
        self.add("new")
        self.assertEqual(self.queries(), ["new"])
        self.assertEqual(stat.S_IMODE(self.log.stat().st_mode), 0o600)
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])

    def test_size_limit_drops_oldest_first(self):
        with mock.patch.object(log_retention, "max_bytes", return_value=2000):
            for n in range(30):
                self.add(f"q{n}")
                self.assertLessEqual(self.log.stat().st_size, 2000)
        kept = self.queries()
        self.assertEqual(kept[-1], "q29")
        self.assertNotIn("q0", kept)

    def test_bad_settings_use_defaults(self):
        for value in ("x", "0", "-1"):
            os.environ["THRIFTY_SEARCH_LOG_MAX_DAYS"] = value
            self.assertEqual(log_retention.max_days(), 30)

    def test_large_answer_is_shortened(self):
        records = [{"snippet": "x" * 5000} for _ in range(20)]
        stored = RL.make_entry("q", response={"records": records})["response"]
        self.assertLessEqual(len(json.dumps(stored)), 16_000)
        self.assertEqual(len(stored["records"]), 10)
        huge = {str(n): "x" * 500 for n in range(100)}
        self.assertIn("too large", log_retention.cap_response(huge)["notice"])

    def test_failed_trim_does_not_fail_the_write(self):
        self.log.write_text("junk\\n")
        with mock.patch.object(log_retention, "_trim",
                               side_effect=OSError("full")):
            self.add("q")

    def test_busy_lock_still_appends(self):
        with mock.patch.object(log_retention, "_LOCK_WAIT_S", 0), \
             log_retention._locked(self.log.resolve()) as held:
            self.assertTrue(held)
            self.add("q")
        self.assertEqual(self.queries(), ["q"])


class CacheCleanupTest(Base):
    def entry(self, key, days=0, value="v"):
        mw._cache_put("q", key, value)
        path = mw._cache_path("q", key)
        at = time.time() - days * 86_400
        os.utime(path, (at, at))
        return path

    def test_old_entries_go_and_other_files_stay(self):
        old, new = self.entry("old", days=8), self.entry("new", days=6)
        other = self.tmp / "mine.json"
        other.write_text("{}")
        os.utime(other, (0, 0))
        housekeeping.run_once(self.tmp)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists() and other.exists())

    def test_fresh_entries_outlive_the_day_limit(self):
        path = self.entry("teams", days=8)
        housekeeping.clean_cache(self.tmp, longest_ttl_s=30 * 86_400)
        self.assertTrue(path.exists())

    def test_size_cap_drops_oldest_first(self):
        paths = [self.entry(str(n), days=3 - n, value="x" * 100)
                 for n in range(3)]
        with mock.patch.object(housekeeping, "cache_max_bytes",
                               return_value=250):
            housekeeping.clean_cache(self.tmp)
        self.assertEqual([p.exists() for p in paths], [False, True, True])

    def test_failure_is_logged_not_raised(self):
        lines = self.capture_logs()
        with mock.patch.object(housekeeping, "clean_cache",
                               side_effect=OSError("boom")):
            housekeeping.run_once(self.tmp)
        self.assertIn("cleanup failed", "\\n".join(lines))


class ResetTest(Base):
    def run_reset(self, *args, answer="n"):
        with redirect_stdout(StringIO()), \
             mock.patch("builtins.input", return_value=answer):
            return reset.main(list(args))

    def fill(self):
        self.add("q")
        with redirect_stdout(StringIO()):
            self.assertEqual(report.main([]), 0)
        mw._cache_put("q", "q", {})
        other = self.tmp / "mine.json"
        other.write_text("{}")
        return self.tmp / "report.html", next(self.tmp.glob("q_*.json")), other

    def test_reset_asks_once_and_deletes_only_our_files(self):
        page, cached, other = self.fill()
        self.assertEqual(self.run_reset(), 1)
        self.assertTrue(self.log.exists() and page.exists() and cached.exists())
        self.assertEqual(self.run_reset(answer="y"), 0)
        self.assertFalse(self.log.exists() or page.exists() or cached.exists())
        self.assertTrue(other.exists())

    def test_reset_yes_does_not_ask(self):
        page, cached, _ = self.fill()
        with mock.patch("builtins.input", side_effect=AssertionError), \
             redirect_stdout(StringIO()):
            self.assertEqual(reset.main(["--yes"]), 0)
        self.assertFalse(self.log.exists() or page.exists() or cached.exists())

    def test_reset_leaves_foreign_files_and_devnull(self):
        notes = self.tmp / "notes.txt"
        notes.write_text("my notes")
        for target in (str(notes), os.devnull):
            os.environ["THRIFTY_SEARCH_LOG"] = target
            self.assertEqual(self.run_reset("--yes"), 0)
        self.assertEqual(notes.read_text(), "my notes")
        self.assertTrue(os.path.exists(os.devnull))


class RowCapTest(unittest.TestCase):
    def test_only_newest_rows_listed_but_all_counted(self):
        calls = [report.parse_line(json.dumps(
            {"query": f"query-{n}.", "timestamp": "2026-12-30T12:00:00+00:00"}))
            for n in range(report.MAX_ROWS + 5)]
        page = report.render_html(calls)
        self.assertEqual(page.count('class="q"'), report.MAX_ROWS)
        self.assertIn("5 older queries not listed", page)
        self.assertIn(f"Queries: {report.MAX_ROWS + 5}", page)


if __name__ == "__main__":
    unittest.main()
