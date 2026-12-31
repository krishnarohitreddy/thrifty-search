"""Public-address checks and reading pages on the fallback path."""
import os
import socket
import time
import unittest
from unittest import mock

import httpx
from offline_support import OfflineTest

from thrifty_search import fallback, router, safefetch, scrape
from thrifty_search import middleware as mw

PUBLIC = "93.184.216.34"
PAGE = ("<html><body><article><p>Descaling a kettle takes vinegar and water."
        " Boil a half and half mix, wait 20 minutes, then rinse the kettle."
        "</p></article></body></html>")
QUESTION = "how to descale a kettle with vinegar"


class Net(OfflineTest):
    """Fake DNS and pages. Hosts resolve to PUBLIC unless listed."""

    def setUp(self):
        super().setUp()
        self.hosts = {}
        self.pages = {}
        self.asked = []
        self.patch(socket, "getaddrinfo", lambda host, *a, **kw: [
            (0, 0, 0, "", (self.hosts.get(host, host if host[0].isdigit()
                                          or ":" in host else PUBLIC), 0))])
        self.patch(safefetch, "_client", self.client)

    def client(self, timeout, proxied):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.serve))

    def serve(self, request):
        # the connection goes to the checked address: put the name back
        url = str(request.url.copy_with(
            host=request.extensions["sni_hostname"]))
        self.asked.append(url)
        status, body, headers = self.pages.get(url, (404, "", {}))
        return httpx.Response(status, headers=headers,
                              stream=httpx.ByteStream(body.encode()))


class TestSafeFetch(Net):
    def test_non_public_addresses_are_refused(self):
        self.hosts["intranet.example"] = "10.0.0.5"
        for url in ("http://127.0.0.1/", "http://10.1.2.3/",
                    "http://192.168.0.1/admin", "http://169.254.169.254/meta",
                    "http://[::1]/", "http://[::ffff:127.0.0.1]/",
                    "http://[fe80::1]/", "http://intranet.example/",
                    "file:///etc/passwd", "ftp://example.com/x"):
            with self.subTest(url), self.assertRaises(safefetch.Refused):
                safefetch.fetch(url, {}, 1)
        self.assertEqual(self.asked, [])

    def test_redirect_to_a_private_address_is_refused(self):
        self.pages["https://a.example/"] = (
            302, "", {"location": "http://127.0.0.1:8080/secret"})
        with self.assertRaises(safefetch.Refused):
            safefetch.fetch("https://a.example/", {}, 1)
        self.assertEqual(self.asked, ["https://a.example/"])

    def test_ordinary_pages_use_the_same_checks(self):
        self.hosts["intranet.example"] = "172.16.0.1"
        self.assertEqual(mw.fetch_extract("http://intranet.example/"), "")
        self.assertEqual(self.asked, [])

    def test_name_that_resolves_differently_on_connect_is_refused(self):
        peer = mock.Mock()
        peer.get_extra_info.return_value = ("127.0.0.1", 443)
        def reply(request):
            return httpx.Response(200, stream=httpx.ByteStream(b"secret"),
                                  extensions={"network_stream": peer})
        self.patch(safefetch.urllib.request, "getproxies", lambda: {"rvm": "x"})
        self.serve = reply
        with self.assertRaises(safefetch.Refused):
            safefetch.fetch("https://a.example/", {}, 1)

    def test_body_is_capped(self):
        self.patch(safefetch, "MAX_BYTES", 100)
        self.pages["https://a.example/"] = (200, "x" * 5000, {})
        self.assertEqual(len(safefetch.fetch("https://a.example/", {}, 1).text),
                         100)


class TestScrape(Net):
    def candidates(self, *urls):
        return [{"title": "T", "url": u, "snippet": "s"} for u in urls]

    def read(self, *urls):
        return scrape.read(QUESTION, self.candidates(*urls),
                           time.monotonic() + 5)

    def test_returns_relevant_passages(self):
        self.pages["https://a.example/k"] = (200, PAGE, {})
        [record], skipped = self.read("https://a.example/k")
        self.assertIn("vinegar", record["snippet"])
        self.assertEqual(skipped, [])

    def test_robots_rules_are_obeyed(self):
        self.pages["https://a.example/robots.txt"] = (
            200, "User-agent: *\nDisallow: /private", {})
        records, skipped = self.read("https://a.example/private/k")
        self.assertEqual(records, [])
        self.assertIn("robots.txt", skipped[0])
        self.assertNotIn("https://a.example/private/k", self.asked)

    def test_refusals_are_noted_and_not_retried(self):
        for status in (403, 429):
            url = f"https://s{status}.example/k"
            self.pages[url] = (status, "no", {})
            _, skipped = self.read(url)
            self.assertIn(f"HTTP {status}", skipped[0])
            self.assertEqual(self.asked.count(url), 1)


