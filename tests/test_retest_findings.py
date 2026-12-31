"""Stuck pages, unencodable text, huge robots.txt, odd host names and other
inputs that once hung, crashed or leaked."""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.robotparser import RobotFileParser

import httpx

from offline_support import OfflineTest
from test_fetch_hardening import Server
from test_read_page import Browser, Request, devtools
from thrifty_search import blocklist
from thrifty_search import config
from thrifty_search import egress
from thrifty_search import pagebrowser
from thrifty_search import readpage
from thrifty_search import render
from thrifty_search import request_log
from thrifty_search import safefetch
from thrifty_search import scrape
from thrifty_search import server
from thrifty_search.cleantext import clean

URL = "https://shop.example/p"
HALF = "\ud800"


class StuckBrowserTest(unittest.TestCase):
    def test_a_detach_that_never_returns_is_left_behind(self):
        tab = devtools(3)
        session = tab.context.new_cdp_session.return_value

        async def never():
            await asyncio.Event().wait()

        session.detach = never
        with mock.patch.object(pagebrowser, "DETACH_S", 0.05):
            self.assertEqual(asyncio.run(asyncio.wait_for(
                pagebrowser._evaluate(tab, "1"), 2)), 3)

    def test_a_loop_that_stops_answering_is_killed(self):
        release = threading.Event()
        self.addCleanup(release.set)

        async def wedged(*args):
            release.wait(30)

        with mock.patch.object(pagebrowser, "_bounded", wedged), \
                mock.patch.object(pagebrowser, "CLEANUP_S", 0.1), \
                mock.patch.object(pagebrowser, "KILLED_S", 0.1), \
                mock.patch.object(pagebrowser, "kill_browser") as kill, \
                mock.patch("urllib.request.getproxies", dict):
            started = time.monotonic()
            with self.assertRaisesRegex(pagebrowser.RenderError,
                                        "out of time"):
                pagebrowser.render(URL, lambda u: True, timeout=0.1)
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(kill.call_args.args[0].startswith(
            "--thrifty-render="))

    def test_only_the_marked_processes_are_killed(self):
        marker = f"--thrifty-test={os.getpid()}-{time.monotonic_ns()}"
        sleep = [sys.executable, "-c", "import time; time.sleep(60)"]
        ours = subprocess.Popen([*sleep, marker])
        other = subprocess.Popen(sleep)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.addCleanup(ours.kill)
        pagebrowser.kill_browser(marker)
        self.assertNotEqual(ours.wait(5), 0)
        self.assertIsNone(other.poll())


class GateTest(OfflineTest):
    def load(self, browser):
        self.patch(pagebrowser, "_settle", mock.AsyncMock())
        self.patch(pagebrowser, "_content",
                   mock.AsyncMock(return_value=("T", "<p>hi</p>")))
        return asyncio.run(pagebrowser._load(
            browser, URL, lambda u: True, egress.Egress(1000)))

    def test_a_popup_without_a_frame_is_aborted(self):
        class NoFrame(Request):
            @property
            def frame(self):
                raise RuntimeError("Frame is not available yet")

            @frame.setter
            def frame(self, value):
                pass

        browser = Browser([NoFrame(URL)])
        self.load(browser)
        self.assertEqual(browser.routes[0].done, "abort")

    def test_the_gate_leaves_quad9_to_the_proxy(self):
        ask = self.patch(blocklist, "quad9_blocks", mock.Mock())
        self.load(Browser([Request(URL)]))
        ask.assert_not_called()

    def test_a_private_address_is_never_sent_to_quad9(self):
        async def inside(host, port):
            return ["10.0.0.7"]

        ask = self.patch(blocklist, "quad9_blocks", mock.Mock())
        with self.assertRaises(safefetch.Refused):
            asyncio.run(egress.Egress(1000, resolve=inside)._open(
                "wiki.company.net", 443))
        ask.assert_not_called()

    def test_error_notices_carry_no_address(self):
        reason = pagebrowser._reason(Exception(
            "net::ERR_ABORTED at https://u:pw@a.example/x?token=abc#d"))
        self.assertEqual(reason, "net::ERR_ABORTED at (address)")


class SurrogateTest(OfflineTest):
    def test_strings_are_always_encodable(self):
        value = clean({f"k{HALF}": [f"a{HALF}b", "\ud83d\ude00", 3, None]})
        json.dumps(value, ensure_ascii=False).encode()
        self.assertEqual(value["k\ufffd"][1], "\U0001f600")
        render.dumps({"a": HALF}).encode()

    def test_a_page_with_half_a_pair_can_be_answered_and_logged(self):
        markup = ('<title>Shop</title><script type="application/ld+json">'
                  '{"@type":"Product","name":"Widget \\ud800",'
                  '"offers":{"price":"5.00","priceCurrency":"USD"}}</script>')
        page = readpage._parse(URL, "plain", "", markup,
                               time.monotonic() + 8)
        self.assertEqual(page.products[0]["name"], "Widget \ufffd")
        self.patch(readpage, "_load", lambda url, question: page)
        server._read_page(URL, f"price {HALF}", 800).encode()
        request_log.log_path().read_bytes().decode()
        self.assertNotIn("\\ud800", request_log.log_path().read_text())

    def test_a_charset_that_decodes_to_half_a_pair(self):
        safefetch._decode(b"+2AA-", "utf-7").encode()


def robots(text, truncated=False):
    return safefetch.Page(200, text, "https://a.example/robots.txt",
                          "text/plain", truncated)


