"""Starting a browser, and pages whose time we control."""

import asyncio
import base64
import contextlib
import io
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image
from playwright.async_api import Browser, BrowserContext, Error, Page, async_playwright

from firstminute import guard

CLOCK = (Path(__file__).parent / "clock.js").read_text(encoding="utf-8")
UNSEEN = (Path(__file__).parent / "unseen.js").read_text(encoding="utf-8")
ARGS = [
    "--enable-unsafe-swiftshader",
    "--mute-audio",
    "--autoplay-policy=no-user-gesture-required",
    "--force-color-profile=srgb",
    "--disable-features=LocalNetworkAccessChecks",  # big files come from this computer, see Shelf
]
#: Differences between two pictures are measured at this width.
MEASURE_WIDTH = 640


def no_graphics_card() -> bool:
    return bool(os.environ.get("FIRSTMINUTE_NO_GRAPHICS_CARD"))


@contextlib.asynccontextmanager
async def launch() -> AsyncIterator[Browser]:
    """An installed Chrome or Edge, else Playwright's own Chromium. FIRSTMINUTE_BROWSER picks a file.

    FIRSTMINUTE_NO_GRAPHICS_CARD is for servers: told so, the browser draws flat pages the quick way and only
    imitates a graphics card for WebGL. Imitating one for everything takes many times longer.

    The browser's own sandbox is on: the game is somebody else's program. Some Linux systems don't let it
    start that way. Then it goes without, except where strangers choose the game.
    """
    async with async_playwright() as p:
        path = os.environ.get("FIRSTMINUTE_BROWSER")
        ways = [{"executable_path": path}] if path else [{"channel": "chrome"}, {"channel": "msedge"}, {}]
        args = ARGS + ["--disable-gpu"] * no_graphics_card()
        options = [{**way, "args": args, "chromium_sandbox": True} for way in ways]
        if guard.current:
            for o in options:
                o |= {"args": args + guard.BROWSER_ARGS, "proxy": {"server": guard.current.address}}
        else:
            options += [{**o, "chromium_sandbox": False} for o in options]
        problem = None
        for option in options:
            try:
                browser = await p.chromium.launch(**option)
                break
            except Error as e:
                problem = e
        else:
            raise RuntimeError(f"no Chromium browser could be started: {problem}")
        try:
            yield browser
        finally:
            await browser.close()


async def visitor(browser: Browser, width: int, height: int) -> BrowserContext:
    """A browser window that has never been anywhere. It keeps no downloads: a page can start those by itself."""
    return await browser.new_context(viewport={"width": width, "height": height}, service_workers="block", accept_downloads=False)


def picture(data: bytes, like: np.ndarray | None = None) -> np.ndarray:
    """A screenshot as an array, at the width differences are measured at, or at the size of another picture."""
    img = Image.open(io.BytesIO(data)).convert("RGB")
    size = (MEASURE_WIDTH, round(img.height * MEASURE_WIDTH / img.width)) if like is None else (like.shape[1], like.shape[0])
    if img.size != size:
        img = img.resize(size, Image.Resampling.BOX)
    return np.asarray(img, dtype=np.int16)


def changed(a: np.ndarray, b: np.ndarray, threshold: int = 24) -> float:
    """The share of the screen, in percent, where two pictures differ visibly."""
    return float((np.abs(a - b).max(axis=2) > threshold).mean() * 100)


def replaced(a: np.ndarray, b: np.ndarray, threshold: int = 24) -> float:
    """How much of what is drawn on two pictures differs, 0 to 1. A menu on black that becomes a level on
    black changes few pixels, yet nothing of it is left."""

    def drawn(p: np.ndarray) -> np.ndarray:
        coarse = (p >> 4) @ np.array([256, 16, 1], dtype=np.int16)
        background = np.bincount(coarse.ravel(), minlength=4096).argmax()
        return coarse != background

    both = drawn(a) | drawn(b)
    if not both.any():
        return 0.0
    return float(((np.abs(a - b).max(axis=2) > threshold) & both).sum() / both.sum())


