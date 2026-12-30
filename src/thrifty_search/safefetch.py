"""
Fetching pages whose addresses come from search results.

Only http and https, only public addresses (checked again after every
redirect and against the address actually connected to), and no more than
MAX_BYTES of body.
"""

from __future__ import annotations

import ipaddress
import socket
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx

MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5


class Refused(Exception):
    """The address may not be fetched."""


@dataclass(frozen=True)
class Page:
    status: int
    text: str
    url: str
    content_type: str = ""


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast


def check_url(url: str) -> None:
    """Raise Refused unless every address behind the URL is public."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Refused("not an http(s) address")
    try:
        found = socket.getaddrinfo(parts.hostname, parts.port or 443,
                                   type=socket.SOCK_STREAM)
    except (OSError, ValueError) as e:
        raise Refused("host does not resolve") from e
    if not found or not all(_is_public(info[4][0]) for info in found):
        raise Refused("not a public address")


def _check_peer(response: httpx.Response) -> None:
    """A name can resolve differently the second time: check where the
    connection really went. Behind a proxy the peer is the proxy."""
    stream = response.extensions.get("network_stream")
    proxied = {"http", "https", "all"} & set(urllib.request.getproxies())
    if stream is None or proxied:
        return
    peer = stream.get_extra_info("server_addr")
    if peer and not _is_public(peer[0]):
        raise Refused("connected to a non-public address")


def fetch(url: str, headers: dict[str, str], timeout: float,
          allowed: Callable[[str], bool] | None = None,
          expires: float | None = None) -> Page:
    """GET a page. `allowed` is asked about every address before it is
    requested; `expires` is a time.monotonic() at which reading stops."""
    for _ in range(MAX_REDIRECTS + 1):
        check_url(url)
        if allowed is not None and not allowed(url):
            raise Refused("disallowed by robots.txt")
        with httpx.stream("GET", url, headers=headers, timeout=timeout,
                          follow_redirects=False) as response:
            _check_peer(response)
            location = response.headers.get("location")
            if 300 <= response.status_code < 400 and location:
                url = urljoin(url, location)
                continue
            body = bytearray()
            for chunk in response.iter_bytes(65536):
                body += chunk
                if len(body) >= MAX_BYTES or (
                        expires is not None and time.monotonic() > expires):
                    break
            try:
                text = bytes(body[:MAX_BYTES]).decode(
                    response.charset_encoding or "utf-8", errors="replace")
            except LookupError:  # a charset Python does not know
                text = bytes(body[:MAX_BYTES]).decode("utf-8",
                                                      errors="replace")
            return Page(response.status_code, text, url,
                        response.headers.get("content-type", ""))
    raise Refused("too many redirects")
