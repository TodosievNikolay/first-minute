"""The guarded way out: what a page chosen by a stranger can and can't reach.

Every way of getting at a private address is tried in a real browser twice: without the guard, to know that
the attempt works at all, and with it.
"""

import asyncio
import contextlib
import gzip
import http.client
import io
import re
import socket
import subprocess
import sys
import threading
import urllib.request
from email.message import Message
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

import pytest

from firstminute import guard
from firstminute.browser import Server, launch, visitor
from firstminute.examine import examine
from firstminute.place import CannotOpen
from tests.conftest import GAMES, served

# --- which addresses are public


@pytest.mark.parametrize(
    "address",
    [
        *("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1"),
        *("255.255.255.255", "::1", "::", "fe80::1", "fc00::1", "fdaa::3", "ff02::1", "fec0::1", "2001:db8::1"),
        *("::ffff:10.0.0.1", "::ffff:8.8.8.8", "64:ff9b::a00:1", "2002:a00:1::", "2001:0:4136:e378:8000:63bf:3fff:fdd2"),
    ],
)
def test_addresses_nobody_outside_can_open(address):
    assert not guard.is_public(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "140.82.121.4", "2606:4700::6810:84e5"])
def test_public_addresses(address):
    assert guard.is_public(address)


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/", "http://localhost:8080/", "http://[::1]/", "http://2130706433/", "http://192.168.0.1/"]
)
def test_a_link_into_a_private_network_is_refused(url):
    with pytest.raises(guard.Unreachable):
        asyncio.run(guard.check(url))


def test_one_private_address_among_public_ones_is_never_used(monkeypatch):
    answers = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (a, 80)) for a in ("10.0.0.1", "8.8.8.8", "127.0.0.1")]

    async def ask():
        async def getaddrinfo(*_, **__):
            return answers

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo, raising=False)
        return await guard.look_up("mixed.example", 80)

    assert asyncio.run(ask()) == ["8.8.8.8"]


@pytest.mark.parametrize("port", [22, 25, 0, 445])
def test_only_ports_of_web_servers(port):
    with pytest.raises(guard.Unreachable, match="port"):
        asyncio.run(guard.look_up("8.8.8.8", port))


# --- files fetched without the browser


def answer(body: bytes, encoding: str) -> io.BytesIO:
    a = io.BytesIO(body)
    a.headers = Message()
    a.headers["content-encoding"] = encoding
    return a


def test_a_small_file_that_unpacks_to_a_huge_one_is_dropped(monkeypatch):
    monkeypatch.setattr(guard, "MOST_IN_ONE_FILE", 1000)
    assert guard.unpacked(answer(gzip.compress(bytes(1000)), "gzip")) == bytes(1000)
    with pytest.raises(OSError, match="too big"):
        guard.unpacked(answer(gzip.compress(bytes(100_000)), "gzip"))
    with pytest.raises(OSError, match="too big"):
        guard.unpacked(answer(bytes(1001), "identity"))


@contextlib.contextmanager
def canary():
    """Something private that notes who came by, over TCP and over UDP."""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.send_header("access-control-allow-origin", "*")
            self.send_header("content-length", "6")
            self.end_headers()
            self.wfile.write(b"secret")

        def log_message(self, *_):
            pass

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    done = threading.Event()
    ports = {"<tcp>": server.server_port}
    listeners = []

    def listen(udp: socket.socket, name: str):
        with udp:
            while not done.is_set():
                with contextlib.suppress(OSError):  # nothing came for a while
                    udp.recvfrom(2048)
                    seen.append(name)

    for name in ("stun", "webtransport"):
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("0.0.0.0", 0))
        udp.settimeout(0.2)
        ports[f"<{name}>"] = udp.getsockname()[1]
        listeners.append(threading.Thread(target=listen, args=(udp, name), daemon=True))
        listeners[-1].start()
    yield ports, seen
    done.set()
    for listener in listeners:
        listener.join()
    server.shutdown()


@contextlib.contextmanager
def attacker(target: str):
    """A page a stranger controls. /away sends whoever asks to the target."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            away = self.path.startswith("/away")
            self.send_response(302 if away else 200)
            if away:
                self.send_header("location", f"{target}{self.path}")
            self.send_header("access-control-allow-origin", "*")
            self.send_header("content-type", "text/html")
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_):
            pass

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", server.server_port
    server.shutdown()


def own_address() -> str:
    """This computer on its own network. WebRTC doesn't talk to 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # sends nothing
        return s.getsockname()[0]