def spots(p: np.ndarray) -> list[tuple[float, float, float, float]]:
    """Things on the picture that could be buttons: words or boxes with calmer surroundings.

    Centre and size as fractions of the screen, the most button-like first. Most engines draw their
    buttons on a canvas, where the page's own elements say nothing about them.
    """
    cell = 8
    rows, cols = p.shape[0] // cell, p.shape[1] // cell
    down = np.abs(np.diff(p, axis=0, prepend=p[:1])).max(axis=2)
    right = np.abs(np.diff(p, axis=1, prepend=p[:, :1])).max(axis=2)
    edge = np.maximum(down, right)[: rows * cell, : cols * cell]
    found: list[tuple[float, float, float, float]] = []
    for strength in (110, 40):  # strong edges first: weak ones run together on a painted background
        busy = (edge > strength).reshape(rows, cell, cols, cell).any(axis=(1, 3))
        near = np.pad(busy, ((0, 0), (1, 1)))
        busy |= near[:, :-2] & near[:, 2:]  # the gaps between words
        for y, x, h, w in _patches(busy):
            w, h = w / cols, h / rows
            if 0.03 <= w <= 0.92 and 0.015 <= h <= 0.3 and w * h <= 0.2:
                found.append((x / cols + w / 2, y / rows + h / 2, w, h))
    aspect = p.shape[1] / p.shape[0]

    def rank(s) -> float:
        x, y, w, h = s
        shape = w * aspect / h  # buttons are wider than tall
        return (abs(x - 0.5) > 0.12) * 0.5 + (not 1.3 <= shape <= 12) * 0.7 + (y < 0.33) * 0.5 - min(w * h, 0.04) * 10

    distinct: list[tuple[float, float, float, float]] = []
    for s in sorted(found, key=rank):
        if all(abs(s[0] - d[0]) > 0.04 or abs(s[1] - d[1]) > 0.03 for d in distinct):
            distinct.append(s)
    return distinct


