"""
Fetching pages whose addresses come from search results.

Only http and https, only public addresses, and the connection is made to the
address that was checked, so a name cannot resolve differently in between. No
more than MAX_BYTES of body, decompressed here so a small reply cannot expand
past that, and a deadline that cancels the request however slowly it trickles.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import logging
import re
import socket
import threading
import time
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from . import blocklist
from .cleantext import clean

MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5

# addresses that reach somewhere private although not listed as private
_ALSO_PRIVATE = tuple(map(ipaddress.ip_network, (
    "64:ff9b::/96", "64:ff9b:1::/48",  # NAT64
    "::/96",  # IPv4-compatible, e.g. ::7f00:1
    "::ffff:0:0:0/96",  # IPv4-translated
    "fec0::/10", "2002::/16",
    "168.63.129.16/32",  # Azure's host endpoint
)))
_SECRET_NAME = re.compile(
    r"(?:^|[_.-])(?:key|pass|pwd|auth|sig|sid|code|jwt|otp|pin|tok|tkn|"
    r"sas|hmac|nonce|ticket|magic|invite|email)(?=$|[_.-])|token|secret|"
    r"passw|passcode|signature|session|sessid|credential|apikey|authkey|"
    r"accesskey|privatekey|secretkey|authorization|^x-amz-|^x-goog-", re.I)
_PATH_SESSION = re.compile(r";(jsessionid|phpsessid|sessionid|sid)=[^/;?#]*",
                           re.I)

_T = TypeVar("_T")


class Refused(Exception):
    """The address may not be fetched."""


class Blocked(Refused):
    """The host is on a list of dangerous sites."""


@dataclass(frozen=True)
class Page:
    status: int
    text: str
    url: str
    content_type: str = ""
    truncated: bool = False  # cut at MAX_BYTES or out of time


def redact(url: str) -> str:
    """`url` with passwords, secret-looking query values and the fragment
    removed: sign-in redirects put tokens after the #."""
    # keys carried in the path of a list download
    url = re.sub(r"/exports/[^/]+/", "/exports/REDACTED/", url)
    try:
        parts = urlsplit(url)
        query = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return "(unreadable address)"
    netloc = parts.netloc.rsplit("@", 1)[-1]
    hidden = [(k, "REDACTED" if _SECRET_NAME.search(k) else v)
              for k, v in query]
    path = _PATH_SESSION.sub(r";\1=REDACTED", parts.path)
    if netloc == parts.netloc and hidden == query and path == parts.path:
        return url.split("#", 1)[0]
    return urlunsplit((parts.scheme, netloc, path, urlencode(hidden), ""))


def _redact_log(record: logging.LogRecord) -> bool:
    if isinstance(record.args, tuple):
        record.args = tuple(redact(str(a)) if isinstance(a, httpx.URL) else a
                            for a in record.args)
    return True


# the HTTP client logs request addresses
logging.getLogger("httpx").addFilter(_redact_log)


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if any(ip.version == net.version and ip in net for net in _ALSO_PRIVATE):
        return False
    return ip.is_global and not ip.is_multicast


def _within(seconds: float, call: Callable[[], _T]) -> _T:
    """`call` in a thread that is abandoned after `seconds`: a name lookup
    cannot be interrupted."""
    done: list[Any] = []

    def work() -> None:
        try:
            done.append((True, call()))
        except BaseException as e:
            done.append((False, e))

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(seconds)
    if not done:
        raise Refused("out of time")
    succeeded, value = done[0]
    if succeeded:
        return value
    raise value


def check_url(url: str, seconds: float = 10.0) -> list[str]:
    """The addresses behind `url`; raise Refused unless all are public."""
    try:
        target = httpx.URL(url)
        # the name exactly as the HTTP client would send it (IDNA 2008)
        host = target.raw_host.decode("ascii")
        port = target.port or (80 if target.scheme == "http" else 443)
    except (httpx.InvalidURL, ValueError) as e:
        raise Refused("not a usable address") from e
    if target.scheme not in ("http", "https") or not host:
        raise Refused("not an http(s) address")
    try:
        found = _within(seconds, lambda: socket.getaddrinfo(
            host, port, type=socket.SOCK_STREAM))
    except (OSError, ValueError) as e:
        raise Refused("host does not resolve") from e
    if not found or not all(_is_public(info[4][0]) for info in found):
        raise Refused("not a public address")
    return list(dict.fromkeys(info[4][0] for info in found))


def _proxied(host: str) -> bool:
    proxies = {"http", "https", "all"} & set(urllib.request.getproxies())
    return bool(proxies) and not urllib.request.proxy_bypass(host)


def _check_peer(response: httpx.Response) -> None:
    """Check where the connection really went. Behind a proxy the peer is
    the proxy."""
    stream = response.extensions.get("network_stream")
    if stream is None or _proxied(response.request.extensions.get(
            "sni_hostname", response.request.url.host)):
        return
    peer = stream.get_extra_info("server_addr")
    if peer and not _is_public(peer[0]):
        raise Refused("connected to a non-public address")


