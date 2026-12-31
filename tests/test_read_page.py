"""read_page with a fake fetch, fake browser and fake sockets."""
import asyncio
import json
import sys
import time
import unittest
import urllib.request
from unittest import mock

from offline_support import OfflineTest

from thrifty_search import egress
from thrifty_search import pagebrowser
from thrifty_search import pagecontent
from thrifty_search import readpage
from thrifty_search import render
from thrifty_search import safefetch
from thrifty_search import scrape
from thrifty_search import server

URL = "https://shop.example/s/vacuum"

LISTING = """<html><head><title>Vacuums</title></head><body>
<nav><a href="/x">Deals under $10 every day</a></nav>
<ul>
 <li><a href="/v11"><h3>Dyson V11 Cordless Vacuum</h3></a>
     <span>$399.99</span> <span>reg <s>$569.99</s></span></li>
 <li><a href="/p" title="Dyson V8 Origin Stick Vacuum">Dyson V8 ...</a>
     <div class="price">$<span>299</span>.99</div>
     <div class="list-price">$349.99</div></li>
 <li><a href="/s"><h3>Shark Stratos Cordless</h3></a>
     <p>Save $100</p><p>$249.00</p><p>$21/mo</p></li>
</ul></body></html>"""

SHELL = "<html><head><title>Shop</title><script></script></head><body></body>"


def page(text, status=200, url=URL, content_type="text/html"):
    return safefetch.Page(status, text, url, content_type)


def rendered(html, **kwargs):
    return pagebrowser.Rendered(URL, kwargs.pop("status", 200), "Shop", html,
                                **kwargs)


class ReadPageTest(OfflineTest):
    def setUp(self):
        super().setUp()
        self.fetch = self.patch(safefetch, "fetch",
                                mock.Mock(return_value=page(LISTING)))
        self.render = self.patch(pagebrowser, "render", mock.Mock(
            return_value=rendered(LISTING)))

    def test_plain_listing_needs_no_browser(self):
        out = readpage.read(URL, "dyson v11 price")
        self.assertEqual((out["status"], out["via"]), ("ok", "plain"))
        self.assertEqual(out["products"][0], {
            "name": "Dyson V11 Cordless Vacuum", "price": "$399.99",
            "was_price": "$569.99"})
        self.assertIn("untrusted", out["content_is"])
        self.render.assert_not_called()

    def test_empty_shell_is_rendered(self):
        self.fetch.return_value = page(SHELL)
        out = readpage.read(URL)
        self.assertEqual((out["status"], out["via"]), ("ok", "browser"))
        self.assertEqual(len(out["products"]), 3)

    def test_a_refusal_is_not_worked_around(self):
        for status in (401, 403, 429):
            self.fetch.return_value = page(SHELL, status)
            self.assertEqual(readpage.read(URL)["status"], "blocked")
        self.fetch.return_value = page(
            "<script></script><body>Please verify you are human</body>")
        self.assertEqual(readpage.read(URL)["status"], "blocked")
        self.render.assert_not_called()

    def test_refused_data_requests_mean_blocked(self):
        self.fetch.return_value = page(SHELL)
        self.render.return_value = rendered(
            "<body><p>This page is currently unavailable.</p></body>",
            refused_data=(435,))
        out = readpage.read(URL, "price")
        self.assertEqual(out["status"], "blocked")
        self.assertIn("435", out["notice"])
        self.assertNotIn("text", out)

    def test_robots_and_refused_addresses(self):
        self.fetch.side_effect = safefetch.Refused("disallowed by robots.txt")
        self.assertEqual(readpage.read(URL)["status"], "disallowed")
        self.fetch.side_effect = safefetch.Refused("not a public address")
        self.assertEqual(readpage.read(URL)["status"], "error")
        for url in ("file:///etc/passwd", "shop.example", "http://[bad"):
            self.assertEqual(readpage.read(url)["status"], "error")
        self.render.assert_not_called()

    def test_without_a_browser_the_plain_page_is_given(self):
        self.fetch.return_value = page(
            "<script></script><p>Opening hours are nine to five, every day of the week.</p>")
        self.render.side_effect = pagebrowser.BrowserUnavailable(
            pagebrowser.HOW_TO_INSTALL)
        out = readpage.read(URL)
        self.assertIn("nine to five", out["text"])
        self.assertIn("./setup.sh", out["notice"])
        readpage.read(URL)
        self.assertEqual(self.fetch.call_count, 2)  # not cached

    def test_empty_page(self):
        self.fetch.return_value = page("<html><body></body></html>")
        self.assertEqual(readpage.read(URL)["status"], "empty")

    def test_cached_by_exact_address(self):
        readpage.read(URL)
        self.assertTrue(readpage.read(URL)["meta"]["cache_hit"])
        self.assertFalse(readpage.read(URL.upper())["meta"]["cache_hit"])

    def test_budget_holds_for_listings_and_prose(self):
        cards = "".join(
            f"<li><a href='/{i}'>Vacuum model number {i:03}</a><b>$1{i:02}</b></li>"
            for i in range(50))
        prose = "".join(f'<p>He said "vacuum {i}" again and again.</p>'
                        for i in range(300))
        for number, body in enumerate((f"<ul>{cards}</ul>",
                                       f"<article>{prose}</article>")):
            self.fetch.return_value = page(f"<body>{body}</body>")
            for budget in (100, 300, 800):
                out = readpage.read(f"{URL}{number}", "vacuum", budget)
                self.assertLessEqual(len(render.dumps(out)), budget * 4)
            self.assertIn("products" if number == 0 else "text", out)

    def test_tool_logs_the_reply(self):
        out = json.loads(asyncio.run(server.read_page(URL, "price")))
        entry = json.loads((self.tmp / "requests.jsonl").read_text())
        self.assertEqual(entry["tool"], "read_page")
        self.assertEqual(entry["response"], out)


