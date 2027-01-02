"""The per-call trace: which step found, dropped or refused what."""
import json
import os
import threading
import time
from unittest import mock

import httpx
from offline_support import OfflineTest, response
from test_price_check import QUERY, item, shopping

from thrifty_search import fallback, report, report_trace, safefetch, server
from thrifty_search import middleware as mw
from thrifty_search import price_check as P
from thrifty_search import trace

QUESTION = "What is the tallest mountain in Tanzania?"
GOOD = "https://example.org/kilimanjaro"
JUNK = "https://example.org/what-is"


def bing_page(*hits):
    return "".join(
        f'<li class="b_algo"><h2><a href="{url}">{title}</a></h2>'
        f'<div class="b_caption"><p>{snippet}</p></div></li>'
        for url, title, snippet in hits)


class TraceTest(OfflineTest):
    def setUp(self):
        super().setUp()
        os.environ.pop(trace.TRACE_ENV, None)
        self.patch(mw, "EMPTY_RETRY_WAIT_S", 0)
        self.patch(mw, "_WIKI_MIN_INTERVAL", 0)
        self.patch(mw, "_WIKI_DOWN_UNTIL", [0.0])
        self.patch(mw, "_WIKI_FAILS", [0])

    def last(self):
        lines = (self.tmp / "requests.jsonl").read_text().splitlines()
        return json.loads(lines[-1])

    def web(self, hits=(), articles=(), status=200, wiki_status=200):
        """Fake Bing, Wikipedia and every page; all else fails."""
        def get(url, params=None, **kwargs):
            if "bing.com" in url:
                return response(url, status, text=bing_page(*hits))
            if "wikipedia.org" in url:
                pages = {str(i): {"index": i, "title": t, "extract": e}
                         for i, (t, e) in enumerate(articles)}
                return response(url, wiki_status,
                                data={"query": {"pages": pages}})
            raise httpx.ConnectError("offline")

        self.patch(httpx, "get", get)
        self.patch(safefetch, "fetch", mock.Mock(
            side_effect=safefetch.Refused("out of time")))

    def steps(self, kind, source=None):
        return [s for s in self.last()["trace"]["steps"]
                if s["kind"] == kind and source in (None, s["source"])]


class TestCollector(TraceTest):
    def test_outside_a_call_nothing_is_recorded_or_raised(self):
        trace.step("search", "bing", kept=1)
        trace.decide("search", "timeout")
        self.assertIsNone(trace.finish())

    def test_worker_threads_add_to_the_trace_of_their_call(self):
        trace.begin()
        for target in (trace.carry(lambda: trace.step("plan")),
                       lambda: trace.step("fetch")):
            thread = threading.Thread(target=target)
            thread.start()
            thread.join()
        self.assertEqual([s["kind"] for s in trace.finish()["steps"]],
                         ["plan"])

    def test_steps_know_when_they_started_and_the_call_its_length(self):
        trace.begin()
        started = time.perf_counter()
        time.sleep(0.02)
        trace.step("plan")
        trace.step("search", "bing", started=started)
        got = trace.finish()
        plan, search = got["steps"]
        self.assertGreaterEqual(plan["at"], 15)
        # a step given its start began then, not when it was reported
        self.assertLess(search["at"], 5)
        self.assertGreaterEqual(search["ms"], 15)
        self.assertGreaterEqual(got["ms"], plan["at"])

    def test_a_search_that_outlives_its_call_does_not_reach_the_next(self):
        trace.begin()
        late = trace.carry(lambda: trace.step("fetch"))
        trace.finish()
        trace.begin()
        late()
        self.assertEqual(trace.finish()["steps"], [])

    def test_errors_are_labels_and_addresses_lose_their_secrets(self):
        trace.begin()
        trace.step("search", "x", error="bad key sk-1 at https://a.test/?k=1")
        trace.step("fetch", url="https://u:pw@a.test/p?token=s3cret#frag")
        first, second = trace.finish()["steps"]
        self.assertEqual(first["error"], "other")
        for secret in ("pw", "s3cret", "frag"):
            self.assertNotIn(secret, second["url"])

    def test_bad_values_never_raise(self):
        trace.begin()
        trace.step("search", query=None, started="soon")
        self.assertEqual(trace.finish()["steps"], [])

    def test_size_is_bounded_and_late_filters_are_kept(self):
        trace.begin()
        trace.step("plan", "rules", queries=["q" * 900] * 50)
        for _ in range(300):
            trace.step("fetch", "page", url="https://a.test/" + "p" * 900)
        trace.step("filter", "token budget", drops={"over_budget": 2})
        got = trace.finish()
        self.assertLessEqual(len(json.dumps(got["steps"])), trace.MAX_CHARS)
        self.assertEqual(got["detail"], "counts")
        self.assertEqual([s["kind"] for s in got["steps"]][::len(got["steps"]) - 1],
                         ["plan", "filter"])
        self.assertEqual(got["steps_omitted"] + len(got["steps"]), 302)