@functools.lru_cache(maxsize=1)
def _ssl_context():
    return httpx.create_ssl_context()


def _client(timeout: float, proxied: bool) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, verify=_ssl_context(),
                             trust_env=proxied)


async def _body(response: httpx.Response,
                expires: float) -> tuple[bytes, bool]:
    """(at most MAX_BYTES of decompressed body, whether it was cut)."""
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding in ("", "identity"):
        inflate = None
    elif encoding in ("gzip", "x-gzip", "deflate"):
        # 32: take a gzip or a zlib header, whichever is there
        inflate = zlib.decompressobj(32 + zlib.MAX_WBITS)
    else:  # including one encoding inside another
        raise Refused("unsupported content encoding")
    body = bytearray()
    received = 0
    async for chunk in response.aiter_raw(16384):
        received += len(chunk)
        if inflate is not None:
            try:
                chunk = inflate.decompress(chunk, MAX_BYTES + 1 - len(body))
            except zlib.error as e:
                raise Refused("broken compressed body") from e
        body += chunk
        if (len(body) >= MAX_BYTES or received >= MAX_BYTES
                or time.monotonic() > expires):
            return bytes(body[:MAX_BYTES]), True
    return bytes(body), False


_META_CHARSET = re.compile(rb"<meta[^<>]{0,200}?charset\s*=\s*[\"']?([\w.:-]+)",
                           re.I)


def _decode(body: bytes, header_charset: str | None) -> str:
    """By the header's charset, else the one the page declares, else UTF-8."""
    declared = _META_CHARSET.search(body[:4096])
    name = header_charset or (declared.group(1).decode() if declared else "")
    if name.lower() in ("gb2312", "gbk"):
        name = "gb18030"  # the superset browsers use for these
    try:
        text = body.decode(name or "utf-8", errors="replace")
    except LookupError:  # a charset Python does not know
        text = body.decode("utf-8", errors="replace")
    return clean(text)  # UTF-7 can decode to half a surrogate pair


async def _get(url: str, addresses: list[str], headers: dict[str, str],
               timeout: float, expires: float) -> Page | str:
    """One request: the page, or the address it redirects to."""
    target = httpx.URL(url)
    host = target.raw_host.decode("ascii")
    proxied = _proxied(host)
    sent = {**headers, "Host": target.netloc.decode("ascii"),
            "Accept-Encoding": "gzip, deflate"}
    # a proxy does its own lookup; otherwise connect to what was checked
    targets = [target] if proxied else [
        target.copy_with(host=address) for address in addresses[:3]]
    async with _client(timeout, proxied) as client:
        for number, pinned in enumerate(targets, 1):
            request = client.build_request(
                "GET", pinned, headers=sent,
                extensions={"sni_hostname": host})
            try:
                response = await client.send(request, stream=True)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if number == len(targets):
                    raise
        try:
            _check_peer(response)
            location = response.headers.get("location")
            if 300 <= response.status_code < 400 and location:
                return urljoin(url, location)
            body, truncated = await _body(response, expires)
            return Page(response.status_code,
                        _decode(body, response.charset_encoding), url,
                        response.headers.get("content-type", ""), truncated)
        finally:
            await response.aclose()


def _run(url: str, addresses: list[str], headers: dict[str, str],
         timeout: float, expires: float) -> Page | str:
    """_get, cancelled (and its connection closed) just after `expires`."""
    async def bounded() -> Page | str:
        return await asyncio.wait_for(
            _get(url, addresses, headers, timeout, expires),
            max(0.1, expires - time.monotonic()) + 0.5)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            return asyncio.run(bounded())
        except TimeoutError as e:
            raise Refused("out of time") from e
    # called from a running event loop: use a thread with its own
    return _within(expires - time.monotonic() + 2,
                   lambda: _run(url, addresses, headers, timeout, expires))


def fetch(url: str, headers: dict[str, str], timeout: float,
          allowed: Callable[[str], bool] | None = None,
          expires: float | None = None) -> Page:
    """GET a page. `allowed` is asked about every address before it is
    requested; `expires` is a time.monotonic() by which it all ends, and
    without one each address gets twice `timeout`."""
    for _ in range(MAX_REDIRECTS + 1):
        ends = expires if expires is not None else (
            time.monotonic() + 2 * timeout)
        if time.monotonic() >= ends:
            raise Refused("out of time")
        # the local lists first: a listed name is not even looked up
        host = blocklist.host_of(url)
        if by := blocklist.listed(host):
            raise Blocked(blocklist.message(host, by))
        addresses = check_url(url, ends - time.monotonic())
        # after the address check, so that internal names are never sent
        if blocklist.quad9_blocks(host):
            raise Blocked(blocklist.message(host, "Quad9"))
        if allowed is not None and not allowed(url):
            raise Refused("disallowed by robots.txt")
        left = max(0.1, min(timeout, ends - time.monotonic()))
        got = _run(url, addresses, headers, left, ends)
        if isinstance(got, Page):
            return got
        url = got
    raise Refused("too many redirects")