def _patches(grid: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Connected areas of a grid as (top, left, height, width)."""
    left = {(int(y), int(x)) for y, x in np.argwhere(grid)}
    boxes = []
    while left:
        todo = [left.pop()]
        top, bottom, west, east = todo[0][0], todo[0][0], todo[0][1], todo[0][1]
        while todo:
            y, x = todo.pop()
            top, bottom, west, east = min(top, y), max(bottom, y), min(west, x), max(east, x)
            for near in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if near in left:
                    left.remove(near)
                    todo.append(near)
        boxes.append((top, west, bottom - top + 1, east - west + 1))
    return boxes


#: Things a mouse can press, with the text a player would read on them.
FIND_BUTTONS = r"""
() => {
  const seen = [];
  const typed = (el) => el.matches('textarea, input:not([type])')
    || el.matches(['text', 'email', 'password', 'search', 'number'].map((t) => `input[type=${t}]`).join());
  const hot = (el) => el.matches('button, a[href], input[type=button], input[type=submit], [role=button], [onclick]')
    || (getComputedStyle(el).cursor === 'pointer' && getComputedStyle(el.parentElement ?? el).cursor !== 'pointer');
  for (const el of document.querySelectorAll('body *')) {
    if (el instanceof HTMLCanvasElement || !(typed(el) || hot(el))) continue;
    const r = el.getBoundingClientRect();
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    if (r.width < 8 || r.height < 8 || x < 0 || y < 0 || x > innerWidth || y > innerHeight) continue;
    const top = document.elementFromPoint(x, y);
    if (!top || !(el.contains(top) || top.contains(el))) continue;
    if (el.disabled || Number(getComputedStyle(el).opacity) < 0.1) continue;
    if (typed(el)) {
      if (el.readOnly || el.value) continue;  // nothing the player has to fill in
      const text = el.placeholder || el.getAttribute('aria-label') || el.labels?.[0]?.innerText || 'a text field';
      seen.push({ text, x, y, area: 0, link: null, field: true });
      continue;
    }
    const text = (el.innerText || el.value || el.getAttribute('aria-label') || el.title || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    seen.push({ text, x, y, area: r.width * r.height, link: el.matches('a[href]') ? el.href : null, field: false });
  }
  return seen;
}
"""


READING = ("GET", "HEAD", "OPTIONS")


async def send_nothing(context, held: list[str] | None = None) -> None:
    """The page may load files and nothing else. The bot presses things without knowing what they do: no
    score, statistic, player name or multiplayer connection of its may reach other people."""
    held = [] if held is None else held

    async def look_at(route) -> None:
        try:
            if route.request.method in READING:
                await route.fallback()
            else:
                held.append(route.request.url)
                await route.abort()
        except Error:
            pass  # the page closed first

    await context.route(lambda _: True, look_at)
    await context.route_web_socket(lambda _: True, lambda ws: held.append(ws.url))


class ClockedPage:
    """A page in which time only moves when step() is called, so two runs are the same until an input."""

    def __init__(self, page: Page, cdp):
        self.page = page
        self.cdp = cdp
        self.traffic = Traffic(page)

    @classmethod
    async def open(
        cls,
        browser: Browser,
        url: str,
        *,
        width=1280,
        height=720,
        seed=1,
        files: "Files | None" = None,
        before: str = "",
    ) -> "ClockedPage":
        context = await visitor(browser, width, height)
        await context.add_init_script(f"({CLOCK})({seed})")
        if no_graphics_card():
            await context.add_init_script(UNSEEN)
        if before:
            await context.add_init_script(before)
        await send_nothing(context)
        if files:
            await files.attach(context)
        page = await context.new_page()
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
        self = cls(page, await context.new_cdp_session(page))
        await page.goto(url, wait_until="load", timeout=45_000)
        return self

    async def close(self) -> None:
        await self.page.context.close()

    async def warm_up(self, frames: int) -> None:
        """Run the title screen in, holding the clock while files arrive, so every run loads alike."""
        while True:
            before = self.traffic.started
            await self.traffic.quiet()
            await self.everywhere("() => 0")  # answers only once the page has finished what it was doing
            await self.traffic.quiet()
            if self.traffic.started == before:
                break
        await self.settle(frames)

    async def settle(self, frames: int) -> None:
        """Let time pass, and again if that made the game load something: a level, or the game itself."""
        for _ in range(6):
            before = self.traffic.started
            await self.step(frames)
            await self.traffic.quiet(0.15)
            await self.everywhere("() => window.__tf ? __tf.loaded() : null")
            if self.traffic.started == before:
                return

    async def everywhere(self, script: str, arg=None) -> list:
        """Games are often in an iframe, and every frame has a clock of its own."""

        async def one(frame):
            try:
                return await frame.evaluate(script, arg)
            except Error:
                return None  # the frame went away or never ran our clock

        return await asyncio.gather(*(one(f) for f in self.page.frames))

    async def step(self, frames: int) -> None:
        await self.everywhere("n => window.__tf ? __tf.step(n) : null", frames)

    async def shot(self) -> bytes:
        await self.everywhere("() => window.__tf ? __tf.painted() : null")
        result = await self.cdp.send("Page.captureScreenshot", {"format": "png", "optimizeForSpeed": True})
        return base64.b64decode(result["data"])

    async def sounds(self) -> int:
        return sum(n or 0 for n in await self.everywhere("() => window.__tf ? __tf.sounds.length : 0"))

    async def buttons(self) -> list[dict]:
        return await find_buttons(self.page)


class Files:
    """Keeps the game's files after they were downloaded once, however many times the game is started.

    Dozens of runs then cost the game's server one visit, and every run gets its files at once.
    """

    def __init__(self):
        self.kept: dict[str, tuple[int, dict, bytes]] = {}
        self.missed: set[str] = set()  # too big for the browser to hand over
        self.saving: set[asyncio.Task] = set()
        self.fetching: dict[str, asyncio.Task] = {}
        self.shelf: Shelf | None = None

    @property
    def megabytes(self) -> float:
        return sum(len(body) for _, _, body in self.kept.values()) / 1e6

    async def attach(self, context) -> None:
        if self.kept:
            await context.route("**/*", self._serve)
        else:
            context.on("requestfinished", self._begin)

    def _begin(self, request) -> None:
        task = asyncio.ensure_future(self._keep(request))
        self.saving.add(task)
        task.add_done_callback(self.saving.discard)

    async def complete(self, context) -> None:
        """Fetch once more what the browser didn't hand over, so that no later start asks for it again."""
        while self.saving:
            await asyncio.gather(*self.saving, return_exceptions=True)
        for url in self.missed:
            response = await context.request.get(url, timeout=180_000)
            self.kept[url] = (response.status, self._headers(response.headers), await response.body())

    @staticmethod
    def _headers(headers: dict) -> dict:
        skip = {"content-encoding", "content-length", "transfer-encoding"}  # the body is already unpacked
        return {k: v for k, v in headers.items() if k.lower() not in skip}

    async def _keep(self, request) -> None:
        if request.method != "GET" or request.url in self.kept or not request.url.startswith("http"):
            return
        try:
            response = await request.response()
            if response is None or response.status not in (200, 404):
                return
            self.kept[request.url] = (response.status, self._headers(response.headers), await response.body())
        except Error:
            self.missed.add(request.url)

    async def _serve(self, route) -> None:
        request = route.request
        if request.method == "GET" and request.url not in self.kept and request.resource_type in self.TYPES:
            # New to every run at this point, and all of them ask at once: one fetches, the others wait.
            if request.url not in self.fetching:
                self.fetching[request.url] = asyncio.ensure_future(self._fetch(request))
            await asyncio.wait([self.fetching[request.url]])
        kept = self.kept.get(request.url) if request.method == "GET" else None
        try:
            if kept and len(kept[2]) > Shelf.FROM:
                self.shelf = self.shelf or Shelf(self.kept)
                await route.fulfill(
                    status=307, headers={"location": self.shelf.address(route.request.url), "access-control-allow-origin": "*"}
                )
            elif kept:
                await route.fulfill(status=kept[0], headers=kept[1], body=kept[2])
            else:
                await route.fallback()
        except Error:
            pass  # the page closed first

    TYPES = frozenset({"document", "script", "stylesheet", "image", "media", "font", "fetch", "xhr", "manifest", "texttrack", "other"})

    async def _fetch(self, request) -> None:
        try:
            # Not through the page: it may close before the others have their copy.
            answer = await asyncio.to_thread(_get, request.url, dict(request.headers))
        except OSError:
            self.fetching.pop(request.url, None)  # let the browser try by itself
            return
        self.kept[request.url] = (answer[0], self._headers(answer[1]), answer[2])


def _get(url: str, headers: dict) -> tuple[int, dict, bytes]:
    if not url.startswith("http"):
        raise OSError("not a file on a server")
    plain = {k: v for k, v in headers.items() if k.lower() not in ("accept-encoding", "host", "range")}
    try:
        with guard.fetch(urllib.request.Request(url, headers=plain), timeout=60) as r:
            return r.status, dict(r.headers), guard.unpacked(r)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        return 404, dict(e.headers), guard.unpacked(e)


class Server(ThreadingHTTPServer):
    """Python's own lets 5 connections wait and turns the others away. Eight pages that start at once are more."""

    request_queue_size = 128


class Shelf:
    """Serves big files from this computer. Handing 100 MB to the browser as an intercepted answer kills it."""

    FROM = 4_000_000

    def __init__(self, kept: dict[str, tuple[int, dict, bytes]]):
        self.urls: list[str] = []
        shelf = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                number = self.path.strip("/")
                if not number.isdigit() or int(number) >= len(shelf.urls):
                    self.send_error(404)
                    return
                status, headers, body = kept[shelf.urls[int(number)]]
                self.send_response(status)
                self.send_header("content-type", {k.lower(): v for k, v in headers.items()}.get("content-type", "application/octet-stream"))
                self.send_header("content-length", str(len(body)))
                self.send_header("access-control-allow-origin", "*")
                self.send_header("cross-origin-resource-policy", "cross-origin")
                self.end_headers()
                with contextlib.suppress(OSError):  # the page closed first
                    self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        guard.ours(self.server.server_port)
        self.server.handle_error = lambda *_: None  # a page that closed in the middle of a file is nothing to print
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def address(self, url: str) -> str:
        if url not in self.urls:
            self.urls.append(url)
        return f"http://127.0.0.1:{self.server.server_port}/{self.urls.index(url)}"


class Traffic:
    """What a page is still downloading."""

    def __init__(self, page: Page):
        self.started = 0
        self.open: set = set()
        self.last = time.monotonic()
        page.on("request", self._begin)
        page.on("requestfinished", self._end)
        page.on("requestfailed", self._end)

    def _begin(self, request) -> None:
        self.started += 1
        self.open.add(request)
        self.last = time.monotonic()

    def _end(self, request) -> None:
        self.open.discard(request)
        self.last = time.monotonic()

    async def quiet(self, seconds: float = 0.3, at_most: float = 20) -> None:
        until = time.monotonic() + at_most
        while time.monotonic() < until and (self.open or time.monotonic() - self.last < seconds):
            await asyncio.sleep(0.03)


async def find_buttons(page: Page) -> list[dict]:
    found = []
    for frame in page.frames:
        try:
            box = {"x": 0, "y": 0}
            if frame != page.main_frame:
                box = await (await frame.frame_element()).bounding_box()
            for b in await frame.evaluate(FIND_BUTTONS):
                found.append({**b, "x": b["x"] + box["x"], "y": b["y"] + box["y"]})
        except (Error, TypeError):
            continue
    return found