class PageContentTest(unittest.TestCase):
    def test_pairs_and_amounts_that_are_not_prices(self):
        found = {p["name"]: p for p in pagecontent.products(LISTING)}
        self.assertEqual(found["Dyson V8 Origin Stick Vacuum"],
                         {"name": "Dyson V8 Origin Stick Vacuum",
                          "price": "$299.99", "was_price": "$349.99"})
        self.assertEqual(found["Shark Stratos Cordless"]["price"], "$249.00")
        self.assertNotIn("was_price", found["Shark Stratos Cordless"])

    def test_declared_product(self):
        data = {"@graph": [{"@type": "Product", "name": "Kettle 1.7 L",
                            "offers": [{"price": "24.50",
                                        "priceCurrency": "EUR"}]}]}
        markup = f'<script type="application/ld+json">{json.dumps(data)}</script>'
        self.assertEqual(pagecontent.products(markup),
                         [{"name": "Kettle 1.7 L", "price": "€24.50"}])

    def test_buttons_are_not_names(self):
        markup = "<div><a href='/p'>See Pay-as-you-go plan</a> <b>$7</b></div>"
        self.assertEqual(pagecontent.products(markup), [])


def cards(*entries, tag="li"):
    return "<ul>" + "".join(
        f"<{tag} class='card'><a href='/p{i}'>{name}</a> <span>{price}</span>"
        f"</{tag}>" for i, (name, price) in enumerate(entries)) + "</ul>"


def listed(*prices):
    names = ("Alpha Cordless Drill", "Bravo Cordless Drill",
             "Charlie Cordless Drill")
    return [p["price"] for p in pagecontent.products(
        cards(*zip(names, prices)))]