class TestWebSearch(TraceTest):
    def test_a_dropped_result_and_an_unread_page_are_visible(self):
        self.web(hits=[(JUNK, "What is what", "a word"),
                       (GOOD, "Tallest mountain in Tanzania",
                        "Kilimanjaro is the tallest mountain in Tanzania.")],
                 articles=[("Mount Kilimanjaro", "The tallest mountain in "
                            "Tanzania is Kilimanjaro, 5,895 m."),
                           ("Tanzania", "Tanzania has a tall mountain.")])
        out = json.loads(server.web_search(QUESTION))
        self.assertTrue(out["records"])
        self.assertNotIn("trace", out)
        got = self.last()["trace"]
        self.assertEqual(got["detail"], "full")
        self.assertNotIn("decided_by", got)
        plan = self.steps("plan")[0]
        self.assertTrue(plan["queries"])
        asked = {s["query"] for s in self.steps("search", "bing")}
        self.assertLessEqual(set(plan["queries"]), asked)
        self.assertEqual(self.steps("search", "bing")[0]["kept"], 2)
        self.assertEqual(self.steps("search", "wikipedia")[0]["kept"], 2)
        self.assertEqual(self.steps("filter", "relevance")[0]["drops"],
                         {"off_topic": 1})
        page = self.steps("fetch", "page")[0]
        self.assertTrue(page["url"].startswith("https://"))
        self.assertEqual((page["kept"], page["error"]), (0, "Refused"))
        self.assertIn("ms", page)
        # no result or page text, only figures
        self.assertNotIn("5,895", json.dumps(got))

        server.web_search(QUESTION)
        cached = self.last()["trace"]["steps"]
        self.assertEqual((cached[0]["source"], cached[0]["cached"]),
                         ("saved answer", True))

    def test_source_not_reached_and_the_deciding_step(self):
        self.web(status=429, wiki_status=503)
        out = json.loads(server.web_search(QUESTION))
        self.assertEqual(out["records"], [])
        self.assertEqual(self.steps("search", "bing")[0]["error"], "HTTP 429")
        self.assertIn("HTTP 503", {
            s.get("error") for s in self.steps("search", "wikipedia")})
        self.assertEqual(self.last()["trace"]["decided_by"],
                         {"step": "search", "reason": "no_results"})
        self.assertEqual(self.last()["fallback"]["reason"], "no_results")

    def test_cut_by_the_token_budget(self):
        records = [{"title": f"t{i}", "url": f"https://a.test/{i}",
                    "snippet": "s" * 400, "sub_query": "q"} for i in range(9)]
        self.patch(mw, "TOKEN_BUDGET", 300)
        trace.begin()
        mw._enforce_budget({"question": "q", "records": records})
        cut = trace.finish()["steps"][0]
        self.assertEqual((cut["source"], cut["in"]), ("token budget", 9))
        self.assertEqual(cut["drops"], {"over_budget": 9 - len(records)})
        self.assertLess(cut["tokens"], cut["tokens_in"])

    def test_a_timeout_is_the_normal_search_s(self):
        self.web()
        self.patch(fallback.router, "answer", lambda q: time.sleep(5))
        os.environ["THRIFTY_SEARCH_DEADLINE_S"] = "0.3"
        server.web_search(QUESTION)
        self.assertEqual(self.steps("search", "normal search")[0]["error"],
                         "timeout")
        self.assertEqual(self.last()["trace"]["decided_by"]["reason"],
                         "timeout")

    def test_counts_only_leaves_out_queries_and_addresses(self):
        os.environ[trace.TRACE_ENV] = "counts"
        self.web(hits=[(GOOD, "Tallest mountain in Tanzania", "Kilimanjaro")])
        server.web_search(QUESTION)
        got = self.last()["trace"]
        self.assertEqual(got["detail"], "counts")
        self.assertTrue(self.steps("search", "bing"))
        for step in got["steps"]:
            self.assertFalse({"query", "queries", "url"} & set(step))


