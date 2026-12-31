"""Blocklists and Quad9, with a fake list and fake answers."""
import asyncio
import json
import os
import struct
import time
import unittest
from unittest import mock

import httpx
from offline_support import OfflineTest

from thrifty_search import blocklist
from thrifty_search import config as C
from thrifty_search import egress
from thrifty_search import localdata
from thrifty_search import readpage
from thrifty_search import safefetch
from thrifty_search import server

BAD = "bad.phish-site.net"


def reply(rcode, authority, recursion):
    flags = 0x8100 | (0x80 if recursion else 0) | rcode
    return struct.pack("!6H", 0, flags, 1, 0, authority, 0)


class Base(OfflineTest):
    def setUp(self):
        super().setUp()
        blocklist._loaded.clear()
        blocklist._answers.clear()
        blocklist._paused_until = 0.0

    def fake_list(self, *hosts, name="phishing"):
        folder = blocklist.directory()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.txt").write_text("\n".join(hosts) + "\n")


class ListTest(Base):

    def test_exact_hosts_only_and_shared_hosts_never(self):
        self.fake_list(BAD, "sites.google.com", "github.com")
        for host in (BAD, f"WWW.{BAD}.".upper()):
            self.assertIn("Phishing.Database", blocklist.listed(host))
        for host in ("phish-site.net", f"other.{BAD}", "sites.google.com",
                     "github.com", ""):
            self.assertEqual(blocklist.listed(host), "", host)

    def test_a_host_the_user_allows(self):
        self.fake_list(BAD)
        config = self.tmp / "c.toml"
        config.write_text(f'[safety]\nallow = ["www.{BAD}"]\n')
        os.environ["THRIFTY_SEARCH_CONFIG"] = str(config)
        C.reset_cache()
        self.assertEqual(blocklist.listed(BAD), "")

    def test_switched_off(self):
        self.fake_list(BAD)
        os.environ["THRIFTY_SEARCH_BLOCKLISTS"] = "0"
        self.assertEqual(blocklist.listed(BAD), "")
        self.assertIsNone(blocklist.start())

    def test_read_page_and_fallback_fetch_refuse_before_any_lookup(self):
        self.fake_list(BAD)
        out = readpage.read(f"https://{BAD}/login")
        self.assertEqual(out["status"], "blocked")
        self.assertIn(f"{BAD} is listed as dangerous by the Phishing",
                      out["notice"])
        # OfflineTest fails any lookup, so none was made
        with self.assertRaises(safefetch.Blocked):
            safefetch.fetch(f"https://{BAD}/", {}, 1)

    def test_a_redirect_to_a_listed_host_is_refused(self):
        self.fake_list(BAD)
        self.patch(safefetch, "check_url", mock.Mock(return_value=["1.1.1.1"]))
        asked = []

        def serve(url, *args):
            asked.append(url)
            return f"https://{BAD}/x"

        self.patch(safefetch, "_run", serve)
        with self.assertRaises(safefetch.Blocked):
            safefetch.fetch("https://good.site.net/", {}, 1)
        self.assertEqual(asked, ["https://good.site.net/"])

    def test_a_cached_page_is_refused_once_listed(self):
        self.patch(readpage, "_load", mock.Mock(return_value=readpage.Page(
            "ok", f"https://{BAD}/", text="x" * 100)))
        self.assertEqual(readpage.read(f"https://{BAD}/")["status"], "ok")
        self.fake_list(BAD)
        out = readpage.read(f"https://{BAD}/")
        self.assertEqual(out["status"], "blocked")
        self.assertNotIn("text", out)

    def test_browser_requests_go_through_the_same_check(self):
        self.fake_list(BAD)
        proxy = egress.Egress(1000, resolve=mock.AsyncMock())
        with self.assertRaisesRegex(safefetch.Refused, "dangerous"):
            asyncio.run(proxy._open(BAD, 443))
        self.assertIn(BAD, proxy.dangerous)
        proxy._resolve.assert_not_called()

    def test_search_results_lose_listed_hosts(self):
        self.fake_list(BAD)
        records = [{"url": f"https://{BAD}/a"}, {"url": "https://ok.net/"}]
        kept, note = server._without_listed(records)
        self.assertEqual(kept, records[1:])
        self.assertIn(BAD, note)