class PriceTest(unittest.TestCase):
    def test_separators_and_currencies_are_kept(self):
        for written in ("R$1.299,90", "€ 1.299,00", "29,99 €", "1\xa0299,00 €",
                        "A$45.00", "C$1,299", "HK$80", "₹1,29,999", "£84"):
            expected = written.replace("€ 1", "€1")
            self.assertEqual(listed(written, written, written),
                             [expected] * 3, written)

    def test_no_trailing_punctuation(self):
        self.assertEqual(listed("£84,", "$5.", "€7,-"), ["£84", "$5", "€7"])

    def test_amounts_that_are_not_prices(self):
        for written in ("$2.5 million", "$1.4 trillion", "$2.5", "$3M",
                        "up to $500", "$100 bonus", "$50 off", "$9/mo",
                        "Win $1,000", "€1.5 Mio", "$200 guarantee"):
            self.assertEqual(listed(written, written, written), [], written)

    def test_stated_currency(self):
        def stated(amount, currency):
            data = {"@type": "Product", "name": "Kettle",
                    "offers": {"price": amount, "priceCurrency": currency}}
            markup = ('<script type="application/ld+json">'
                      f"{json.dumps(data)}</script>")
            return [p["price"] for p in pagecontent.products(markup)]

        self.assertEqual(stated("1299.90", "BRL"), ["R$1299.90"])
        self.assertEqual(stated(20, "CHF"), ["CHF 20"])
        self.assertEqual(stated(20, None), ["20"])
        self.assertEqual(stated("call us", "USD"), [])


class JunkTest(unittest.TestCase):
    def test_one_amount_beside_a_heading_is_not_a_product(self):
        self.assertEqual(pagecontent.products(
            "<div><h2><a href='/a'>The internet we were promised</a></h2>"
            "<b>$2.75</b></div>"), [])

    def test_a_single_product_stated_in_microdata_is_one(self):
        markup = ('<div itemscope itemtype="https://schema.org/Product">'
                  '<h1 itemprop="name">Kettle &amp; Lid</h1>'
                  '<meta itemprop="price" content="24.50">'
                  '<meta itemprop="priceCurrency" content="GBP"></div>')
        self.assertEqual(pagecontent.products(markup),
                         [{"name": "Kettle & Lid", "price": "£24.50"}])

    def test_promotions_addresses_and_image_alts_are_not_names(self):
        for name in ("Get 50% off today", "https://example.com/terms",
                     "Is there a minimum spend?", "110 comments",
                     "<img alt='Decorative coin picture' src=x>"):
            entries = [(f"{name}", "$7")] * 3
            self.assertEqual(pagecontent.products(cards(*entries)), [], name)
        banner = cards(("Alpha Drill", "$1"), ("Bravo Drill", "$2"),
                       ("Charlie Drill", "$3"))
        self.assertEqual(pagecontent.products(
            f"<div class='promo-banner'>{banner}</div>"), [])

    def test_split_cents_are_never_run_together(self):
        entries = [(f"Alpha Drill {i}", "<i>$</i><b>398</b><sup>00</sup>")
                   for i in range(3)]
        self.assertEqual(pagecontent.products(cards(*entries)), [])

    def test_names_labelled_as_product_titles(self):
        markup = "".join(
            f"<li><a href='/{i}'><img></a><div data-id='product-title'>"
            f"Cable Knit Pullover {i}</div><b>$1{i}</b></li>"
            for i in range(3))
        self.assertEqual(len(pagecontent.products(f"<ul>{markup}</ul>")), 3)

    def test_names_are_decoded_and_stripped(self):
        markup = cards(*[(f"&lt;strong&gt;Hanging Egg Chair {i}&lt;/strong&gt;",
                          "£84") for i in range(3)])
        self.assertEqual(pagecontent.products(markup)[0]["name"],
                         "Hanging Egg Chair 0")


BOT_CHECKS = (
    "Request unsuccessful. Incapsula incident ID: 9700",
    "<title>Client Challenge</title><p>A required part failed.</p>",
    "<p>Please drag the slider to verify</p>",
    "<p>Click the button below to continue shopping</p>",
    "<p>We have detected unusual traffic from your network.</p>",
    "<iframe src='/_Incapsula_Resource?x=1'></iframe>")
