"""Tavily and Exa adapters and their wiring into the pool. All HTTP faked."""
import os
import unittest
from unittest import mock

import httpx
from offline_support import OfflineTest, response

from thrifty_search import exa, tavily
from thrifty_search import middleware as mw

KEY = "fake-adapter-key"
BING = [{"title": "Bing", "url": "https://bing.example", "snippet": "b"}]


class Adapter:
    """One row of the table the shared tests run over."""

    def __init__(self, name, module, url, search, parse, field, wrap):
        self.name, self.module, self.url = name, module, url
        self.search, self.parse = search, parse
        self.env = f"{name.upper()}_API_KEY"
        self.field, self.wrap = field, wrap

    def item(self, i, text="text"):
        return {"title": f"T{i}", "url": f"https://{self.name}.example/{i}",
                self.field: self.wrap(text)}

    def reply(self, *items):
        return response(self.url, data={"results": list(items)})


ADAPTERS = (
    Adapter("tavily", tavily, tavily.TAVILY_URL, tavily.search_tavily,
            tavily.parse_tavily_response, "content", lambda t: t),
    Adapter("exa", exa, exa.EXA_URL, exa.search_exa,
            exa.parse_exa_response, "highlights", lambda t: [t]),
)


class TestRequests(OfflineTest):
    def test_tavily_request(self):
        a = ADAPTERS[0]
        post = self.fake_post(a.reply())
        a.search("q", KEY, n=3)
        post.assert_called_once_with(
            a.url, json={"query": "q", "max_results": 3},
            headers={"Authorization": f"Bearer {KEY}"}, timeout=a.module.TIMEOUT)

    def test_exa_request(self):
        a = ADAPTERS[1]
        post = self.fake_post(a.reply())
        a.search("q", KEY, n=3)
        post.assert_called_once_with(
            a.url,
            json={"query": "q", "numResults": 3,
                  "contents": {"highlights": True}},
            headers={"x-api-key": KEY}, timeout=a.module.TIMEOUT)

    def test_http_error_raises(self):
        for a in ADAPTERS:
            with self.subTest(a.name):
                self.fake_post(response(a.url, 401, data={}))
                with self.assertRaises(httpx.HTTPStatusError):
                    a.search("q", KEY)


class TestParsing(unittest.TestCase):
    def test_maps_truncates_and_limits(self):
        for a in ADAPTERS:
            with self.subTest(a.name):
                data = {"results": [a.item(i, "x" * 900) for i in range(5)]}
                out = a.parse(data, n=2)
                self.assertEqual([r["title"] for r in out], ["T0", "T1"])
                self.assertEqual(len(out[0]["snippet"]),
                                 a.module.SNIPPET_CHARS)

    def test_malformed_payloads_give_no_results(self):
        for a in ADAPTERS:
            for data in (None, [], {}, {"results": None}, {"results": "x"},
                         {"results": [None, "x", {}, {"url": ""},
                                      {"url": 5}]}):
                with self.subTest(a.name, data=data):
                    self.assertEqual(a.parse(data), [])

    def test_missing_title_and_text_become_empty_strings(self):
        for a in ADAPTERS:
            with self.subTest(a.name):
                out = a.parse({"results": [{"url": "https://x.example"}]})
                self.assertEqual(out, [{"title": "", "snippet": "",
                                        "url": "https://x.example"}])

    def test_exa_skips_non_string_highlights(self):
        out = exa.parse_exa_response({"results": [
            {"url": "https://x.example", "highlights": ["a", 1, None, "b"]}]})
        self.assertEqual(out[0]["snippet"], "a b")


class TestWiring(OfflineTest):
    def setUp(self):
        super().setUp()
        self.patch(mw, "_search_cached",
                   mock.Mock(side_effect=lambda q: [dict(r) for r in BING]))

    def titles(self):
        return [r["title"] for r in mw._search_all("q", fact=False)]

    def test_results_join_the_pool_and_the_repeat_is_cached(self):
        for a in ADAPTERS:
            with self.subTest(a.name), \
                    mock.patch.dict(os.environ, {a.env: KEY}):
                post = self.fake_post(a.reply(a.item(1)))
                self.assertEqual(self.titles(), ["T1", "Bing"])
                self.assertEqual(self.titles(), ["T1", "Bing"])
                self.assertEqual(post.call_count, 1)

    def test_no_key_means_no_call(self):
        post = self.fake_post()
        self.assertEqual(self.titles(), ["Bing"])
        post.assert_not_called()

    def test_failures_leave_the_free_results_and_cache_nothing(self):
        for a in ADAPTERS:
            for failure in (httpx.ReadTimeout("slow"),
                            response(a.url, 429, data={}),
                            response(a.url, text="<html>"),
                            a.reply()):
                with self.subTest(a.name, failure=failure), \
                        mock.patch.dict(os.environ, {a.env: KEY}):
                    post = self.fake_post(failure)
                    self.assertEqual(self.titles(), ["Bing"])
                    self.assertEqual(post.call_count, 1)
        self.assertEqual(list(self.tmp.glob("sq_*")), [])


if __name__ == "__main__":
    unittest.main()
