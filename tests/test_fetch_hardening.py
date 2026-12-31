"""Hostile servers and markup, against real sockets on 127.0.0.1.

Loopback is refused by the code under test, so the address rule is switched
off where a test needs to reach its own server.
"""
import asyncio
import gzip
import json
import os
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from thrifty_search import egress
from thrifty_search import localdata
from thrifty_search import pagebrowser
from thrifty_search import pagecontent
from thrifty_search import readpage
from thrifty_search import safefetch


class Server:
    """Answers every connection with `reply(connection, request)`."""

    def __init__(self, reply):
        self.reply, self.requests = reply, []
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(8)
        self.port = self.socket.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(connection,),
                             daemon=True).start()

    def serve(self, connection):
        with connection:
            try:
                request = connection.recv(65536)
                self.requests.append(request)
                self.reply(connection, request)
            except OSError:
                pass  # the client gave up


def answer(body, *headers):
    def reply(connection, request):
        head = ["HTTP/1.1 200 OK", f"Content-Length: {len(body)}",
                "Connection: close", *headers, "", ""]
        connection.sendall("\r\n".join(head).encode() + body)
    return reply


def trickle(first):
    def reply(connection, request):
        connection.sendall(first)
        for _ in range(100):
            time.sleep(0.2)
            connection.sendall(b"a")
    return reply


class LocalTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*",
                                           "THRIFTY_SEARCH_QUAD9": "0"})
        env.start()
        self.addCleanup(env.stop)

    def serve(self, reply):
        server = Server(reply)
        self.addCleanup(server.socket.close)
        return server

    def allow_loopback(self):
        patcher = mock.patch.object(safefetch, "_is_public", lambda ip: True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, server, **kwargs):
        return safefetch.fetch(f"http://127.0.0.1:{server.port}/", {}, 2,
                               **kwargs)


class CompressionTest(LocalTest):
    def test_a_bomb_is_cut_at_the_size_limit(self):
        self.allow_loopback()
        bomb = gzip.compress(b"0" * 50_000_000)
        page = self.get(self.serve(answer(bomb, "Content-Encoding: gzip")))
        self.assertEqual(len(page.text), safefetch.MAX_BYTES)
        self.assertTrue(page.truncated)

    def test_nested_or_unknown_encodings_are_refused(self):
        self.allow_loopback()
        for encoding in ("gzip, gzip", "br", "zstd"):
            server = self.serve(answer(b"x", f"Content-Encoding: {encoding}"))
            with self.assertRaisesRegex(safefetch.Refused, "encoding"):
                self.get(server)

    def test_ordinary_compression_works(self):
        self.allow_loopback()
        server = self.serve(answer(gzip.compress(b"hello"),
                                   "Content-Encoding: gzip"))
        self.assertEqual(self.get(server).text, "hello")


class DeadlineTest(LocalTest):
    def check(self, first):
        self.allow_loopback()
        server = self.serve(trickle(first))
        started = time.monotonic()
        try:
            page = self.get(server, expires=started + 1.0)
            self.assertTrue(page.truncated)
        except safefetch.Refused as e:
            self.assertIn("out of time", str(e))
        self.assertLess(time.monotonic() - started, 3.0)

    def test_trickled_headers(self):
        self.check(b"HTTP/1.1 200 OK\r\nX-Slow: ")

    def test_trickled_body(self):
        self.check(b"HTTP/1.1 200 OK\r\n\r\n")

    def test_it_holds_inside_a_running_loop(self):
        async def run():
            self.check(b"HTTP/1.1 200 OK\r\n")

        asyncio.run(run())

    def test_without_a_deadline_there_is_still_one(self):
        self.allow_loopback()
        server = self.serve(trickle(b"HTTP/1.1 200 OK\r\nX-Slow: "))
        started = time.monotonic()
        with self.assertRaises(safefetch.Refused):
            safefetch.fetch(f"http://127.0.0.1:{server.port}/", {}, 0.5)
        self.assertLess(time.monotonic() - started, 4.0)


class PinnedAddressTest(LocalTest):
    def test_connects_to_the_checked_address_with_the_name_as_host(self):
        self.allow_loopback()
        server = self.serve(answer(b"ok"))
        real = socket.getaddrinfo
        lookups = []

        def resolve(host, port, *args, **kwargs):
            if host.endswith(".test"):  # a second lookup would differ
                lookups.append(host)
                address = "127.0.0.1" if len(lookups) == 1 else "10.9.9.9"
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                         (address, port))]
            return real(host, port, *args, **kwargs)

        with mock.patch.object(socket, "getaddrinfo", resolve):
            page = safefetch.fetch(f"http://faß.test:{server.port}/", {}, 2)
        self.assertEqual(page.text, "ok")
        # one lookup, of the name as the HTTP client spells it (IDNA 2008)
        self.assertEqual(lookups, ["xn--fa-hia.test"])
        self.assertIn(f"Host: xn--fa-hia.test:{server.port}".encode(),
                      server.requests[0])

    def test_addresses_that_lead_somewhere_private(self):
        for address in ("64:ff9b::7f00:1", "::7f00:1", "::ffff:0:127.0.0.1",
                        "fec0::1", "168.63.129.16", "2002:7f00:1::1",
                        "127.0.0.1", "::ffff:10.0.0.1"):
            self.assertFalse(safefetch._is_public(address), address)
        self.assertTrue(safefetch._is_public("93.184.216.34"))