PLACEHOLDERS = (
    "<p>You need to enable JavaScript to run this application.</p>",
    "<p>Please update your browser to continue using this site.</p>",
    "<h1>Page Unavailable</h1><p>Sorry, please come back later today.</p>")


class ShellTest(OfflineTest):
    def setUp(self):
        super().setUp()
        self.fetch = self.patch(safefetch, "fetch", mock.Mock())
        self.render = self.patch(pagebrowser, "render", mock.Mock())

    def test_bot_checks_go_no_further(self):
        for body in BOT_CHECKS:
            self.fetch.return_value = page(f"<script></script>{body}")
            self.assertEqual(readpage.read(URL)["status"], "blocked", body)
        self.render.assert_not_called()

    def test_placeholders_are_rendered_and_never_cached_as_read(self):
        for body in PLACEHOLDERS:
            self.fetch.return_value = page(f"<script></script>{body}")
            self.render.return_value = rendered(body)
            out = readpage.read(URL)
            self.assertEqual(out["status"], "empty", body)
            self.assertNotIn("text", out)
        self.assertEqual(self.render.call_count, len(PLACEHOLDERS))
        self.assertEqual(list(self.tmp.glob("page_*")), [])

    def test_refusal_statuses(self):
        for status in (202, 402, 406, 412, 498):
            self.fetch.return_value = page(SHELL, status)
            self.assertEqual(readpage.read(URL)["status"], "blocked", status)
        self.render.assert_not_called()

    def test_consent_text_is_dropped(self):
        self.fetch.return_value = page(
            "<div id='onetrust-banner'><p>We use cookies to improve.</p></div>"
            "<article><p>The museum opens at nine every single day.</p>"
            "<p>Tickets are sold at the north door until four.</p></article>")
        text = readpage.read(URL)["text"]
        self.assertIn("museum", text)
        self.assertNotIn("cookies", text)

    def test_a_cut_page_says_so(self):
        self.fetch.return_value = safefetch.Page(
            200, LISTING, URL, "text/html", truncated=True)
        self.assertIn("Cut at the size limit", readpage.read(URL)["notice"])

    def test_no_double_period(self):
        self.fetch.return_value = page(SHELL)
        self.render.side_effect = pagebrowser.RenderError(
            "Timeout 12500ms exceeded.")
        self.assertNotIn("..", readpage.read(URL)["notice"])


class RobotsTest(OfflineTest):
    def serve(self, robots):
        def fetch(url, headers, timeout, allowed=None, expires=None):
            if url.endswith("robots.txt"):
                if isinstance(robots, Exception):
                    raise robots
                return robots
            if allowed is not None and not allowed(url):
                raise safefetch.Refused("disallowed by robots.txt")
            return page("<p>fine</p>")

        self.patch(safefetch, "fetch", fetch)

    def test_unreadable_rules_are_an_error_not_a_disallow(self):
        for robots in (page("", 503), OSError("tls")):
            self.serve(robots)
            out = readpage.read(URL)
            self.assertEqual(out["status"], "error")
            self.assertIn("robots.txt could not be read", out["notice"])
            self.assertFalse(scrape.robots_allows(URL, time.monotonic() + 1))

    def test_real_disallow(self):
        self.serve(page("User-agent: *\nDisallow: /"))
        self.assertEqual(readpage.read(URL)["status"], "disallowed")


def devtools(*answers):
    """A tab whose isolated-world evaluations give `answers` in turn."""
    tab, session = mock.Mock(), mock.AsyncMock()
    tab.wait_for_timeout = mock.AsyncMock()
    tab.context.new_cdp_session = mock.AsyncMock(return_value=session)
    queue = list(answers)

    async def send(method, params=None):
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "f"}}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return {"result": {"value": answer}}

    session.send = send
    return tab


