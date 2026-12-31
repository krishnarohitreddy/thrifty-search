"""
Refusing sites known to be dangerous, before a page is opened.

Two checks. Public lists are downloaded and matched on this machine, so no
visited address is sent anywhere. Quad9 is then asked about the host name
alone over DNS-over-HTTPS. Both fail open: without a list, or with Quad9
unreachable, reading carries on.

Matching is by exact host, and large shared platforms are never blocked: one
bad page on them says nothing about the rest.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import struct
import tempfile
import threading
import time
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import config

logger = logging.getLogger(__name__)

REFRESH_S = 24 * 3600
RETRY_S = 3600
MAX_DOWNLOAD_BYTES = 40_000_000
DOWNLOAD_S = 120.0
QUAD9_URL = "https://dns.quad9.net/dns-query"
QUAD9_TIMEOUT_S = 1.5
QUAD9_PAUSE_S = 60.0  # after a failure, ask nothing for this long
QUAD9_CACHE_S = 3600.0
QUAD9_CACHE_SIZE = 5000

# hosts where anyone can publish: listed or not, the whole host is not blocked
SHARED_HOSTS = frozenset("""
google.com sites.google.com docs.google.com drive.google.com forms.gle
storage.googleapis.com firebasestorage.googleapis.com script.google.com
youtube.com youtu.be github.com gist.github.com raw.githubusercontent.com
objects.githubusercontent.com github.io gitlab.com bitbucket.org
s3.amazonaws.com amazonaws.com dropbox.com dl.dropboxusercontent.com
onedrive.live.com 1drv.ms sharepoint.com box.com mega.nz mediafire.com
wetransfer.com archive.org web.archive.org cdn.jsdelivr.net unpkg.com
cloudflare-ipfs.com ipfs.io discord.com cdn.discordapp.com
media.discordapp.net t.me telegram.me telegra.ph facebook.com instagram.com
twitter.com x.com linkedin.com reddit.com medium.com wordpress.com
blogger.com blogspot.com wix.com weebly.com notion.so figma.com canva.com
pastebin.com bit.ly tinyurl.com t.co is.gd linktr.ee apple.com icloud.com
microsoft.com live.com office.com amazon.com wikipedia.org paypal.com
angelfire.com getpocket.com name.com mercadolibre.com.ar
""".split())

_HOSTNAME = re.compile(r"(?=.{1,253}$)[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})*"
                       r"|[0-9a-f:]{2,45}")
_NUMERIC = re.compile(r"(0x[0-9a-f]*|[0-9]+)(\.(0x[0-9a-f]*|[0-9]+)){0,3}")
_PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home",
                     ".home.arpa", ".corp", ".intranet", ".test", ".example",
                     ".invalid", ".onion")


def normalise(host: str) -> str:
    """One spelling of a host name: ASCII, lower case, no www. or end dot."""
    host = host.strip().strip("[]").rstrip(".").lower()
    if not host.isascii():
        try:
            host = httpx.URL(f"http://{host}/").raw_host.decode("ascii")
        except (httpx.InvalidURL, UnicodeError, ValueError):
            return ""
    return _address(host) or host.removeprefix("www.")


def _address(host: str) -> str:
    """The usual spelling of an IP address however it was written
    (2130706433, 0x7f.1, ::ffff:127.0.0.1), else ""."""
    try:
        if _NUMERIC.fullmatch(host):
            # the same reading of these forms that connecting would give
            return socket.inet_ntoa(socket.inet_aton(host))
        if ":" in host:
            ip = ipaddress.ip_address(host.split("%")[0])
            return str(getattr(ip, "ipv4_mapped", None) or ip)
    except (OSError, ValueError):
        pass
    return ""


def host_of(url: str) -> str:
    try:
        return normalise(urlsplit(url).hostname or "")
    except ValueError:
        return ""


# ------------------------------------------------------------- the lists ---

def _domain_lines(text: str) -> Iterable[str]:
    """One host per line, or hosts-file lines."""
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            yield line.split()[-1]


def _urlhaus_csv(text: str) -> Iterable[str]:
    """Hosts of the URLs URLhaus still sees serving malware."""
    for line in text.splitlines():
        if line.startswith('"') and '","online",' in line:
            fields = line.split('","')
            if len(fields) > 3:
                yield host_of(fields[2])


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    url: Callable[[], str]  # "" when the list cannot be had
    parse: Callable[[str], Iterable[str]]
    minimum: int  # fewer hosts than this is not the list


def _urlhaus_url() -> str:
    key = os.environ.get("URLHAUS_AUTH_KEY", "")
    if not re.fullmatch(r"[A-Za-z0-9-]{16,128}", key):
        return ""
    return f"https://urlhaus-api.abuse.ch/v2/files/exports/{key}/recent.csv"


SOURCES = (
    Source("phishing", "the Phishing.Database list",
           lambda: "https://phish.co.za/latest/phishing-domains-ACTIVE.txt",
           _domain_lines, 10_000),
    Source("urlhaus", "the URLhaus (abuse.ch) malware list", _urlhaus_url,
           _urlhaus_csv, 1),
)


def directory() -> Path:
    return config.state_dir() / "blocklists"


_loaded: dict[str, tuple[tuple, frozenset[str]]] = {}
_load_lock = threading.Lock()


def _hosts(source: Source) -> frozenset[str]:
    path = directory() / f"{source.key}.txt"
    try:
        stat = path.stat()
    except OSError:
        return frozenset()
    stamp = (str(path), stat.st_mtime_ns, stat.st_size)
    with _load_lock:
        if source.key not in _loaded or _loaded[source.key][0] != stamp:
            try:
                hosts = frozenset(path.read_text("ascii").split())
            except (OSError, UnicodeError):
                return frozenset()
            _loaded[source.key] = (stamp, hosts)
        return _loaded[source.key][1]


def listed(host: str) -> str:
    """The name of the local list holding `host`, or ""."""
    host = normalise(host)
    if not host or _exempt(host) or not enabled("blocklists"):
        return ""
    for source in SOURCES:
        if host in _hosts(source):
            return source.name
    return ""


def _exempt(host: str) -> bool:
    """A shared platform, or a host the user has allowed."""
    return host in SHARED_HOSTS or host in map(
        normalise, config.load_config()["safety"]["allow"])


def enabled(check: str) -> bool:
    """[safety] in the config file; $THRIFTY_SEARCH_BLOCKLISTS / _QUAD9 win."""
    value = os.environ.get(f"THRIFTY_SEARCH_{check.upper()}", "").lower()
    if value:
        return value not in ("0", "off", "false", "no")
    return config.load_config()["safety"][check]


# --------------------------------------------------------------- refresh ---

def _download(url: str, etag: str) -> tuple[str, str] | None:
    """(text, etag), or None when unchanged. Raises on anything else."""
    headers = {"User-Agent": "thrifty-search", "Accept-Encoding": "gzip"}
    if etag:
        headers["If-None-Match"] = etag
    ends = time.monotonic() + DOWNLOAD_S
    with httpx.stream("GET", url, headers=headers, timeout=30,
                      follow_redirects=False) as response:
        if response.status_code == 304:
            return None
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        encoding = response.headers.get("content-encoding", "").lower()
        if encoding not in ("", "identity", "gzip"):
            raise ValueError("unexpected content encoding")
        inflate = zlib.decompressobj(16 + zlib.MAX_WBITS) \
            if encoding == "gzip" else None
        body = bytearray()
        # as it arrives: asking for a size would wait to fill it, and a
        # trickle would never reach the deadline check
        for chunk in response.iter_raw():
            if inflate is not None:
                chunk = inflate.decompress(
                    chunk, MAX_DOWNLOAD_BYTES + 1 - len(body))
            body += chunk
            if len(body) > MAX_DOWNLOAD_BYTES:
                raise ValueError("list is too large")
            if time.monotonic() > ends:
                raise ValueError("download took too long")
        if inflate is not None and not inflate.eof:
            raise ValueError("list is incomplete")
        return body.decode("utf-8", errors="replace"), response.headers.get(
            "etag", "")


def _validated(source: Source, text: str, before: int) -> list[str]:
    """The hosts in `text`; raise ValueError if it does not look right."""
    hosts, odd = set(), 0
    for entry in source.parse(text):
        host = normalise(entry)
        if _HOSTNAME.fullmatch(host):
            hosts.add(host)
        else:
            odd += 1
    if len(hosts) < source.minimum or odd > len(hosts) / 10:
        raise ValueError("does not look like the list")
    if len(hosts) < before / 2:
        raise ValueError("list shrank by more than half")
    return sorted(hosts)


def _write(path: Path, text: str) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.",
                                suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(text)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _state(saved: object) -> dict:
    """What meta.json says about one list, keeping only values of the right
    kind: the file may be damaged."""
    kinds = {"tried": (int, float), "count": int, "ok": bool, "etag": str}
    state = {k: v for k, v in (saved.items() if isinstance(saved, dict) else ())
             if k in kinds and isinstance(v, kinds[k])}
    etag = state.get("etag", "")
    if not (etag.isascii() and etag.isprintable()):
        del state["etag"]
    return state


def refresh(now: float | None = None) -> None:
    """Fetch each list that is due. The last good copy stays on failure."""
    now = time.time() if now is None else now
    folder = directory()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    record = folder / "meta.json"
    try:
        meta = json.loads(record.read_text("ascii"))
        assert isinstance(meta, dict)
    except (OSError, ValueError, AssertionError, RecursionError):
        meta = {}
    for source in SOURCES:
        url = source.url()
        path = folder / f"{source.key}.txt"
        state = _state(meta.get(source.key))
        wait = REFRESH_S if state.get("ok") and path.exists() else RETRY_S
        if not url or now - state.get("tried", 0) < wait:
            continue
        try:
            got = _download(url, state.get("etag", "") if path.exists()
                            else "")
            if got is not None:
                hosts = _validated(source, got[0], state.get("count", 0))
                _write(path, "\n".join(hosts) + "\n")
                state.update(etag=got[1], count=len(hosts))
            state.update(tried=now, ok=True)
        except Exception as e:  # whatever goes wrong, keep what we have
            # the type only: a message could quote the key in the address
            logger.warning("%s was not updated: %s", source.name,
                           e if type(e) is ValueError else type(e).__name__)
            state.update(tried=now, ok=False)
        meta[source.key] = state
        _write(record, json.dumps(meta))


def start() -> threading.Thread | None:
    """Keep the lists fresh from a background thread. Nothing waits for it."""
    if not enabled("blocklists"):
        return None

    def loop() -> None:
        while True:
            try:
                refresh()
            except Exception as e:  # the thread must outlive anything
                logger.warning("blocklists: %s", type(e).__name__)
            time.sleep(RETRY_S)

    thread = threading.Thread(target=loop, daemon=True, name="blocklists")
    thread.start()
    return thread


# ----------------------------------------------------------------- Quad9 ---

_answers: dict[str, tuple[float, bool]] = {}
_paused_until = 0.0
_client: httpx.Client | None = None


def _askable(host: str) -> bool:
    """Whether `host` can be put in a DNS question."""
    return (host.isascii() and len(host) <= 253
            and all(0 < len(label) < 64 for label in host.split(".")))


def _query(host: str) -> bytes:
    """A DNS question for the address of `host` (RFC 1035, id 0)."""
    labels = host.encode("ascii").split(b".")
    if not all(0 < len(label) < 64 for label in labels):
        raise ValueError("not a DNS name")
    return (struct.pack("!6H", 0, 0x0100, 1, 0, 0, 0)
            + b"".join(bytes([len(label)]) + label for label in labels)
            + b"\0" + struct.pack("!2H", 1, 1))


def _is_block(reply: bytes) -> bool:
    """Quad9's refusal: "no such name" without the authority record that a
    real one carries, and without recursion offered."""
    _, flags, _, _, authority, _ = struct.unpack("!6H", reply[:12])
    return flags & 0xF == 3 and authority == 0 and not flags & 0x80


def _ask(host: str) -> bool:
    global _client
    if _client is None:
        # Quad9 refuses DNS-over-HTTPS below HTTP/2
        _client = httpx.Client(http2=True, timeout=QUAD9_TIMEOUT_S)
    response = _client.post(QUAD9_URL, content=_query(host), headers={
        "Content-Type": "application/dns-message",
        "Accept": "application/dns-message"})
    response.raise_for_status()
    return _is_block(response.content)


def quad9_blocks(host: str) -> bool:
    """Whether Quad9 refuses to resolve `host`. Only the name is sent; a
    name that looks internal is not sent at all."""
    global _paused_until
    host = normalise(host)
    if ("." not in host or host.endswith(_PRIVATE_SUFFIXES)
            or not _askable(host) or _exempt(host) or not enabled("quad9")):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    now = time.monotonic()
    known = _answers.get(host)
    if known and now - known[0] < QUAD9_CACHE_S:
        return known[1]
    if now < _paused_until:
        return False
    try:
        blocked = _ask(host)
    except httpx.HTTPError as e:
        logger.warning("Quad9 check skipped: %s", type(e).__name__)
        _paused_until = now + QUAD9_PAUSE_S
        return False
    except (ValueError, struct.error, ImportError) as e:
        # about this one question or this install, not about reaching Quad9
        logger.warning("Quad9 check skipped: %s", type(e).__name__)
        return False
    if len(_answers) >= QUAD9_CACHE_SIZE:
        _answers.clear()
    _answers[host] = (now, blocked)
    return blocked


def message(host: str, by: str) -> str:
    return f"{normalise(host)} is listed as dangerous by {by}"
