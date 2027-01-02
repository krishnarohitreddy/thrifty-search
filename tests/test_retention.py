"""Automatic cleanup, request log limits and the report row cap."""
import json
import os
import stat
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from offline_support import OfflineTest

from thrifty_search import housekeeping, localdata, log_retention, report, server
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


class ReportExpiryTest(Base):
    def report_aged(self, days, name="report.html", text=localdata.REPORT_MARK):
        path = self.tmp / name
        path.write_text(text)
        then = time.time() - days * 86_400
        os.utime(path, (then, then))
        return path

    def test_a_report_older_than_the_log_limit_is_deleted(self):
        page = self.report_aged(log_retention.max_days() - 1)
        housekeeping.run_once(self.tmp)
        self.assertTrue(page.exists())
        page = self.report_aged(log_retention.max_days() + 1)
        housekeeping.run_once(self.tmp)
        self.assertFalse(page.exists())

    def test_links_and_other_files_are_left_alone(self):
        target = self.report_aged(99, "kept.html")
        (self.tmp / "report.html").symlink_to(target)
        housekeeping.run_once(self.tmp)
        self.assertTrue((self.tmp / "report.html").is_symlink())
        self.assertTrue(target.exists())
        (self.tmp / "report.html").unlink()
        mine = self.report_aged(99, text="my own page")
        housekeeping.run_once(self.tmp)
        self.assertTrue(mine.exists())


class CacheKindsTest(unittest.TestCase):
    def test_every_cached_kind_is_recognised_as_ours(self):
        self.assertLessEqual(set(server.TTL_SECONDS),
                             set(localdata.CACHE_KINDS))


class RowCapTest(unittest.TestCase):
    def test_only_newest_rows_listed_but_all_counted(self):
        calls = [report.parse_line(json.dumps(
            {"query": f"query-{n}.", "timestamp": "2026-12-30T12:00:00+00:00"}))
            for n in range(report.MAX_ROWS + 5)]
        page = report.render_html(calls)
        # logged at one moment: one question, its searches listed under it
        self.assertEqual(page.count('<tr class="sub">'), report.MAX_ROWS)
        self.assertIn("5 older searches not listed", page)
        self.assertIn(f"searches: {report.MAX_ROWS + 5}", page)


if __name__ == "__main__":
    unittest.main()