class SettleTest(unittest.TestCase):
    def test_navigation_while_waiting_is_survived(self):
        try:
            from playwright.async_api import Error
        except ImportError:
            self.skipTest("Playwright is not installed")
        tab = devtools(Error("context destroyed"), 4, 4)
        with mock.patch.object(pagebrowser, "QUIET_S", 0.0):
            asyncio.run(pagebrowser._settle(tab))
        tab = devtools(Error("navigating"), ["T", "<p>ok</p>"])
        self.assertEqual(asyncio.run(pagebrowser._content(tab)),
                         ("T", "<p>ok</p>"))
        tab.evaluate.assert_not_called()


class Writer:
    def __init__(self, peer="93.184.216.34"):
        self.data = bytearray()
        self.peer = peer

    def write(self, data):
        self.data += data

    async def drain(self):
        pass

    def close(self):
        pass

    def get_extra_info(self, name):
        return (self.peer, 443)


def reader(data):
    stream = asyncio.StreamReader()
    stream.feed_data(data)
    stream.feed_eof()
    return stream


class EgressTest(unittest.TestCase):
    def serve(self, request, addresses, reply=b"", limit=1000):
        self.connected, self.upstream = [], Writer()

        async def resolve(host, port):
            return addresses

        async def connect(address, port):
            self.connected.append((address, port))
            return reader(reply), self.upstream

        async def run():
            proxy = egress.Egress(limit, resolve, connect)
            client = Writer()
            await proxy.handle(reader(request), client)
            return proxy, bytes(client.data)

        return asyncio.run(run())

    def test_non_public_addresses_are_never_connected_to(self):
        for addresses in (["127.0.0.1"], ["10.1.2.3"], ["169.254.169.254"],
                          ["::1"], ["::ffff:192.168.0.1"],
                          ["93.184.216.34", "127.0.0.1"], []):
            for request in (b"CONNECT a.example:443 HTTP/1.1\r\n\r\n",
                            b"GET http://a.example/ HTTP/1.1\r\n\r\n"):
                proxy, reply = self.serve(request, addresses)
                self.assertIn(b"403", reply)
                self.assertEqual(self.connected, [])
                self.assertEqual(len(proxy.refused), 1)

    def test_other_schemes_are_refused(self):
        _, reply = self.serve(b"GET ftp://a.example/ HTTP/1.1\r\n\r\n",
                              ["93.184.216.34"])
        self.assertIn(b"403", reply)

    def test_connects_to_the_address_it_checked(self):
        self.serve(b"CONNECT a.example:8443 HTTP/1.1\r\n\r\n",
                   ["93.184.216.34"])
        self.assertEqual(self.connected, [("93.184.216.34", 8443)])

    def test_plain_http_forwards_one_request_only(self):
        request = (b"GET http://a.example/p?q=1 HTTP/1.1\r\nHost: evil\r\n"
                   b"Proxy-Connection: keep-alive\r\n\r\n"
                   b"GET http://10.0.0.1/ HTTP/1.1\r\n\r\n")
        _, reply = self.serve(request, ["93.184.216.34"],
                              b"HTTP/1.1 200 OK\r\n\r\nhello")
        sent = bytes(self.upstream.data)
        self.assertEqual(sent, b"GET /p?q=1 HTTP/1.1\r\nHost: a.example\r\n"
                               b"Connection: close\r\n\r\n")
        self.assertTrue(reply.endswith(b"hello"))

    def test_downloads_are_capped(self):
        proxy, reply = self.serve(
            b"GET http://a.example/ HTTP/1.1\r\n\r\n", ["93.184.216.34"],
            b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 5000, limit=1000)
        self.assertTrue(proxy.over_limit)
        self.assertNotIn(b"xx", reply)


class Request:
    def __init__(self, url, kind="document", frame=None, before=None):
        self.url, self.resource_type, self.frame = url, kind, frame
        self.redirected_from = before

    def is_navigation_request(self):
        return self.resource_type == "document"