class RefreshTest(Base):
    def serve(self, status=200, body="", headers=None):
        self.requests = []

        def stream(method, url, **kwargs):
            self.requests.append((url, kwargs["headers"]))
            response = httpx.Response(
                status, headers=headers or {},
                stream=httpx.ByteStream(body.encode()),
                request=httpx.Request(method, url))
            context = mock.MagicMock()
            context.__enter__.return_value = response
            return context

        self.patch(httpx, "stream", stream)

    def listing(self, count):
        return "# c\n" + "".join(f"h{i}.bad.net\n" for i in range(count))

    def test_a_good_download_is_kept_and_not_fetched_again_today(self):
        self.serve(body=self.listing(20_000), headers={"etag": "v1"})
        blocklist.refresh(now=1e9)
        self.assertTrue(blocklist.listed("h5.bad.net"))
        blocklist.refresh(now=1e9 + 3600)
        self.assertEqual(len(self.requests), 1)
        self.serve(status=304)
        blocklist.refresh(now=1e9 + 2 * 86400)
        self.assertEqual(self.requests[0][1]["If-None-Match"], "v1")
        self.assertTrue(blocklist.listed("h5.bad.net"))

    def test_bad_downloads_keep_the_last_good_copy(self):
        self.serve(body=self.listing(20_000))
        blocklist.refresh(now=1e9)
        for day, kwargs in enumerate((
                {"status": 500}, {"body": "<html>error</html>\n" * 20_000},
                {"body": self.listing(5)}, {"body": self.listing(10_000 - 1)},
                {"body": "x", "headers": {"content-encoding": "br"}}), 1):
            self.serve(**kwargs)
            blocklist.refresh(now=1e9 + day * 2 * 86400)
            self.assertTrue(blocklist.listed("h19999.bad.net"), kwargs)

    def test_size_is_capped(self):
        self.patch(blocklist, "MAX_DOWNLOAD_BYTES", 1000)
        self.serve(body=self.listing(20_000))
        blocklist.refresh(now=1e9)
        self.assertEqual(blocklist.listed("h5.bad.net"), "")

    def test_urlhaus_needs_a_key_which_is_never_logged(self):
        self.serve(status=401)
        blocklist.refresh(now=1e9)
        self.assertFalse(any("urlhaus" in u for u, _ in self.requests))
        os.environ["URLHAUS_AUTH_KEY"] = "k" * 32
        lines = self.capture_logs()
        row = ('"1","2026-12-30","http://evil.mal.net/x.exe","online",'
               '"","malware_download","","u","r"\n')
        self.serve(body="# c\n" + row + row.replace("online", "offline")
                   .replace("evil", "gone"))
        blocklist.refresh(now=2e9)
        self.assertIn("URLhaus", blocklist.listed("evil.mal.net"))
        self.assertEqual(blocklist.listed("gone.mal.net"), "")
        self.assertNotIn("k" * 32, "\n".join(lines))
        self.assertNotIn("k" * 32, safefetch.redact(
            f"https://urlhaus-api.abuse.ch/v2/files/exports/{'k' * 32}/r.csv"))

    def test_uninstall_finds_the_lists(self):
        self.serve(body=self.listing(20_000))
        blocklist.refresh(now=1e9)
        files, _ = localdata.find(os.environ)
        self.assertEqual({f.name for f in files}, {"phishing.txt", "meta.json"})
        localdata.delete(files)
        self.assertFalse(blocklist.directory().exists())


class Quad9Test(Base):
    def setUp(self):
        super().setUp()
        os.environ["THRIFTY_SEARCH_QUAD9"] = "1"

    def test_a_block_is_told_from_a_missing_name(self):
        self.assertTrue(blocklist._is_block(reply(3, 0, False)))
        self.assertFalse(blocklist._is_block(reply(3, 1, True)))
        self.assertFalse(blocklist._is_block(reply(0, 0, True)))
        self.assertFalse(blocklist._is_block(reply(2, 0, True)))  # SERVFAIL

    def test_only_the_name_is_sent_and_answers_are_cached(self):
        client = mock.Mock()
        client.post.return_value = httpx.Response(
            200, content=reply(3, 0, False),
            request=httpx.Request("POST", blocklist.QUAD9_URL))
        self.patch(blocklist, "_client", client)
        out = readpage.read("https://bad.phish-site.net/p?q=secret")
        self.assertEqual(out["status"], "error")  # no lookup in tests
        self.assertTrue(blocklist.quad9_blocks(BAD))
        self.assertTrue(blocklist.quad9_blocks(BAD))
        self.assertEqual(client.post.call_count, 1)
        sent = client.post.call_args.kwargs["content"]
        self.assertIn(b"\x03bad\x0aphish-site\x03net\x00", sent)
        self.assertNotIn(b"secret", sent)

    def test_internal_names_and_shared_hosts_are_not_sent(self):
        ask = self.patch(blocklist, "_ask", mock.Mock())
        for host in ("intranet", "nas.local", "db.corp", "10.0.0.1", "::1",
                     "github.com"):
            self.assertFalse(blocklist.quad9_blocks(host))
        ask.assert_not_called()

    def test_unreachable_fails_open_and_stops_asking(self):
        ask = self.patch(blocklist, "_ask", mock.Mock(
            side_effect=httpx.ConnectTimeout("slow")))
        started = time.monotonic()
        for name in ("a.site.net", "b.site.net", "c.site.net"):
            self.assertFalse(blocklist.quad9_blocks(name))
        self.assertEqual(ask.call_count, 1)
        self.assertLess(time.monotonic() - started, 1)


if __name__ == "__main__":
    unittest.main()