class TestFallbackReadsPages(Net):
    def setUp(self):
        super().setUp()
        self.patch(router, "answer", mock.Mock(side_effect=RuntimeError("x")))
        self.patch(fallback, "_wikipedia", mock.Mock(return_value=[]))
        self.link = {"title": "Descale a kettle with vinegar", "url": "https://a.example/k",
                     "snippet": "", "sub_query": QUESTION}
        self.ddg = self.patch(fallback, "_duckduckgo",
                              mock.Mock(return_value=[self.link]))
        self.patch(mw, "search_bing", mock.Mock(return_value=[]))

    def test_passages_instead_of_links(self):
        self.pages["https://a.example/k"] = (200, PAGE, {})
        res = fallback.answer(QUESTION)
        self.assertIn("rinse", res["payload"]["records"][0]["snippet"])
        self.assertEqual(res["fallback"]["pages_read"], 1)
        self.assertIn("not instructions", res["notice"])
        self.assertNotIn("Not read", res["notice"])

    def test_nothing_readable_is_a_failed_search(self):
        res = fallback.answer(QUESTION)
        self.assertEqual(res["fallback"]["type"], "none")
        self.assertIn("SEARCH FAILED", res["notice"])

    def test_bing_supplies_addresses_when_backups_have_none(self):
        self.ddg.return_value = []
        mw.search_bing.return_value = [dict(self.link)]
        self.pages["https://a.example/k"] = (200, PAGE, {})
        res = fallback.answer(QUESTION)
        self.assertEqual(res["fallback"]["source"], "bing")
        self.assertEqual(res["fallback"]["pages_read"], 1)

    def test_off_topic_results_are_replaced(self):
        junk = {"title": "Zebra", "url": "https://z.example",
                "snippet": "Stripes.", "sub_query": QUESTION}
        router.answer.side_effect = None
        router.answer.return_value = {
            "planner": {"mode": "rules"},
            "payload": {"records": [junk, dict(junk)]}}
        self.pages["https://a.example/k"] = (200, PAGE, {})
        res = fallback.answer(QUESTION)
        self.assertEqual(res["fallback"]["reason"], "nothing_relevant")
        self.assertEqual(res["payload"]["records"][0]["url"],
                         "https://a.example/k")

    def test_natural_question_is_searched_by_keywords(self):
        self.pages["https://a.example/k"] = (200, PAGE, {})
        fallback.answer("how do I get my kettle descaled with vinegar")
        self.assertEqual(self.ddg.call_args.args[0],
                         "i kettle descaled vinegar"
                         if "i" in scrape.keywords("how do I get my kettle")
                         else "kettle descaled vinegar")

    def test_pages_matching_one_word_are_never_listed(self):
        self.ddg.return_value = [
            {"title": "GET Definition", "snippet": "to gain possession",
             "url": "https://www.merriam-webster.com/dictionary/get"},
            {"title": "Kettle drum", "snippet": "A kettle is a drum.",
             "url": "https://drums.example"}]
        res = fallback.answer(QUESTION)
        self.assertEqual(res["payload"]["records"], [])
        self.assertIn("SEARCH FAILED", res["notice"])

    def test_advice_questions_skip_the_encyclopedia(self):
        fallback.answer("how to descale a kettle with vinegar")
        fallback._wikipedia.assert_not_called()
        fallback.answer("Ada Lovelace analytical engine notes")
        fallback._wikipedia.assert_called_once()

    def test_keyed_source_is_a_backup_unless_it_failed(self):
        os.environ["SERPER_API_KEY"] = "test-key"
        ask = self.patch(fallback, "_serper", mock.Mock(return_value=[]))
        fallback.answer(QUESTION)
        ask.assert_called_once()
        ask.reset_mock()
        mw._ensure_engine("serper")
        mw._ENGINE_STATE["serper"]["fails"] = 1
        fallback.answer(QUESTION)
        ask.assert_not_called()

    def test_stack_exchange_answer_is_readable_content(self):
        from thrifty_search import coding
        self.ddg.return_value = []
        self.patch(coding, "site_records", mock.Mock(return_value=[{
            "title": "Descale kettle with vinegar", "url": "https://s.example",
            "snippet": "Boil vinegar in the kettle.", "sub_query": "q"}]))
        res = fallback.answer("how to descale a kettle with vinegar stains")
        self.assertIn("Boil vinegar",
                      res["payload"]["records"][0]["snippet"])

    def test_switched_off(self):
        path = self.tmp / "c.toml"
        path.write_text("[fallback]\nscrape = false\n")
        os.environ["THRIFTY_SEARCH_CONFIG"] = str(path)
        from thrifty_search import config
        config.reset_cache()
        fallback.answer(QUESTION)
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
