"""API keys must not reach tool output, cache files, the request log or logs.

The whole tools run end to end with every key set. The fake services reject
or fail in ways that put the key into the exception text, which is what a
careless "%s" % exc would print.
"""
import json
import os
import unittest
from unittest import mock

import httpx
from offline_support import OfflineTest, response

from thrifty_search import brave, server
from thrifty_search import middleware as mw
from thrifty_search import price_check as P

KEYS = {
    "SERPER_API_KEY": "secret-serper-0001",
    "TAVILY_API_KEY": "secret-tavily-0002",
    "EXA_API_KEY": "secret-exa-0003",
    "BRAVE_API_KEY": "secret-brave-0004",
}
QUESTION = "capital of Australia"
BING = [{"title": "Canberra", "url": "https://bing.example/canberra",
         "snippet": "Canberra is the capital of Australia."}]


def good(url, **kwargs):
    item = {"title": "Canberra capital", "url": "https://k.example/1",
            "link": "https://k.example/2", "content": "Canberra",
            "description": "Canberra", "highlights": ["Canberra"]}
    return response(url, data={"results": [item], "organic": [item],
                               "web": {"results": [item]}, "shopping": []})


def rejected(url, **kwargs):
    return response(url, 401, data={"message": str(kwargs.get("headers"))})


def broken(url, **kwargs):
    raise httpx.LocalProtocolError(f"Illegal header: {kwargs.get('headers')}")


class TestKeysStaySecret(OfflineTest):
    def setUp(self):
        super().setUp()
        os.environ.update(KEYS)
        self.logs = self.capture_logs()
        self.patch(mw, "search", mock.Mock(return_value=list(BING)))
        self.patch(mw, "_wiki_cached", mock.Mock(return_value=[]))
        self.patch(mw, "fetch_extract", mock.Mock(return_value=""))
        self.patch(mw, "_prefetch_extracts", mock.Mock())
        self.patch(mw, "_extract_cached", mock.Mock(return_value=""))
        self.patch(mw, "_ROTATION_ON", False)
        self.patch(server.H, "_intake", mock.Mock(return_value=([], {})))

    def run_tools(self, service):
        self.fake_post(side_effect=service)
        get = self.patch(httpx, "get", mock.Mock(side_effect=service))
        out = [server.web_search(QUESTION),
               server.product_search("Sony WH-1000XM5"),
               server.cache_stats()]
        return "\n".join(out), get

    def assert_no_keys(self, output):
        places = {"output": output, "files": self.state_text(),
                  "logs": "\n".join(self.logs)}
        for place, text in places.items():
            for name, key in KEYS.items():
                with self.subTest(place=place, key=name):
                    self.assertNotIn(key, text)

    def test_successful_calls(self):
        output, get = self.run_tools(good)
        # guard against a vacuous pass: every keyed service really was asked
        asked = {c.args[0] for c in httpx.post.call_args_list}
        self.assertEqual(len(asked), 4, asked)  # serper x2, tavily, exa
        self.assertIn(brave.BRAVE_URL, {c.args[0] for c in get.call_args_list})
        self.assertIn(QUESTION, (self.tmp / "requests.jsonl").read_text())
        self.assert_no_keys(output)

    def test_rejected_keys(self):
        output, _ = self.run_tools(rejected)
        self.assertIn("Serper returned HTTP 401", output)
        self.assertTrue(any("search failed" in line for line in self.logs))
        self.assert_no_keys(output)

    def test_transport_errors_that_quote_the_headers(self):
        output, _ = self.run_tools(broken)
        self.assertIn("LocalProtocolError", output)
        self.assert_no_keys(output)

    def test_serper_error_never_carries_the_request(self):
        for service in (rejected, broken):
            with self.subTest(service.__name__):
                self.fake_post(side_effect=service)
                with self.assertRaises(P.SerperError) as caught:
                    P.fetch_shopping("Sony WH-1000XM5")
                self.assertNotIn(KEYS["SERPER_API_KEY"], str(caught.exception))
                self.assertIsNone(caught.exception.__cause__)
                self.assertTrue(caught.exception.__suppress_context__)

    def test_cached_search_is_stored_without_keys(self):
        self.run_tools(good)
        [stored] = self.cached_payloads("q")
        self.assertNotIn("secret-", json.dumps(stored))


if __name__ == "__main__":
    unittest.main()
