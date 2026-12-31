"""
Loading one page in headless Chromium, for pages that fill in with JavaScript.

The browser is not disguised: it keeps its HeadlessChrome user agent and adds
ours. Nothing solves or works around a bot check. Each load is a fresh browser
with no profile, cookies or downloads, and all traffic leaves through
egress.Egress.

Playwright is an optional dependency; without it, or without the browser,
render() raises BrowserUnavailable.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import signal
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

from . import blocklist
from . import egress
from . import live
from . import localdata
from .cleantext import clean

logger = logging.getLogger(__name__)

RENDER_TIMEOUT_S = 25.0
# past its timeout, how long a load may take to clean up before its browser
# is killed, and then how long the thread gets to notice
CLEANUP_S = 4.0
KILLED_S = 3.0
DETACH_S = 1.0
SETTLE_S = 10.0
QUIET_S = 2.0
MAX_DOWNLOAD_BYTES = 15_000_000
MAX_HTML_CHARS = 3_000_000
MAX_REQUESTS = 400
MAX_TITLE_CHARS = 300
MAX_BROWSER_MB = 1500
JS_HEAP_MB = 512
# 435 is what PerimeterX answers a data request it will not serve
REFUSAL_STATUSES = frozenset({403, 429, 435})
_SKIPPED_TYPES = frozenset({"image", "media", "font"})
# everything must go through the proxy: no QUIC, no direct WebRTC or DNS
_FLAGS = [
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    "--disable-gpu",
    "--disable-3d-apis",
    f"--js-flags=--max-old-space-size={JS_HEAP_MB}",
]
HOW_TO_INSTALL = ("to read pages that need JavaScript, run ./setup.sh from the "
                  "thrifty-search clone, or install the 'browser' extra and "
                  "run `thrifty-search install-browser`")


class BrowserUnavailable(Exception):
    """The page cannot be rendered on this machine; the message says why."""


class RenderError(Exception):
    """The browser ran but did not produce the page."""


class RobotsRefused(RenderError):
    """The page led somewhere robots.txt does not allow."""


class SiteBlocked(RenderError):
    """The page is, or led to, a host listed as dangerous."""


@dataclass(frozen=True)
class Rendered:
    url: str
    status: int
    title: str
    html: str
    # statuses of the site's own data requests that it refused
    refused_data: tuple[int, ...] = ()
    truncated: bool = False


def _site(url: str) -> str:
    """Roughly the registrable domain: enough to tell a site's own data
    requests from third-party trackers."""
    return ".".join((urlparse(url).hostname or "").split(".")[-2:])


def render(url: str, allowed: Callable[[str], bool],
           timeout: float | None = None) -> Rendered:
    """Load `url` and return what the page holds once it has settled.
    `allowed` is the robots.txt check for page addresses."""
    if {"http", "https", "all"} & set(urllib.request.getproxies()):
        raise BrowserUnavailable("browser reading is off while an HTTP proxy "
                                 "is configured")
    timeout = timeout or RENDER_TIMEOUT_S
    marker = f"--thrifty-render={secrets.token_hex(8)}"
    done: list[tuple[bool, object]] = []

    def work() -> None:
        try:
            done.append((True, asyncio.run(
                _bounded(url, allowed, timeout, marker))))
        except BaseException as e:
            done.append((False, e))

    # its own thread: the caller may already be running an event loop, and a
    # driver that stops answering cannot be cancelled from inside its own
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout + CLEANUP_S)
    if thread.is_alive():
        logger.warning("browser did not stop; killing it")
        kill_browser(marker)
        thread.join(KILLED_S)
    if not done:
        raise RenderError("the browser ran out of time")
    succeeded, value = done[0]
    if succeeded:
        return value
    raise value


async def _bounded(url: str, allowed: Callable[[str], bool],
                   timeout: float, marker: str) -> Rendered:
    try:
        return await asyncio.wait_for(_render(url, allowed, marker), timeout)
    except TimeoutError as e:
        raise RenderError("the browser ran out of time") from e
    except (BrowserUnavailable, RenderError):
        raise
    except Exception as e:  # the driver raises plain Exception if it dies
        logger.warning("browser failed: %s", type(e).__name__)
        raise RenderError(f"the browser failed: {_reason(e)}") from e


def _reason(error: Exception) -> str:
    lines = str(error).strip().splitlines() or ["unknown error"]
    # addresses can carry tokens, and this is shown and logged
    line = re.sub(r"\b[a-z][a-z0-9+.-]*://\S+", "(address)", lines[0],
                  flags=re.I)
    return clean(line[:200].rstrip("."))


async def _render(url: str, allowed: Callable[[str], bool],
                  marker: str) -> Rendered:
    try:
        from playwright.async_api import Error, async_playwright
    except ImportError as e:
        raise BrowserUnavailable(f"Playwright is not installed; {HOW_TO_INSTALL}"
                                 ) from e
    ours = localdata.browsers_dir()
    if ours.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(ours)

    user, password = secrets.token_urlsafe(9), secrets.token_urlsafe(18)
    async with egress.Egress(MAX_DOWNLOAD_BYTES,
                             credentials=(user, password)) as proxy:
        async with async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(
                    chromium_sandbox=True, args=[*_FLAGS, marker],
                    proxy={"server": proxy.url, "bypass": "<-loopback>",
                           "username": user, "password": password})
            except Error as e:
                if "Executable doesn't exist" in str(e):
                    raise BrowserUnavailable(
                        f"Chromium is not installed; {HOW_TO_INSTALL}") from e
                raise BrowserUnavailable(
                    f"Chromium did not start: {_reason(e)}") from e
            try:
                return await _watched(
                    _load(browser, url, allowed, proxy), marker)
            except Error as e:
                raise RenderError(f"the browser failed: {_reason(e)}") from e
            finally:
                await browser.close()


def _family(marker: str) -> dict[int, tuple[int, int]]:
    """pid -> (parent, resident KB) of the browser started with `marker`,
    and its children."""
    listed = subprocess.run(["ps", "-Awwo", "pid=,ppid=,rss=,command="],
                            capture_output=True, text=True, errors="replace",
                            check=False)
    rows = [line.split(None, 3) for line in listed.stdout.splitlines()]
    table = {int(row[0]): row for row in rows if len(row) == 4}
    family = {pid for pid, row in table.items() if marker in row[3]}
    while True:
        more = {pid for pid, row in table.items()
                if int(row[1]) in family} - family
        if not more:
            break
        family |= more
    return {pid: (int(table[pid][1]), int(table[pid][2])) for pid in family}


def browser_mb(marker: str) -> float:
    """Memory held by the browser started with `marker`, and its children."""
    return sum(kb for _, kb in _family(marker).values()) / 1024


def kill_browser(marker: str) -> None:
    """Kill that browser, and the driver we started to run it."""
    family = _family(marker)
    doomed = set(family)
    # the driver is the browser's parent and our own child
    parents = {parent for parent, _ in family.values()} - doomed
    doomed |= {pid for pid in parents if _parent_of(pid) == os.getpid()}
    for pid in doomed:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass  # already gone


def _parent_of(pid: int) -> int:
    found = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)],
                           capture_output=True, text=True, check=False)
    try:
        return int(found.stdout.strip())
    except ValueError:
        return 0


async def _watched(load, marker: str):
    """Await `load`, giving up if the browser grows past MAX_BROWSER_MB."""
    task = asyncio.ensure_future(load)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=1.0)
            if done:
                return task.result()
            if await asyncio.to_thread(browser_mb, marker) > MAX_BROWSER_MB:
                raise RenderError("the page used too much memory")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _load(browser, url: str, allowed: Callable[[str], bool],
                proxy: egress.Egress) -> Rendered:
    probe = await browser.new_page()
    agent = await probe.evaluate("navigator.userAgent")
    await probe.close()
    context = await browser.new_context(
        user_agent=f"{agent} {live.USER_AGENT}", accept_downloads=False,
        service_workers="block")
    page = await context.new_page()
    requests = 0
    disallowed: list[str] = []
    dangerous: list[str] = []
    refused: list[int] = []

    async def gate(route) -> None:
        nonlocal requests
        request = route.request
        requests += 1
        if (request.resource_type in _SKIPPED_TYPES or requests > MAX_REQUESTS
                or urlparse(request.url).scheme not in ("http", "https")):
            await route.abort()
            return
        main = False
        if request.is_navigation_request():
            try:
                main = request.frame == page.main_frame
                popup = not main and request.frame.parent_frame is None
            except Exception:  # a popup's first request has no frame yet
                popup = True
            if popup:
                await route.abort()
                return
        # the local lists only: egress asks Quad9, once it has seen that the
        # name has a public address
        host = blocklist.host_of(request.url)
        if main and (by := await asyncio.to_thread(blocklist.listed, host)):
            dangerous.append(blocklist.message(host, by))
            await route.abort()
        elif main and not await asyncio.to_thread(allowed, request.url):
            disallowed.append(request.url)
            await route.abort()
        else:
            await route.continue_()

    def watch(response) -> None:
        if (response.status in REFUSAL_STATUSES
                and response.request.resource_type in ("xhr", "fetch")
                and _site(response.url) == _site(url)):
            refused.append(response.status)

    async def no_sockets(socket) -> None:
        await socket.close()

    await context.route("**/*", gate)
    await context.route_web_socket("**/*", no_sockets)
    page.on("response", watch)
    page.on("popup", lambda popup: asyncio.ensure_future(popup.close()))

    def check_dangerous(*addresses: str) -> None:
        """A redirect to a listed host is stopped by the proxy: say so."""
        for address in addresses:
            host = blocklist.host_of(address)
            if by := proxy.dangerous.get(host):
                dangerous.append(blocklist.message(host, by))
        if dangerous:
            raise SiteBlocked(dangerous[0])

    try:
        response = await page.goto(url, wait_until="domcontentloaded",
                                   timeout=RENDER_TIMEOUT_S * 1000 / 2)
    except Exception:
        # nothing has loaded, so a listed host refused by now was on the way
        # to the page: the failing step of a redirect is not named
        dangerous.extend(blocklist.message(host, by)
                         for host, by in proxy.dangerous.items())
        check_dangerous()
        raise
    await _settle(page)
    title, html = await _content(page)

    # server redirects are followed by the browser without asking `gate`,
    # so they are checked afterwards and what they led to is thrown away
    visited = [page.url]
    step = response.request if response else None
    while step is not None:
        visited.append(step.url)
        step = step.redirected_from
    check_dangerous(*visited)
    for address in dict.fromkeys(visited):
        if (urlparse(address).scheme in ("http", "https")
                and not await asyncio.to_thread(allowed, address)):
            disallowed.append(address)
    if disallowed:
        raise RobotsRefused("robots.txt does not allow where the page led")

    return Rendered(
        url=page.url, status=response.status if response else 0,
        title=title, html=html[:MAX_HTML_CHARS],
        refused_data=tuple(sorted(set(refused))),
        truncated=proxy.over_limit or len(html) > MAX_HTML_CHARS)


async def _evaluate(page, expression: str):
    """Run `expression` in a world of our own: it shares the page's document
    but none of what the page's scripts have redefined."""
    session = await page.context.new_cdp_session(page)
    try:
        tree = await session.send("Page.getFrameTree")
        world = await session.send("Page.createIsolatedWorld", {
            "frameId": tree["frameTree"]["frame"]["id"]})
        answer = await session.send("Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
            "contextId": world["executionContextId"]})
        return answer["result"].get("value")
    finally:
        # a stuck or crashed page never answers this, and waiting for it
        # would hold up the cancellation that is meant to end the load;
        # asyncio.wait, unlike wait_for, does not wait for the cancelled call
        detach = asyncio.ensure_future(session.detach())
        finished, _ = await asyncio.wait({detach}, timeout=DETACH_S)
        if not finished:
            detach.cancel()
        elif not detach.cancelled():
            detach.exception()  # the session is being thrown away anyway


async def _settle(page) -> None:
    """Wait until the visible text stops growing, at most SETTLE_S."""
    from playwright.async_api import Error

    started = quiet = time.monotonic()
    seen = -1
    while time.monotonic() - started < SETTLE_S:
        await page.wait_for_timeout(500)
        try:
            size = await _evaluate(page,
                                   "document.body?.innerText.length ?? 0")
        except Error:  # navigating
            seen, quiet = -1, time.monotonic()
            continue
        if size != seen:
            seen, quiet = size, time.monotonic()
        elif time.monotonic() - quiet >= QUIET_S and size:
            return


async def _content(page) -> tuple[str, str]:
    """(title, markup), cut inside the browser so an enormous page is never
    copied out, waiting out a navigation that is under way."""
    from playwright.async_api import Error

    expression = (
        f"[document.title.slice(0, {MAX_TITLE_CHARS}), "
        "(document.documentElement?.outerHTML ?? '')"
        f".slice(0, {MAX_HTML_CHARS + 1})]")
    for _ in range(3):
        try:
            return tuple(clean(await _evaluate(page, expression)))
        except Error:
            await page.wait_for_timeout(1000)
    return tuple(clean(await _evaluate(page, expression)))