class TestProductSearch(TraceTest):
    def test_refusal_reason_matches_the_reply(self):
        os.environ["SERPER_API_KEY"] = "serper-test-key"
        for items, step in (((), "search"), ((item(source="eBay"),), "verify")):
            with self.subTest(step):
                self.patch(mw, "CACHE_DIR", self.tmp / step)
                answer = response(P.SHOPPING_URL, data=shopping(*items))
                self.fake_post(answer, answer)
                out = json.loads(server.product_search(QUERY))
                got = self.last()["trace"]
                self.assertEqual(got["decided_by"], {
                    "step": step, "reason": out["fallback"]["reason"]})
                self.assertEqual(
                    self.steps("search", "google shopping")[0].get("kept"),
                    len(items))
        self.assertEqual(self.steps("verify")[0]["drops"], {"marketplace": 1})
        self.assertNotIn("serper-test-key", self.state_text())

    def test_a_second_search_is_a_step_of_its_own_even_when_it_fails(self):
        os.environ["SERPER_API_KEY"] = "serper-test-key"
        nothing = response(P.SHOPPING_URL, data=shopping())
        found = response(P.SHOPPING_URL, data=shopping(item()))
        limited = response(P.SHOPPING_URL, 429, data={})
        for second, kept, error in ((found, 1, None),
                                    (limited, 0, "Serper returned HTTP 429")):
            with self.subTest(error):
                self.patch(mw, "CACHE_DIR", self.tmp / str(kept))
                self.fake_post(nothing, second)
                server.product_search(QUERY)
                steps = self.steps("search", "google shopping")
                self.assertEqual(len(steps), 2)
                self.assertNotEqual(steps[0]["query"], steps[1]["query"])
                self.assertEqual(steps[1].get("kept"), kept)
                self.assertEqual(steps[1].get("error"), error)

    def test_a_named_price_was_not_refused(self):
        os.environ["SERPER_API_KEY"] = "serper-test-key"
        self.fake_post(response(P.SHOPPING_URL, data=shopping(item())))
        server.product_search(QUERY)
        self.assertNotIn("decided_by", self.last()["trace"])
        self.assertEqual(self.steps("verify")[0]["kept"], 1)


class TestReadPage(TraceTest):
    def test_an_unread_page_names_its_status(self):
        out = json.loads(server._read_page("ftp://a.test/x", "", 800))
        self.assertEqual(self.last()["trace"]["decided_by"],
                         {"step": "fetch", "reason": out["status"]})


class TestReport(TraceTest):
    def page(self, logged):
        return report.render_html([report.parse_line(json.dumps({
            "timestamp": "2026-12-20T12:00:00+00:00", "query": "q",
            "response": {"records": []}, "trace": logged}))])

    def test_steps_are_shown_under_the_answer_and_escaped(self):
        page = self.page({
            "decided_by": {"step": "search", "reason": "timeout"},
            "steps": [{"kind": "search", "source": "bing", "query": "<b>x",
                       "in": 3, "kept": 1, "drops": {"<i>": 2}, "ms": 12.6}]})
        self.assertLess(page.index("<summary>Answer"),
                        page.index("How the search went"))
        self.assertIn("1 of 3 kept", page)
        self.assertIn("13 ms", page)
        self.assertIn("search (timeout) 1", page)
        self.assertIn("&lt;b&gt;x", page)
        self.assertNotIn("<b>x", page)
        self.assertNotIn("<i>", page)

    def test_timed_steps_are_drawn_as_a_waterfall(self):
        page = self.page({"ms": 400, "steps": [
            {"kind": "plan", "source": "rules", "at": 0, "ms": 2},
            {"kind": "search", "source": "<b>bing", "at": 2, "ms": 198},
            {"kind": "search", "source": "brave", "at": 2, "ms": 300},
            {"kind": "filter", "source": "token budget", "at": 390}]})
        self.assertIn("How the search went</strong> &middot; 400 ms", page)
        self.assertEqual(page.count('class="wf-bar'), 4)
        self.assertIn('class="wf-bar k-search" style="left:0.50%;'
                      'width:49.50%"', page)
        # a step with no length is a mark where it happened
        self.assertIn('style="left:97.50%;width:0.00%"', page)
        self.assertIn("&lt;b&gt;bing", page)
        self.assertNotIn("<b>bing", page)

    def test_steps_without_start_times_are_drawn_from_zero(self):
        page = self.page({"steps": [{"kind": "search", "ms": 12},
                                    {"kind": "fetch", "ms": 48}]})
        self.assertIn("Start times were not recorded", page)
        self.assertIn('class="wf-bar k-search" style="left:0.00%;'
                      'width:25.00%"', page)

    def test_steps_without_any_timing_are_only_listed(self):
        page = self.page({"steps": [{"kind": "search", "kept": 2}]})
        self.assertIn("How the search went", page)
        self.assertNotIn('class="wf-bar', page)

    def test_old_lines_and_damaged_traces_show_nothing(self):
        for logged in (None, "x", {}, {"steps": "x"}, {"steps": [1]},
                       {"steps": [], "decided_by": 3}):
            with self.subTest(logged):
                self.assertEqual(report_trace.steps_block(logged), "")
                self.assertNotIn("How the search went", self.page(logged))
