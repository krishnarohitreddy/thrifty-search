"""Usage report, product_search logging and owner-only file permissions."""
import json
import os
import stat
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from offline_support import OfflineTest

from thrifty_search import feedback
from thrifty_search import middleware as mw
from thrifty_search import private_files, report, server
from thrifty_search import request_log as RL


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


GITHUB = "https://github.com/krishnarohitreddy/thrifty-search/"


def without_feedback(page):
    """The page with its links to the project's own GitHub taken out."""
    return re.sub(rf'<a [^>]*href="{re.escape(GITHUB)}[^"]*"[^>]*>', "", page)


def line(query, timestamp="2026-12-30T12:00:00+00:00", **fields):
    return json.dumps({"query": query, "timestamp": timestamp, **fields})


class ReportTest(OfflineTest):
    def setUp(self):
        super().setUp()
        self.log = self.tmp / "requests.jsonl"
        self.out = self.tmp / "report.html"

    def run_report(self, *args):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return report.main(list(args))

    def test_old_and_new_lines_and_corrupt_ones(self):
        self.log.write_text("\n".join([
            line("old", approx_tokens=591),
            line("new", tool="product_search", approx_tokens=100,
                 browsing_tokens=5000, saved_tokens_est=4900,
                 cache_hit=True),
            line("fixed", approx_tokens=100, saved_tokens_est=8491),
            line("bare"),
            "{not json", "[1]", '{"query": "no time"}', "",
        ]))
        calls, skipped = report.read_logs([self.log])
        by_query = {c.query: c for c in calls}
        self.assertEqual(skipped, 3)
        self.assertEqual(by_query["old"].tool, "web_search")
        self.assertIsNone(by_query["old"].saved)
        # a claim against the old fixed figure is not counted
        self.assertIsNone(by_query["fixed"].saved)
        self.assertEqual(by_query["new"].saved, 4900)
        self.assertEqual(by_query["new"].tool, "product_search")
        self.assertIsNone(by_query["bare"].saved)
        page = report.render_html(calls, skipped)
        self.assertIn("<dt>Estimated tokens saved</dt><dd>4,900</dd>", page)
        self.assertIn("Skipped 3 unreadable", page)

    def test_queries_are_escaped_and_csp_blocks_loading(self):
        self.log.write_text(line('<script>alert("x")</script>\ud800'))
        self.assertEqual(self.run_report(), 0)
        page = self.out.read_text(encoding="utf-8")
        self.assertNotIn("<script", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn('http-equiv="Content-Security-Policy" content="'
                      "default-src 'none'; style-src 'unsafe-inline';", page)
        for loader in ("http://", "https://", "src=", "url(", "@import",
                       "<link", "<a "):
            self.assertNotIn(loader, without_feedback(page))

    def test_days_newest_first(self):
        self.log.write_text("\n".join([
            line("earlier", "2026-12-01T12:00:00+00:00"),
            line("later", "2026-12-20T12:00:00+00:00"),
        ]))
        page = report.render_html(*report.read_logs([self.log]))
        self.assertEqual(page.count("<details>"), 2)
        self.assertLess(page.index("later"), page.index("earlier"))

    def test_empty_state(self):
        self.assertEqual(self.run_report(), 0)
        self.assertIn("No searches logged yet", self.out.read_text())

    def test_report_and_log_are_tightened_to_owner_only(self):
        self.log.write_text(line("q"))
        self.out.write_text("stale")
        self.log.chmod(0o644)
        self.out.chmod(0o644)
        self.tmp.chmod(0o755)
        self.assertEqual(self.run_report(), 0)
        self.assertEqual(mode(self.out), 0o600)
        self.assertEqual(mode(self.log), 0o600)
        self.assertEqual(mode(self.tmp), 0o700)

    def test_refuses_git_work_tree_and_overwriting_a_log(self):
        repo = self.tmp / "repo"
        (repo / ".git").mkdir(parents=True)
        for out in (repo / "sub" / "r.html", self.log):
            with self.assertRaises(SystemExit):
                self.run_report("--out", str(out))
        self.assertFalse((repo / "sub").exists())

    def test_refuses_a_target_that_is_not_a_regular_file(self):
        self.assertEqual(self.run_report("--out", os.devnull), 1)
        self.assertTrue(Path(os.devnull).is_char_device())


class AnswerTest(unittest.TestCase):
    def page(self, **fields):
        return report.render_html([report.parse_line(line("q", **fields))])

    def test_web_records_are_escaped_and_only_http_is_linked(self):
        page = self.page(response={"notice": "<b>n</b>", "records": [
            {"title": "<img src=x>", "url": 'https://a.test/?q="><script>',
             "snippet": "snip", "key_facts": "fact"},
            {"title": "bad", "url": "javascript:alert(1)"},
            {"title": "worse", "url": "http://["},
            "not a record",
        ]})
        for raw in ("<img", "<script", "<b>n", 'href="javascript', 'href="http://['):
            self.assertNotIn(raw, page)
        self.assertEqual(without_feedback(page).count("<a href="), 1)
        self.assertIn('rel="noopener noreferrer" referrerpolicy="no-referrer"',
                      page)
        for shown in ("snip", "fact", "&lt;b&gt;n", "javascript:alert(1)"):
            self.assertIn(shown, page)
        self.assertIn(report.CSP, page)

    def test_product_pick_and_refusal(self):
        page = self.page(tool="product_search", response={
            "pick": {"price": 1299.5, "seller": "Shop", "title": "Thing",
                     "url": "https://a.test/p"},
            "alternatives": [{"price": 1300, "seller": "Other"}]})
        for shown in ("$1,299.50 at Shop", "Thing", "Alternatives", "Other"):
            self.assertIn(shown, page)
        page = self.page(tool="product_search", response={
            "refusal": "REFUSAL: none",
            "fallback": {"reason": "no_offers", "query": "Thing <1> price"},
            "near_misses": [{"price": 5, "seller": "S", "why_not": "size"}]})
        self.assertIn("Thing &lt;1&gt; price", page)
        self.assertIn("REFUSAL: none", page)
        self.assertIn("Near misses (not an answer)", page)

    def test_feedback_links_for_the_page_and_each_listed_search(self):
        calls = [report.parse_line(line(f"q{i}"))
                 for i in range(report.MAX_ROWS + 5)]
        page = report.render_html(calls)
        self.assertEqual(page.count(feedback.ISSUE_URL + "?"),
                         1 + 2 * report.MAX_ROWS)
        self.assertIn(GITHUB + "security/advisories/new", page)
        for tag in re.findall(rf'<a [^>]*"{re.escape(GITHUB)}[^>]*>', page):
            self.assertIn('rel="noopener noreferrer"', tag)
            self.assertIn('referrerpolicy="no-referrer"', tag)
        self.assertIn("Issues are public", page)

    def test_line_without_a_response(self):
        self.assertIn("No answer was stored", self.page())


class PermissionTest(OfflineTest):
    def test_new_directory_log_and_cache_are_owner_only(self):
        state = self.tmp / "state"
        os.environ["THRIFTY_SEARCH_HOME"] = str(state)
        self.assertTrue(RL.log_request("q", path=state / "requests.jsonl"))
        self.patch(mw, "CACHE_DIR", state)
        mw._cache_put("q", "q", {})
        self.assertEqual(mode(state), 0o700)
        self.assertEqual({mode(p) for p in state.iterdir()}, {0o600})

    def test_existing_files_are_tightened(self):
        mw._cache_put("q", "q", {})
        entry = next(self.tmp.glob("q_*.json"))
        other = self.tmp / "other.json"
        other.write_text("{}")
        for path in (entry, other):
            path.chmod(0o644)
        private_files.tighten_cache(self.tmp)
        self.assertEqual(mode(entry), 0o600)
        self.assertEqual(mode(other), 0o644)  # not one of ours

    def test_other_existing_directory_and_devnull_are_left_alone(self):
        shared = self.tmp / "shared"
        shared.mkdir()
        shared.chmod(0o755)
        with mock.patch.object(os, "chmod") as chmod:
            private_files.ensure_dir(shared)
            private_files.tighten_file(Path(os.devnull))
            self.assertTrue(RL.log_request("q", path=os.devnull))
        chmod.assert_not_called()
        self.assertEqual(mode(shared), 0o755)


class ProductLoggingTest(OfflineTest):
    def entries(self):
        path = self.tmp / "requests.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()]

    def test_keyless_and_cache_hit(self):
        cached = {"mode": "exact", "query": "q", "refusal": "REFUSAL: x",
                  "offers_passed_gate": [], "meta": {"cache_hit": False}}
        mw._cache_put("pq", "q", cached)
        text = server.product_search("q")
        entry, = self.entries()
        self.assertEqual(entry["tool"], "product_search")
        self.assertIs(entry["cache_hit"], True)
        self.assertEqual(entry["records_returned"], 0)
        self.assertEqual(entry["approx_tokens"], mw.est_tokens(text))
        self.assertEqual(entry["response"], json.loads(text))

    def test_serper_path_refusal(self):
        os.environ["SERPER_API_KEY"] = "test-key"
        server.product_search("")  # refused before any request
        entry, = self.entries()
        self.assertEqual(entry["tool"], "product_search")
        self.assertIs(entry["cache_hit"], False)
        self.assertIn("REFUSAL", entry["response"]["refusal"])

    def test_broken_log_does_not_break_product_search(self):
        os.environ["SERPER_API_KEY"] = "test-key"
        os.environ["THRIFTY_SEARCH_LOG"] = str(self.tmp)
        self.assertIn("REFUSAL", server.product_search(""))


class GroupTest(unittest.TestCase):
    """Searches made for one question are listed under it."""

    def test_questions_searched_in_turns_are_two(self):
        calls = self.calls(*(
            (q, f"2026-12-30T12:00:{at:02}+00:00", {"user_question": asked})
            for q, at, asked in (("a1", 0, "one"), ("b1", 5, "two"),
                                 ("a2", 10, "One "), ("b2", 15, "two"))))
        self.assertEqual([[c.query for c in g]
                          for g in report.group_calls(calls)],
                         [["b1", "b2"], ["a1", "a2"]])

    def test_overlapping_calls_are_placed_where_they_started(self):
        # the later read ends, and is logged, first
        asked = {"user_question": "q", "tool": "read_page"}
        calls = self.calls(
            ("fast", "2026-12-30T12:00:06+00:00",
             {**asked, "latency_ms": 2000}),
            ("slow", "2026-12-30T12:00:10+00:00",
             {**asked, "latency_ms": 10000}))
        page = report.render_html(calls)
        self.assertLess(page.index("read_page: slow"),
                        page.index("read_page: fast"))
        self.assertIn('style="left:0.00%;width:100.00%"', page)
        self.assertIn('style="left:40.00%;width:20.00%"', page)
        self.assertIn(f'<tr class="g"><td>{calls[0].started:%H:%M:%S}', page)

    def test_the_row_limit_does_not_change_a_questions_figures(self):
        calls = self.calls(*(
            (f"{n}-{i}", f"2026-12-30T12:{n}:0{i}+00:00",
             {"user_question": f"q{n}", "approx_tokens": 100})
            for n in (10, 20) for i in range(3)))
        with mock.patch.object(report, "MAX_ROWS", 4):
            page = report.render_html(calls)
        self.assertEqual(page.count('<tr class="sub">'), 4)
        self.assertEqual(page.count("<td>3 searches</td>"), 2)
        self.assertEqual(page.count('<td class="n">300</td>'), 2)
        self.assertIn("2 older searches not listed", page)

    def calls(self, *logged):
        return [report.parse_line(line(q, t, **f)) for q, t, f in logged][::-1]

    def test_one_question_two_rewrites(self):
        asked = "who is the <president> of gaza"
        calls = self.calls(
            ("who governs Gaza", "2026-12-30T12:00:10+00:00",
             {"user_question": asked, "latency_ms": 4000,
              "approx_tokens": 700, "saved_tokens_est": 9000,
              "browsing_tokens": 9700}),
            ("Gaza committee head", "2026-12-30T12:00:30+00:00",
             {"user_question": asked, "latency_ms": 5000,
              "approx_tokens": 600}))
        self.assertEqual([len(g) for g in report.group_calls(calls)], [2])
        page = report.render_html(calls)
        self.assertEqual(page.count('<tr class="g">'), 1)
        self.assertEqual(page.count('<tr class="sub">'), 2)
        self.assertIn("&lt;president&gt;", page)
        self.assertNotIn("<president>", page)
        self.assertIn("<td>2 searches</td>", page)
        self.assertIn('<td class="n">1,300</td><td class="n">9,000</td>', page)
        self.assertIn("<dt>Questions</dt><dd>1</dd>", page)
        self.assertIn("<dt>Searches</dt><dd>2</dd>", page)
        # the first call started 4 s before it was logged
        first = calls[-1].started
        self.assertEqual(f"{first:%M:%S}", "00:06")
        self.assertIn(f'<tr class="g"><td>{first:%H:%M:%S}</td>', page)
        self.assertIn("<summary>Timeline</summary>", page)

    def test_questions_are_kept_apart(self):
        calls = self.calls(
            ("a", "2026-12-30T12:00:00+00:00", {"user_question": "first"}),
            ("b", "2026-12-30T12:00:05+00:00", {"user_question": "second"}),
            ("c", "2026-12-30T12:00:10+00:00", {}),
            ("d", "2026-12-30T12:50:00+00:00", {"user_question": "second"}))
        self.assertEqual([[c.query for c in g]
                          for g in report.group_calls(calls)],
                         [["d"], ["c"], ["b"], ["a"]])

    def test_without_a_question_calls_close_together_are_one(self):
        calls = self.calls(
            ("a", "2026-12-30T12:00:00+00:00", {}),
            ("b", "2026-12-30T12:00:40+00:00", {}),
            ("c", "2026-12-30T12:10:00+00:00", {}))
        self.assertEqual([[c.query for c in g]
                          for g in report.group_calls(calls)],
                         [["c"], ["a", "b"]])
        page = report.render_html(calls)
        self.assertIn("2 searches close together", page)
        # a busy hour is not one question
        busy = [report.parse_line(line(
            str(n), f"2026-12-30T12:{n:02}:00+00:00")) for n in range(60)][::-1]
        self.assertGreater(len(report.group_calls(busy)), 4)
        # a lone search keeps its plain row
        self.assertEqual(page.count('<tr class="g">'), 1)
        self.assertEqual(page.count('<tr class="sub">'), 2)


if __name__ == "__main__":
    unittest.main()
