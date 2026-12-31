"""
Unit tests for fallback.py: the time budget and what answers when the
normal search does not. All HTTP and the normal path are faked.
"""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

from thrifty_search import fallback as F
from thrifty_search import router
from thrifty_search import server

QUESTION = "capital of Australia"

DDG_HTML = """
<div class="result result--ad"><a class="result__a"
  href="https://ads.example/x">Ad</a></div>
<div class="result"><a class="result__a"
  href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fcanberra&rut=1">
  Canberra</a><a class="result__snippet">Canberra is the capital of
  Australia.</a></div>
"""
WIKI_JSON = {"query": {"pages": {
    "2": {"index": 2, "title": "Capital punishment",
          "extract": "A legal penalty."},
    "1": {"index": 1, "title": "Canberra",
          "extract": "Canberra is the capital city of Australia."},
}}}


class Response:
    def __init__(self, status_code=200, text="", data=None):
        self.status_code = status_code
        self.text = text
        self.data = data

    def json(self):
        return self.data


def record(title="Old"):
    return {"title": title, "url": "https://example.org/old",
            "snippet": "An old snippet.", "sub_query": QUESTION}


def found(records):
    return {"question": QUESTION, "cache_hit": False,
            "payload": {"question": QUESTION, "records": records},
            "payload_tokens_est": 10, "n_records": len(records),
            "sub_queries": [QUESTION], "planner": {"mode": "rules"},
            "timings": {"total_ms": 1.0}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.ddg = Response(text=DDG_HTML)
        self.wiki = Response(data=WIKI_JSON)
        self.http_calls = []
        self.release = threading.Event()
        self.addCleanup(self.release.set)  # let abandoned threads finish
        self.patch(F.mw, "CACHE_DIR", self.tmp)
        self.patch(F.mw, "TOKEN_BUDGET", 800)
        self.patch(F.mw, "_WIKI_DOWN_UNTIL", [0.0])
        self.patch(F.httpx, "get", self.fake_get)
        # reading pages is covered in test_scrape.py
        self.patch(F.scrape, "read", mock.Mock(return_value=([], [])))
        self.patch(F.mw, "search_bing", mock.Mock(return_value=[]))
        self.router = self.patch(F.router, "answer",
                                 mock.Mock(return_value=found([])))
        env = mock.patch.dict(os.environ, {
            "THRIFTY_SEARCH_LOG": str(self.tmp / "log.jsonl"),
            F.DEADLINE_ENV: "2"})
        env.start()
        self.addCleanup(env.stop)

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def fake_get(self, url, **kwargs):
        self.http_calls.append(url)
        reply = self.ddg if url == F.DDG_URL else self.wiki
        if callable(reply):
            reply = reply()
        if isinstance(reply, Exception):
            raise reply
        return reply

    # held for 10 s, so the time bounds below leave room for slow CI runners
    def hang(self, *args, **kwargs):
        self.release.wait(10)
        raise RuntimeError("released")

    def cache(self, question, age_s=3 * 86400):
        F.mw._cache_put("q", question, found([record()]))
        then = time.time() - age_s
        os.utime(F.mw._cache_path("q", question), (then, then))


class TestSuccess(Base):
    def test_normal_answer_is_returned_untouched(self):
        self.router.return_value = found([record("New")])
        res = F.answer(QUESTION)
        self.assertIs(res, self.router.return_value)
        self.assertNotIn("fallback", res)
        self.assertEqual(self.http_calls, [])

    def test_web_search_reports_no_fallback(self):
        self.router.return_value = found([record("New")])
        out = json.loads(server.web_search(QUESTION))
        self.assertNotIn("fallback", out["meta"])
        self.assertNotIn("notice", out)


class TestTriggers(Base):
    def test_timeout_returns_on_time(self):
        self.router.side_effect = self.hang
        started = time.monotonic()
        res = F.answer(QUESTION)
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertEqual(res["fallback"]["reason"], "timeout")
        self.assertEqual(res["fallback"]["source"], "duckduckgo")

    def test_exception(self):
        self.router.side_effect = httpx.ConnectError("down")
        res = F.answer(QUESTION)
        self.assertEqual(res["fallback"]["reason"], "error")
        self.assertIn("ConnectError", res["fallback"]["detail"])
        self.assertEqual(res["payload"]["records"][0]["url"],
                         "https://example.org/canberra")
        self.assertNotIn("ads.example", str(res["payload"]))

    def test_empty_result(self):
        res = F.answer(QUESTION)
        self.assertEqual(res["fallback"]["reason"], "no_results")
        self.assertEqual(res["fallback"]["type"], "backup_search")
        self.assertIn("BACKUP", res["notice"])


class TestStaleCache(Base):
    def test_old_entry_is_served_and_marked(self):
        self.cache(QUESTION)
        res = F.answer(QUESTION)
        self.assertEqual(res["fallback"]["type"], "stale_cache")
        self.assertGreaterEqual(res["fallback"]["cache_age_s"], 3 * 86400)
        self.assertIn("STALE", res["notice"])
        self.assertIn("3 days ago", res["notice"])
        self.assertTrue(res["cache_hit"])
        self.assertEqual(self.http_calls, [])

    def test_never_for_time_sensitive_questions(self):
        for question in ("Apple stock price today", "weather in London"):
            self.cache(question)
            res = F.answer(question)
            self.assertNotEqual(res["fallback"]["type"], "stale_cache",
                                question)

    def test_token_budget_applies_to_old_entry(self):
        F.mw._cache_put("q", QUESTION,
                        found([record(str(i)) for i in range(30)]))
        F.mw.TOKEN_BUDGET = 150
        res = F.answer(QUESTION)
        self.assertLessEqual(res["payload_tokens_est"], 150)

    def test_fallback_is_not_written_to_the_cache(self):
        F.answer(QUESTION)
        self.assertEqual(list(self.tmp.glob("q_*.json")), [])


class TestBackupSources(Base):
    def test_bot_challenge_moves_on_to_wikipedia(self):
        self.ddg = Response(status_code=202, text=DDG_HTML)
        res = F.answer(QUESTION)
        self.assertEqual(res["fallback"]["source"], "wikipedia")
        self.assertIn("HTTP 202", res["fallback"]["backup_problems"][0])
        # the off-topic hit is dropped
        self.assertEqual([r["title"] for r in res["payload"]["records"]],
                         ["Canberra"])

    def test_hung_source_does_not_starve_the_next(self):
        self.ddg = self.hang
        started = time.monotonic()
        res = F.answer(QUESTION)
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertEqual(res["fallback"]["source"], "wikipedia")


class TestAllFailed(Base):
    def test_clear_failure_without_records(self):
        self.router.side_effect = RuntimeError("boom")
        self.ddg = httpx.ConnectTimeout("slow")
        self.wiki = Response(status_code=429)
        text = server.web_search(QUESTION)
        out = json.loads(text)
        self.assertEqual(set(out), {"records", "notice"})
        self.assertEqual(out["records"], [])
        self.assertIn("Do not guess", out["notice"])
        self.assertIn("kp=1", out["notice"])
        self.assertLess(len(text) // 4, 60)
        # what was tried stays in the log
        entry = json.loads((self.tmp / "log.jsonl").read_text())
        self.assertIn("boom", entry["fallback"]["detail"])
        self.assertEqual(len(entry["fallback"]["backup_problems"]), 3)
        self.assertEqual(entry["response"], out)

    def test_everything_hanging_still_returns_in_budget(self):
        self.router.side_effect = self.hang
        self.ddg = self.wiki = self.hang
        started = time.monotonic()
        res = F.answer(QUESTION)
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertEqual(res["fallback"]["type"], "none")


class TestDeadlineSetting(unittest.TestCase):
    def test_default_and_bad_values(self):
        for value, expected in (("12.5", 12.5), ("soon", 15.0), ("0", 15.0),
                                ("inf", 15.0), ("nan", 15.0)):
            with mock.patch.dict(os.environ, {F.DEADLINE_ENV: value}):
                self.assertEqual(F.deadline_s(), expected, value)


class TestRouteFailure(unittest.TestCase):
    def test_raising_route_falls_through(self):
        def broken(question):
            raise RuntimeError("bad route")

        def working(question):
            return {"from": "second"}

        with mock.patch.object(router, "ROUTES", (broken, working)):
            self.assertEqual(router.answer(QUESTION), {"from": "second"})


class TestEmptyRetry(unittest.TestCase):
    """middleware.run() must not sleep past its caller's deadline."""

    def run_empty(self, seconds_left):
        F.mw.DEADLINE.at = time.monotonic() + seconds_left
        self.addCleanup(delattr, F.mw.DEADLINE, "at")
        with mock.patch.object(F.mw, "_run_once",
                               return_value={"n_records": 0}) as once, \
                mock.patch.object(F.mw.time, "sleep") as sleep:
            F.mw.run(QUESTION, use_cache=False)
        return once.call_count, sleep.call_count

    def test_retry_skipped_when_it_cannot_finish(self):
        self.assertEqual(self.run_empty(5), (1, 0))

    def test_retry_kept_when_there_is_time(self):
        self.assertEqual(self.run_empty(60), (2, 1))


if __name__ == "__main__":
    unittest.main()