ATTEMPTS = {
    "fetch": "fetch('http://127.0.0.1:<tcp>/fetch')",
    "by name": "fetch('http://localhost:<tcp>/by-name')",
    "redirect": "fetch('/away-by-redirect')",
    "picture": "new Image().src = 'http://127.0.0.1:<tcp>/picture'",
    "frame": "document.body.append(Object.assign(document.createElement('iframe'), { src: 'http://127.0.0.1:<tcp>/frame' }))",
    "socket": "new WebSocket('ws://127.0.0.1:<tcp>/socket')",
    "stun": "(async () => { const c = window.kept = new RTCPeerConnection({ iceServers: [{ urls: 'stun:<lan>:<stun>' }] });"
    " c.createDataChannel('x'); await c.setLocalDescription(await c.createOffer()); })()",
    "webtransport": "new WebTransport('https://127.0.0.1:<webtransport>/x')",
    "leave": "location.href = '/away-by-leaving'",
}


async def try_everything(attempts: dict[str, str], page_url: str) -> None:
    async with launch() as browser:

        async def attempt(script: str):
            context = await visitor(browser, 640, 360)
            page = await context.new_page()
            await page.goto(page_url)
            await page.evaluate(f"() => {{ {script}; }}")
            await asyncio.sleep(3)
            await context.close()

        await asyncio.gather(*(attempt(s) for s in attempts.values()))


def attempts_against(ports: dict[str, int]) -> dict[str, str]:
    places = {**ports, "<lan>": own_address()}
    return {name: re.sub(r"<\w+>", lambda m: str(places[m[0]]), script) for name, script in ATTEMPTS.items()}


def test_without_the_guard_a_page_reaches_private_addresses():
    """Else the next test would prove nothing."""
    with canary() as (ports, seen), attacker(f"http://127.0.0.1:{ports['<tcp>']}") as (page, _):
        asyncio.run(try_everything(attempts_against(ports), page))
    over_tcp = {"/fetch", "/by-name", "/away-by-redirect", "/picture", "/frame", "/socket", "/away-by-leaving"}
    assert over_tcp | {"stun", "webtransport"} <= set(seen)


def test_with_the_guard_it_reaches_none():
    async def run(page, port, attempts):
        async with guard.on() as g:
            guard.ours(port)  # stands for the public server the page came from
            await try_everything(attempts, page)
            return g.refused

    with canary() as (ports, seen), attacker(f"http://127.0.0.1:{ports['<tcp>']}") as (page, port):
        refused = asyncio.run(run(page, port, attempts_against(ports)))
    assert seen == []
    assert len([r for r in refused if r.endswith(f":{ports['<tcp>']}")]) >= 7  # they were tried, and stopped at the door


def test_files_fetched_by_the_program_itself_go_the_same_way():
    async def run(url, port):
        async with guard.on() as g:
            guard.ours(port)
            with guard.fetch(urllib.request.Request(f"{url}/plain"), 10) as r:
                plain = r.read()
            with pytest.raises((OSError, http.client.HTTPException)):
                await asyncio.to_thread(guard.fetch, urllib.request.Request(f"{url}/away"), 10)
            async with launch() as browser:
                context = await visitor(browser, 640, 360)
                with pytest.raises(Exception, match="Proxy connection ended"):
                    await context.request.get(f"{url}/away")
            return plain, g.refused

    with canary() as (ports, seen), attacker(f"http://127.0.0.1:{ports['<tcp>']}") as (page, port):
        plain, refused = asyncio.run(run(page, port))
        assert plain == b"ok" and seen == [] and len(refused) >= 2


@pytest.mark.parametrize("url", ["file:///C:/Windows/win.ini", "ftp://127.0.0.1/x"])
def test_only_web_addresses_can_be_fetched(url):
    with pytest.raises(OSError, match="unknown url type"):
        guard.fetch(urllib.request.Request(url), 5)


# --- whole games through the guard


def test_a_game_plays_the_same_through_the_guard(tmp_path):
    async def run(address):
        async with guard.on() as g:
            guard.ours(urlsplit(address).port)
            data = await examine(f"{address}/drawn.html", tmp_path, seconds=5, say=lambda _: None)
            return data, g.refused

    with served(GAMES) as address, pytest.MonkeyPatch.context() as patch:

        async def anything(_):
            pass

        patch.setattr(guard, "check", anything)  # it is on this computer after all
        data, refused = asyncio.run(run(address))
    assert data["playable"] and data["sure"] and refused == []


def test_a_game_without_an_end_is_stopped(tmp_path):
    async def run(address):
        async with guard.on(most_bytes=3_000_000):
            await examine(f"{address}/drawn.html", tmp_path, seconds=5, say=lambda _: None)

    async def here(host, port):
        return ["127.0.0.1"]

    async def anything(_):
        pass

    with served(GAMES) as address, pytest.MonkeyPatch.context() as patch:
        patch.setattr(guard, "check", anything)
        patch.setattr(guard, "look_up", here)
        with pytest.raises(CannotOpen, match="3 MB"):
            asyncio.run(run(address))


def test_the_public_flag_puts_the_guard_up(tmp_path):
    with served(GAMES) as address:
        r = subprocess.run(
            [sys.executable, "-m", "firstminute", f"{address}/drawn.html", "--public", "--out", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert r.returncode == 2 and "inside a private network" in r.stdout
