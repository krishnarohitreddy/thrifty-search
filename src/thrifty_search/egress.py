"""
The only way out for the browser: a loopback proxy that applies the address
rules of safefetch to every connection.

Chromium follows redirects and opens subresources by itself, so checking URLs
in the browser cannot see them all. Sending all of its traffic here does: each
connection names a host, the host is resolved once, every address must be
public, and the connection is made to the address that was checked.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from . import blocklist
from . import safefetch

Resolve = Callable[[str, int], Awaitable[list[str]]]
Connect = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader,
                                                asyncio.StreamWriter]]]

MAX_CONNECTIONS = 300
MAX_UPLOAD_BYTES = 1_000_000
CONNECT_TIMEOUT_S = 8.0
_CHUNK = 65536
_HOP_HEADERS = ("proxy-", "connection:", "keep-alive:")


async def _resolve(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in found]


class Egress:
    """`async with Egress(limit) as proxy:` then point the browser at
    `proxy.url`. `max_bytes` bounds everything downloaded through it."""

    def __init__(self, max_bytes: int, resolve: Resolve = _resolve,
                 connect: Connect = asyncio.open_connection,
                 credentials: tuple[str, str] | None = None) -> None:
        self.max_bytes = max_bytes
        # so that no other program on the machine can use the proxy
        self._authorization = "" if credentials is None else "Basic " + (
            base64.b64encode(":".join(credentials).encode()).decode())
        self.received = 0
        self.sent = 0
        self.connections = 0
        self.refused: list[str] = []
        # host -> who lists it as dangerous
        self.dangerous: dict[str, str] = {}
        self.url = ""
        self._resolve = resolve
        self._connect = connect
        self._tasks: set[asyncio.Task] = set()
        self._server: asyncio.Server | None = None

    @property
    def over_limit(self) -> bool:
        return self.received > self.max_bytes

    async def __aenter__(self) -> Egress:
        self._server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def handle(self, reader: asyncio.StreamReader,
                     writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            await self._serve(reader, writer)
        except (OSError, ValueError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError):
            pass  # the browser sees a closed connection
        except asyncio.CancelledError:
            pass  # the page load is over
        finally:
            writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _serve(self, reader: asyncio.StreamReader,
                     writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        request, *headers = head[:-4].split("\r\n")
        method, target, _version = request.split(" ", 2)
        if self._authorization and not any(
                name.lower() == "proxy-authorization" and hmac.compare_digest(
                    value.strip(), self._authorization)
                for name, _, value in (h.partition(":") for h in headers)):
            writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                         b'Proxy-Authenticate: Basic realm="thrifty"\r\n'
                         b"Content-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return
        tunnel = method == "CONNECT"
        parts = urlsplit(f"//{target}" if tunnel else target)
        host, port = parts.hostname, parts.port or (443 if tunnel else 80)
        self.connections += 1
        try:
            if (not host or (not tunnel and parts.scheme != "http")
                    or self.connections > MAX_CONNECTIONS or self.over_limit):
                raise safefetch.Refused("not allowed")
            upstream_reader, upstream = await self._open(host, port)
        except (safefetch.Refused, OSError, ValueError) as e:
            self.refused.append(f"{host}:{port} ({e})")
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n"
                         b"Connection: close\r\n\r\n")
            await writer.drain()
            return
        try:
            if tunnel:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
                await self._tunnel(reader, writer, upstream_reader, upstream)
            else:
                await self._forward(method, parts.path, parts.query,
                                    parts.netloc, headers, reader, upstream)
                await self._respond(upstream_reader, writer)
        finally:
            upstream.close()

    async def _tunnel(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter,
                      upstream_reader: asyncio.StreamReader,
                      upstream: asyncio.StreamWriter) -> None:
        """Relay both ways until either side is done."""
        pumps = [
            asyncio.ensure_future(self._pump(reader, upstream)),
            asyncio.ensure_future(self._pump(upstream_reader, writer,
                                             count=True))]
        try:
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pump in pumps:
                pump.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)

    def _refuse_listed(self, host: str, by: str) -> None:
        if by:
            self.dangerous[blocklist.normalise(host)] = by
            raise safefetch.Refused(blocklist.message(host, by))

    async def _open(self, host: str, port: int):
        self._refuse_listed(host, blocklist.listed(host))
        addresses = await asyncio.wait_for(self._resolve(host, port),
                                           CONNECT_TIMEOUT_S)
        if not addresses or not all(map(safefetch._is_public, addresses)):
            raise safefetch.Refused("not a public address")
        if await asyncio.to_thread(blocklist.quad9_blocks, host):
            self._refuse_listed(host, "Quad9")
        for address in addresses[:4]:
            try:
                return await asyncio.wait_for(self._connect(address, port),
                                              CONNECT_TIMEOUT_S)
            except (OSError, TimeoutError) as e:
                error = e
        raise OSError(f"could not connect ({type(error).__name__})")

    async def _forward(self, method: str, path: str, query: str, netloc: str,
                       headers: list[str], reader: asyncio.StreamReader,
                       upstream: asyncio.StreamWriter) -> None:
        """One plain-HTTP request and no more: whatever follows it on this
        connection could name another host, so it is never passed on."""
        lowered = [h.lower() for h in headers]
        if any(h.startswith("transfer-encoding:") for h in lowered):
            raise ValueError("chunked request bodies are not forwarded")
        length = sum(int(h.split(":", 1)[1]) for h in lowered
                     if h.startswith("content-length:"))
        self.sent += max(0, length)
        if not 0 <= length or self.sent > MAX_UPLOAD_BYTES:
            raise ValueError("request body too large")
        kept = [h for h in headers
                if not h.lower().startswith((*_HOP_HEADERS, "host:"))]
        lines = [f"{method} {path or '/'}{'?' + query if query else ''} "
                 "HTTP/1.1", f"Host: {netloc.rsplit('@', 1)[-1]}", *kept,
                 "Connection: close", "", ""]
        upstream.write("\r\n".join(lines).encode("latin-1"))
        if length:
            upstream.write(await reader.readexactly(length))
        await upstream.drain()

    async def _respond(self, upstream: asyncio.StreamReader,
                       writer: asyncio.StreamWriter) -> None:
        head = (await upstream.readuntil(b"\r\n\r\n")).decode("latin-1")
        status, *headers = head[:-4].split("\r\n")
        kept = [h for h in headers if not h.lower().startswith(_HOP_HEADERS)]
        writer.write("\r\n".join([status, *kept, "Connection: close", "", ""])
                     .encode("latin-1"))
        await self._pump(upstream, writer, count=True)

    async def _pump(self, source: asyncio.StreamReader,
                    sink: asyncio.StreamWriter, count: bool = False) -> None:
        try:
            while chunk := await source.read(_CHUNK):
                if count:
                    self.received += len(chunk)
                    if self.over_limit:
                        return
                else:
                    self.sent += len(chunk)
                    if self.sent > MAX_UPLOAD_BYTES:
                        return
                sink.write(chunk)
                await sink.drain()
        except OSError:
            return