class Route:
    def __init__(self, request):
        self.request, self.done = request, None

    async def abort(self):
        self.done = "abort"

    async def continue_(self):
        self.done = "continue"


class Browser:
    """Plays one navigation: `requests` go through the route handler."""

    def __init__(self, requests=(), landed=URL, via=None):
        self.requests, self.landed, self.via = requests, landed, via
        self.routes, self.options = [], {}
        self.main_frame = object()
        self.url = landed

    async def new_page(self):
        return self

    async def evaluate(self, script):
        return "HeadlessChrome" if "userAgent" in script else 900

    async def close(self):
        pass

    async def new_context(self, **options):
        self.options = options
        return self

    async def route(self, pattern, handler):
        self.gate = handler

    async def route_web_socket(self, pattern, handler):
        pass

    def on(self, event, handler):
        pass

    async def goto(self, url, **kwargs):
        for request in self.requests:
            request.frame = self.main_frame
            self.routes.append(Route(request))
            await self.gate(self.routes[-1])
        response = mock.Mock(status=200)
        response.request = Request(self.landed, before=self.via)
        return response



class PageBrowserTest(OfflineTest):
    def load(self, browser, allowed=lambda url: "private" not in url):
        self.patch(pagebrowser, "_settle", mock.AsyncMock())
        self.patch(pagebrowser, "_content",
                   mock.AsyncMock(return_value=("T", "<p>hi</p>")))
        return asyncio.run(pagebrowser._load(
            browser, URL, allowed, egress.Egress(1000)))

    def test_what_the_browser_may_request(self):
        browser = Browser([
            Request(URL), Request("https://a.example/i.png", "image"),
            Request("ftp://a.example/", "fetch"),
            Request("https://a.example/app.js", "script"),
            Request("https://shop.example/private")])
        with self.assertRaises(pagebrowser.RobotsRefused):
            self.load(browser)
        self.assertEqual([r.done for r in browser.routes],
                         ["continue", "abort", "abort", "continue", "abort"])
        self.assertFalse(browser.options["accept_downloads"])
        self.assertTrue(browser.options["user_agent"].startswith(
            "HeadlessChrome thrifty-search"))

    def test_a_server_redirect_is_checked_afterwards(self):
        browser = Browser(via=Request("https://shop.example/private/a"))
        with self.assertRaises(pagebrowser.RobotsRefused):
            self.load(browser)
        self.assertEqual(self.load(Browser()).html, "<p>hi</p>")

    def test_a_redirect_to_a_listed_host_is_reported(self):
        proxy = egress.Egress(1000)
        proxy.dangerous["bad.site.net"] = "a list"
        self.patch(pagebrowser, "_settle", mock.AsyncMock())
        self.patch(pagebrowser, "_content",
                   mock.AsyncMock(return_value=("T", "<p>hi</p>")))
        browser = Browser(via=Request("https://bad.site.net/a"))
        with self.assertRaisesRegex(pagebrowser.SiteBlocked, "bad.site.net"):
            asyncio.run(pagebrowser._load(browser, URL, lambda u: True, proxy))
        # a listed tracker elsewhere on the page does not block the page
        asyncio.run(pagebrowser._load(Browser(), URL, lambda u: True, proxy))

    def test_unavailable_behind_a_proxy_or_without_playwright(self):
        self.patch(urllib.request, "getproxies", lambda: {"https": "http://p"})
        with self.assertRaisesRegex(pagebrowser.BrowserUnavailable, "proxy"):
            pagebrowser.render(URL, lambda u: True)
        self.patch(urllib.request, "getproxies", dict)
        with mock.patch.dict(sys.modules, {"playwright.async_api": None}):
            with self.assertRaisesRegex(pagebrowser.BrowserUnavailable,
                                        "not installed"):
                pagebrowser.render(URL, lambda u: True)


if __name__ == "__main__":
    unittest.main()
