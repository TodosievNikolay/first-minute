"""The only way out of a browser that opens whatever strangers send it to.

On the internet anybody picks the address, so nothing the browser or this program loads may reach the
machine itself, its neighbours or its provider's control addresses. Checking the link isn't enough: a
public page can redirect, load or connect to a private address, and a name can answer differently the
second time it is asked. So everything goes through a small proxy that looks names up itself and then
connects to the very address it checked.

On your own computer the guard is off, because there the game is often on localhost.
"""

import asyncio
import contextlib
import gzip
import ipaddress
import socket
import threading
import urllib.request
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

#: What one game may download, over all its starts, before the door closes.
MOST_BYTES = 600_000_000
#: One file, unpacked. A few kilobytes can unpack to fill any memory.
MOST_IN_ONE_FILE = 400_000_000
CONNECT_SECONDS = 10

#: Keeps the browser from getting around the proxy. WebRTC does that by itself: without its flag a page can send
#: packets to any address on this network. The others are a second lock on names and on HTTP/3.
BROWSER_ARGS = [
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-quic",
]


class Unreachable(OSError):
    """An address the bot can't or won't go to. The text is for the person who asked."""


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        # Ordinary addresses only. The ranges that carry an IPv4 address inside could smuggle a private one in.
        return ip in ipaddress.ip_network("2000::/3") and ip.is_global and not ip.sixtofour and not ip.teredo
    return ip.is_global and not ip.is_multicast


def allowed_port(port: int) -> bool:
    """Web servers, not mail or remote login."""
    return port in (80, 443) or 1024 <= port <= 65535


async def look_up(host: str, port: int) -> list[str]:
    """The public addresses behind a name, or Unreachable."""
    if not allowed_port(port):
        raise Unreachable(f"port {port} isn't one games are served from")
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise Unreachable(f"there is no server called {host}") from e
    addresses = list(dict.fromkeys(entry[4][0] for entry in found))
    public = [a for a in addresses if is_public(a)]
    if not public:
        raise Unreachable(f"{host} is an address inside a private network, which nobody else can open. Put the game online first")
    return sorted(public, key=lambda a: ":" in a)  # IPv4 first: many servers have no way out over IPv6


async def check(url: str) -> None:
    """Raises Unreachable if the bot would not get to this address."""
    parts = urlsplit(url)
    await look_up(parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80))


class Guard:
    """A proxy on this computer, in a thread of its own so that a busy bot doesn't slow the game down."""

    def __init__(self, most_bytes: int = MOST_BYTES):
        self.most_bytes, self.bytes = most_bytes, 0
        self.ours: set[int] = set()  # ports on this computer that belong to this very run
        self.refused: list[str] = []
        self.loop = asyncio.new_event_loop()
        self.loop.set_exception_handler(self._unexpected)
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.server = asyncio.run_coroutine_threadsafe(self._open(), self.loop).result()
        self.address = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"

    @property
    def spent(self) -> bool:
        return self.bytes > self.most_bytes

    @staticmethod
    def _unexpected(loop: asyncio.AbstractEventLoop, context: dict) -> None:
        if not isinstance(context.get("exception"), OSError):  # Windows tells about every connection the other side drops
            loop.default_exception_handler(context)

    async def _open(self) -> asyncio.Server:
        return await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=256 * 1024)

    def close(self) -> None:
        async def stop():
            self.server.close()
            others = asyncio.all_tasks() - {asyncio.current_task()}
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)

        asyncio.run_coroutine_threadsafe(stop(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        far = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 60)
            host, port, first = _wanted(head)
            far_reader, far = await self._connect(host, port)
            if first is None:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                far.write(first)
            counted = port not in self.ours or host != "127.0.0.1"
            ways = [
                asyncio.ensure_future(self._pass_on(reader, far, False)),
                asyncio.ensure_future(self._pass_on(far_reader, writer, counted)),
            ]
            try:
                await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for way in ways:
                    way.cancel()
                await asyncio.gather(*ways, return_exceptions=True)
        except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass  # The connection just ends, as it does for a player whose computer has nothing at that address.
        finally:
            for side in (writer, far):
                if side is not None:
                    side.close()

    async def _connect(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self.spent:
            raise Unreachable("the game has downloaded all it may")
        if host == "127.0.0.1" and port in self.ours:
            return await asyncio.open_connection(host, port)
        try:
            addresses = await look_up(host, port)
        except Unreachable:
            self.refused.append(f"{host}:{port}")
            raise
        problem: Exception | None = None
        for address in addresses[:4]:
            try:
                return await asyncio.wait_for(asyncio.open_connection(address, port), CONNECT_SECONDS)
            except (OSError, TimeoutError) as e:
                problem = e
        raise Unreachable(f"{host} doesn't answer") from problem

    async def _pass_on(self, source: asyncio.StreamReader, to: asyncio.StreamWriter, counted: bool) -> None:
        while data := await source.read(256 * 1024):
            if counted:
                self.bytes += len(data)
                if self.spent:
                    return
            to.write(data)
            await to.drain()


def _wanted(head: bytes) -> tuple[str, int, bytes | None]:
    """Where a request to the proxy wants to go, and the request as that server expects it (None for a tunnel)."""
    line, *headers = head[:-4].split(b"\r\n")
    method, target, version = line.decode("latin-1").split(" ")
    parts = urlsplit(f"//{target}" if method == "CONNECT" else target)
    if not parts.hostname:
        raise ValueError("no host")
    if method == "CONNECT":
        return parts.hostname, parts.port or 443, None
    if parts.scheme != "http":
        raise ValueError("only http comes in the open")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    dropped = (b"proxy-", b"connection:", b"keep-alive:")
    kept = [h for h in headers if not h.lower().startswith(dropped)]
    return (
        parts.hostname,
        parts.port or 80,
        b"\r\n".join([f"{method} {path} {version}".encode("latin-1"), *kept, b"Connection: close", b"", b""]),
    )


#: The guard of this process, if there is one. One process plays one game.
current: Guard | None = None


@contextlib.asynccontextmanager
async def on(most_bytes: int = MOST_BYTES) -> AsyncIterator[Guard]:
    """While this is open, launch() and fetch() use nothing but the guarded way out."""
    global current
    current = Guard(most_bytes)
    try:
        yield current
    finally:
        guard, current = current, None
        await asyncio.to_thread(guard.close)


def ours(port: int) -> None:
    """This program opened that port for the game it is playing."""
    if current:
        current.ours.add(port)


class _Through(urllib.request.BaseHandler):
    """Sends a request to the guard. The library's own proxy handler makes exceptions the system asks for."""

    handler_order = 100

    def __init__(self, address: str):
        self.address = address.removeprefix("http://")

    def http_open(self, request):
        request.set_proxy(self.address, "http")

    https_open = http_open


def fetch(request: urllib.request.Request, timeout: float):
    """urlopen() for addresses that come from outside: http and https only, through the guard if there is one."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        _Through(current.address) if current else urllib.request.ProxyHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.UnknownHandler(),
    ):
        opener.add_handler(handler)
    return opener.open(request, timeout=timeout)


def unpacked(answer) -> bytes:
    """The body of an answer. itch.io keeps some files packed and sends them that way whatever it is asked."""
    packed = answer.headers.get("content-encoding", "identity")
    if packed not in ("identity", "gzip"):
        raise OSError(f"can't unpack {packed}")
    source = gzip.GzipFile(fileobj=answer) if packed == "gzip" else answer
    body = source.read(MOST_IN_ONE_FILE + 1)
    if len(body) > MOST_IN_ONE_FILE:
        raise OSError("the file is too big")
    return body
