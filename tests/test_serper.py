"""Serper adapter and its wiring. All HTTP is faked; no real key is used."""
import os
import unittest
from unittest import mock

import httpx

from thrifty_search import config as C
from thrifty_search import middleware as mw
from thrifty_search import router
from thrifty_search import serper as S

KEY = "test-key"
PAYLOAD = {"organic": [
    {"title": "One", "link": "https://one.example", "snippet": "first"},
    {"title": "No link"},
]}
BING = [{"title": "Bing", "url": "https://bing.example", "snippet": "b"}]


def reply(status=200, data=PAYLOAD):
    return httpx.Response(status, json=data,
                          request=httpx.Request("POST", S.SERPER_URL))


class TestAdapter(unittest.TestCase):
    def test_request_has_key_header_and_safe_search(self):
        with mock.patch.object(S.httpx, "post", return_value=reply()) as post:
            out = S.search_serper("a question", KEY)
        self.assertEqual(post.call_args.args, (S.SERPER_URL,))
        self.assertEqual(post.call_args.kwargs["headers"], {"X-API-KEY": KEY})
        self.assertEqual(post.call_args.kwargs["json"]["safe"], "active")
        self.assertEqual(out, [{"title": "One", "url": "https://one.example",
                                "snippet": "first"}])

    def test_garbage_payload(self):
        for data in (None, {}, {"organic": None}, {"organic": ["x"]}):
            self.assertEqual(S.parse_serper_response(data), [])


class TestWiring(unittest.TestCase):
    def setUp(self):
        C.reset_cache()
        self.addCleanup(C.reset_cache)
        self.stored = {}
        state = {k: dict(v) for k, v in mw._ENGINE_STATE.items()}
        stats = {k: dict(v) for k, v in mw.SOURCE_STATS.items()}
        for patcher in (
                mock.patch.dict(mw._ENGINE_STATE, state, clear=True),
                mock.patch.dict(mw.SOURCE_STATS, stats, clear=True),
                mock.patch.dict(os.environ, {"SERPER_API_KEY": KEY}),
                mock.patch.object(mw, "_cache_get",
                                  lambda kind, key: self.stored.get(key)),
                mock.patch.object(mw, "_cache_put",
                                  lambda kind, key, value:
                                  self.stored.__setitem__(key, value)),
                mock.patch.object(mw, "_search_cached",
                                  return_value=list(BING))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def search(self, post):
        with mock.patch.object(S.httpx, "post", post):
            return mw._search_all("q", fact=False)

    def test_serper_adds_to_free_results_and_the_repeat_is_cached(self):
        post = mock.Mock(return_value=reply())
        self.assertEqual([r["title"] for r in self.search(post)],
                         ["One", "Bing"])
        self.assertEqual(self.search(post)[0]["source"], "serper")
        self.assertEqual(post.call_count, 1)
        self.assertNotIn(KEY, repr(self.stored))

    def test_no_key_means_no_call(self):
        os.environ.pop("SERPER_API_KEY")
        post = mock.Mock()
        self.assertEqual(self.search(post)[0]["title"], "Bing")
        post.assert_not_called()

    def test_failures_fall_back_to_free_sources(self):
        for post in (mock.Mock(side_effect=httpx.ReadTimeout("slow")),
                     mock.Mock(return_value=reply(400, {
                         "message": "Not enough credits"})),
                     mock.Mock(return_value=reply(403, {})),
                     mock.Mock(return_value=reply(data={"organic": []}))):
            self.assertEqual(self.search(post)[0]["title"], "Bing")
        self.assertEqual(self.stored, {})  # nothing bad was cached

    def test_repeated_errors_stop_the_calls(self):
        post = mock.Mock(side_effect=httpx.ConnectError("down"))
        for _ in range(8):
            self.search(post)
        self.assertEqual(post.call_count, mw._ENGINE_FAIL_LIMIT)


class TestLiveRoutesNeverUseSerper(unittest.TestCase):
    QUESTIONS = {
        "weather": "weather in London",
        "news": "AI news today",
        "time": "what time is it in Tokyo",
        "fx": "USD to EUR",
        "version": "latest Python version",
    }

    def test_claimed_questions_do_not_reach_web_search(self):
        answered = {"payload": {"records": [{}]}}
        for route, question in self.QUESTIONS.items():
            module = {"weather": router.weather,
                      "news": router.news}.get(route, router.instant)
            with mock.patch.dict(os.environ, {"SERPER_API_KEY": KEY}), \
                    mock.patch.object(router.weather, "lookup",
                                      return_value=None), \
                    mock.patch.object(router.news, "lookup",
                                      return_value=None), \
                    mock.patch.object(router.instant, "lookup",
                                      return_value=None), \
                    mock.patch.object(module, "lookup",
                                      return_value=answered), \
                    mock.patch.object(router.mw, "run") as web, \
                    mock.patch.object(S.httpx, "post") as post:
                self.assertIs(router.answer(question), answered, route)
            web.assert_not_called()
            post.assert_not_called()

    def test_real_route_detection_claims_these_questions(self):
        self.assertIsNotNone(router.weather.detect(self.QUESTIONS["weather"]))
        self.assertIsNotNone(router.news.detect(self.QUESTIONS["news"]))
        instant = router.instant
        for name, patterns in (("time", instant._TIME_PATTERNS),
                               ("fx", (instant._FX_PATTERN,)),
                               ("version", instant._VERSION_PATTERNS)):
            text = instant.live.normalise(self.QUESTIONS[name])
            self.assertTrue(any(p.match(text) for p in patterns), name)


if __name__ == "__main__":
    unittest.main()