class HostileMarkupTest(unittest.TestCase):
    def test_many_amounts_in_one_element_are_quick(self):
        for markup in ("$<br>" * 20_000, "<b>$</b>" * 20_000,
                       "<div>" * 500 + "<a href=x>Name of it</a> $5 " * 2000,
                       "<title" * 20_000):
            started = time.monotonic()
            pagecontent.products(f"<div>{markup}</div>")
            readpage._title(markup)
            self.assertLess(time.monotonic() - started, 5.0, markup[:20])

    def test_parsing_is_killed_at_its_deadline(self):
        with mock.patch.object(readpage, "MIN_PARSE_S", 0.01), \
                mock.patch.object(readpage, "MAX_PARSE_S", 0.01):
            page = readpage._parse("u", "plain", "", "<p>x</p>",
                                   time.monotonic())
        self.assertEqual(page.status, "error")
        self.assertIn("too long", page.notice)


class SecretTest(unittest.TestCase):
    def test_secret_looking_values_are_hidden(self):
        url = ("https://u:pw@a.example/f?q=shoes&keyword=x&access_token=abc"
               "&X-Amz-Signature=def&api_key=ghi#frag")
        hidden = safefetch.redact(url)
        for secret in ("pw@", "abc", "def", "ghi", "frag"):
            self.assertNotIn(secret, hidden)
        self.assertIn("q=shoes&keyword=x", hidden)
        plain = "https://a.example/s?k=dyson+v11"
        self.assertEqual(safefetch.redact(plain), plain)


class ProxyTest(unittest.TestCase):
    def serve(self, request):
        class Writer:
            data = b""

            def write(self, data):
                self.data += data

            async def drain(self):
                pass

            def close(self):
                pass

        async def resolve(host, port):
            return ["127.0.0.1"]

        async def run():
            proxy = egress.Egress(1000, resolve, credentials=("u", "p"))
            reader = asyncio.StreamReader()
            reader.feed_data(request)
            reader.feed_eof()
            writer = Writer()
            await proxy.handle(reader, writer)
            return writer.data

        return asyncio.run(run())

    def test_only_the_browser_with_the_password_is_served(self):
        head = b"CONNECT a.example:443 HTTP/1.1\r\n"
        self.assertIn(b" 407 ", self.serve(head + b"\r\n"))
        self.assertIn(b" 407 ", self.serve(
            head + b"Proxy-Authorization: Basic eDp5\r\n\r\n"))
        self.assertIn(b" 403 ", self.serve(  # past the password check
            head + b"Proxy-Authorization: Basic dTpw\r\n\r\n"))

    def test_uploads_are_capped(self):
        class Sink:
            data = b""

            def write(self, data):
                self.data += data

            async def drain(self):
                pass

        async def run():
            proxy = egress.Egress(10)
            source = asyncio.StreamReader()
            source.feed_data(b"x" * (egress.MAX_UPLOAD_BYTES + 100_000))
            source.feed_eof()
            sink = Sink()
            await proxy._pump(source, sink)
            return len(sink.data)

        self.assertLessEqual(asyncio.run(run()), egress.MAX_UPLOAD_BYTES)


class BrowserLimitTest(unittest.TestCase):
    def test_a_browser_over_its_memory_is_stopped(self):
        async def run():
            with mock.patch.object(pagebrowser, "browser_mb",
                                   lambda marker: 10_000):
                await pagebrowser._watched(asyncio.sleep(30), "m")

        with self.assertRaisesRegex(pagebrowser.RenderError, "memory"):
            asyncio.run(run())

    def test_memory_is_counted_for_the_marked_process_and_children(self):
        listing = ("1 0 9 init\n10 1 2048 shell --mark\n"
                   "11 10 1024 renderer\n12 1 4096 other\n")
        with mock.patch.object(pagebrowser.subprocess, "run",
                               return_value=mock.Mock(stdout=listing)):
            self.assertEqual(pagebrowser.browser_mb("--mark"), 3.0)


class BrowserDirTest(unittest.TestCase):
    def test_a_relative_data_home_is_ignored(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "relative"}):
            self.assertTrue(localdata.browsers_dir().is_absolute())

    def test_only_a_plausible_recorded_directory_is_used(self):
        good = "/x/thrifty-search/browsers"
        self.assertEqual(localdata.recorded_browsers_dir(good), Path(good))
        for bad in ("/", "/home/me", "thrifty-search/browsers", 3):
            self.assertEqual(localdata.recorded_browsers_dir(bad),
                             localdata.browsers_dir())


if __name__ == "__main__":
    unittest.main()