class RobotsSizeTest(unittest.TestCase):
    def check(self, text, path="/x", **kwargs):
        with mock.patch.object(safefetch, "fetch",
                               return_value=robots(text, **kwargs)):
            return scrape.robots_check(f"https://a.example{path}",
                                       time.monotonic() + 5)

    def test_too_large_counts_as_unread(self):
        for text in ("a" * (scrape.MAX_ROBOTS_CHARS + 1),
                     "Disallow: /a\n" * (scrape.MAX_ROBOTS_LINES + 1)):
            with self.assertRaises(scrape.RobotsUnreadable):
                self.check(text)
        with self.assertRaises(scrape.RobotsUnreadable):
            self.check("User-agent: *\n", truncated=True)

    def test_the_worst_that_fits_is_quick(self):
        groups = "User-agent: *\nDisallow: /a\n" * 4900
        agents = "User-agent: *\n" * 5000 + "Disallow: /a\n" * 4900
        started = time.monotonic()
        for text in (groups, agents):
            self.assertFalse(self.check(text, "/a"))
        self.assertLess(time.monotonic() - started, 5)

    def test_rules_mean_what_they_meant(self):
        text = ("User-agent: thrifty-search\nUser-agent: thrifty-search\n"
                "# note\nUser-agent: other\nDisallow: /private\n\n"
                "User-agent: *\nDisallow: /\n")
        plain = RobotFileParser()
        plain.parse(text.splitlines())
        for path in ("/x", "/private/y"):
            self.assertEqual(self.check(text, path), plain.can_fetch(
                scrape.ROBOTS_AGENT, f"https://a.example{path}"))


class HostNameTest(OfflineTest):
    def setUp(self):
        super().setUp()
        os.environ["THRIFTY_SEARCH_QUAD9"] = "1"
        self.patch(blocklist, "_paused_until", 0.0)
        self.patch(blocklist, "_answers", {})

    def test_an_unaskable_name_pauses_nothing(self):
        ask = self.patch(blocklist, "_ask", mock.Mock(return_value=True))
        for host in ("a" * 64 + ".com", "x..com", "a." * 130 + "com"):
            self.assertFalse(blocklist.quad9_blocks(host))
        ask.assert_not_called()
        self.assertTrue(blocklist.quad9_blocks("bad.site.net"))

    def test_only_http_errors_pause(self):
        self.patch(blocklist, "_ask", mock.Mock(
            side_effect=[ValueError(), True, httpx.ConnectTimeout("t")]))
        self.assertFalse(blocklist.quad9_blocks("a.site.net"))
        self.assertTrue(blocklist.quad9_blocks("b.site.net"))
        self.assertEqual(blocklist._paused_until, 0.0)
        self.assertFalse(blocklist.quad9_blocks("c.site.net"))
        self.assertGreater(blocklist._paused_until, 0.0)

    def test_addresses_have_one_spelling(self):
        for written in ("2130706433", "0x7f.1", "017700000001", "127.1",
                        "[::ffff:127.0.0.1]", "[::ffff:7f00:1]"):
            self.assertEqual(blocklist.normalise(written), "127.0.0.1")
        self.assertEqual(blocklist.normalise("[2001:DB8:0:0::1]"),
                         "2001:db8::1")
        for name in ("1.2.3.4.5", "09.example.com", "999.999.999.999"):
            self.assertEqual(blocklist.normalise(name), name)


class RedactTest(unittest.TestCase):
    def test_fragments_and_more_names(self):
        for url in ("https://a.example/#access_token=hunter2",
                    "https://a.example/#hunter2",
                    "https://a.example/?otp=hunter2",
                    "https://a.example/?authkey=hunter2",
                    "https://a.example/?accessKey=hunter2",
                    "https://a.example/?nonce=hunter2",
                    "https://a.example/p;jsessionid=hunter2"):
            self.assertNotIn("hunter2", safefetch.redact(url), url)
        for url in ("https://a.example/?monkey=1&keyboard=2&pinned=3",
                    "https://a.example/s?q=x"):
            self.assertEqual(safefetch.redact(url), url)


class TrickledListTest(unittest.TestCase):
    def test_the_deadline_is_reached(self):
        def trickle(connection, request):
            connection.sendall(b"HTTP/1.1 200 OK\r\n"
                               b"Content-Length: 100000\r\n\r\n")
            while True:
                connection.sendall(b"a.example\n")
                time.sleep(0.05)

        listing = Server(trickle)
        self.addCleanup(listing.socket.close)
        started = time.monotonic()
        with mock.patch.object(blocklist, "DOWNLOAD_S", 0.5), \
                mock.patch.dict(os.environ, {"NO_PROXY": "*"}), \
                self.assertRaisesRegex(ValueError, "too long"):
            blocklist._download(f"http://127.0.0.1:{listing.port}/", "")
        self.assertLess(time.monotonic() - started, 5)

class DamagedRecordTest(OfflineTest):
    def test_it_is_started_over(self):
        folder = blocklist.directory()
        folder.mkdir(parents=True, exist_ok=True)
        download = self.patch(blocklist, "_download",
                              mock.Mock(return_value=None))
        for damaged in ('{"phishing": {"tried": "yesterday", "count": "x", '
                        '"etag": "a\\nb"}}', "[1]", "[" * 100_000):
            (folder / "meta.json").write_text(damaged)
            download.reset_mock()
            blocklist.refresh(now=1e9)
            self.assertEqual(download.call_args.args[1], "")
            json.loads((folder / "meta.json").read_text())


class SafetyConfigTest(OfflineTest):
    def test_the_table_is_not_reported_as_ignored(self):
        path = self.tmp / "config.toml"
        path.write_text("[safety]\nquad9 = false\n")
        os.environ["THRIFTY_SEARCH_CONFIG"] = str(path)
        config.reset_cache()
        with mock.patch.object(config, "_warn") as warn:
            self.assertFalse(config.load_config()["safety"]["quad9"])
        warn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
