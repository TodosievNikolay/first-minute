"""The first minute, in real time: a first visit with an empty cache, then a bot that plays.

The bot only uses inputs the scout saw the game answer to. It isn't good. It is a stranger who presses
things, which is who the first minute is for.
"""

import asyncio
import base64
import contextlib
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
from playwright.async_api import Browser, Error

from firstminute.browser import READING, changed, find_buttons, picture, replaced, send_nothing, spots, visitor
from firstminute.scout import AFTER_STEP, AWAY_WORDS, MOVES, PAUSE_KEYS, RUSHING, START_WORDS, WAIT, Act, State

WATCH = (Path(__file__).parent / "watch.js").read_text(encoding="utf-8")
AGAIN_WORDS = re.compile(r"\b(retry|again|restart|replay|respawn|revive|try)\b", re.IGNORECASE)
#: A title with a moving background drifts this far, in percent, from the picture taken of it.
MOVED_ON = 15
#: Two pictures with less in common than this are different places. A loading screen can stand still for long.
NOTHING_LEFT = 0.9
#: The screen counts as standing still after this long without a visible change.
STILL_SECONDS = 3.0


@dataclass
class Moment:
    """Something that happened, with the second it happened at."""

    at: float
    kind: str  # step | input | stuck | out | back | error
    text: str
    until: float | None = None


@dataclass
class Session:
    seconds: float = 0
    ready_at: float | None = None  # files in and a picture on the screen
    playing_at: float | None = None  # the bot was in control
    moments: list[Moment] = field(default_factory=list)
    pictures: list[tuple[float, bytes]] = field(default_factory=list)
    frames: list[tuple[float, float]] = field(default_factory=list)  # (second, milliseconds since the last frame)
    downloads: list[dict] = field(default_factory=list)
    held: list[str] = field(default_factory=list)  # where the game wanted to send something; the bot didn't let it
    errors: list[tuple[float, str]] = field(default_factory=list)
    keys_let_through: list[str] = field(default_factory=list)
    popups: list[str] = field(default_factory=list)
    sounds: int = 0
    graphics: str | None = None

    @property
    def drawn_by_processor(self) -> bool:
        return any(name in (self.graphics or "") for name in ("SwiftShader", "llvmpipe", "Basic Render"))


GRAPHICS = """() => {
  const g = document.createElement('canvas').getContext('webgl');
  const e = g && g.getExtension('WEBGL_debug_renderer_info');
  return e ? g.getParameter(e.UNMASKED_RENDERER_WEBGL) : null;
}"""


class Player:
    def __init__(self, browser: Browser, url: str, states: list[State], *, width=1280, height=720, seconds=40, seed=1):
        self.browser, self.url, self.states, self.seconds = browser, url, states, seconds
        self.random = random.Random(seed)
        self.out = Session()
        self.width, self.height = width, height
        self.stills = [picture(s.still) for s in states]
        self.active = False  # the bot's hands are on the controls
        self.last: Moment | None = None  # when it last lost the game, and how often it tried in vain since
        self.rounds = 0

    def now(self) -> float:
        return time.monotonic() - self.began

    def note(self, kind: str, text: str) -> Moment:
        moment = Moment(round(self.now(), 2), kind, text)
        self.out.moments.append(moment)
        return moment

    async def run(self) -> Session:
        context = await visitor(self.browser, self.width, self.height)
        await context.add_init_script(f"({WATCH})()")
        await send_nothing(context, self.out.held)
        self.page = page = await context.new_page()
        self.cdp = cdp = await context.new_cdp_session(page)
        self.began = time.monotonic()
        out = self.out
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
        page.on("pageerror", lambda e: out.errors.append((round(self.now(), 2), str(e).split("\n")[0][:300])))
        page.on("crash", lambda _: self.note("crash", "the browser tab with the game crashed"))
        self._record_downloads(cdp)
        await cdp.send("Network.enable")
        await self._record_pictures(cdp)
        try:
            await page.goto(self.url, wait_until="load", timeout=45_000)
            await self._settle()
            out.ready_at = round(self.now(), 2)
            await self._walk(self.states[-1].path)
            out.playing_at = round(self.now(), 2)
            try:
                await self._play()
                await self._collect(page)
            except Error:
                if not any(m.kind == "crash" for m in out.moments):
                    raise
            out.seconds = round(self.now(), 2)
        finally:
            await context.close()
        return out

    # ---------------------------------------------------------------- recording

    def _record_downloads(self, cdp) -> None:
        items: dict[str, dict] = {}
        out = self.out

        def sent(e):
            url = e["request"]["url"]
            # The browser asks for the tab's icon by itself, and nobody hears how that ends.
            if url.startswith("http") and e["request"]["method"] in READING and not url.endswith("/favicon.ico"):
                items[e["requestId"]] = item = {
                    "url": url,
                    "host": urlsplit(url).netloc,
                    "type": e.get("type", ""),
                    "at": round(self.now(), 2),
                    "bytes": 0,
                    "status": None,
                    "failed": None,
                }
                out.downloads.append(item)

        def on(name, change):
            def handle(e):
                item = items.get(e["requestId"])
                if item is not None:
                    change(item, e)

            cdp.on(name, handle)

        cdp.on("Network.requestWillBeSent", sent)
        on("Network.responseReceived", lambda i, e: i.update(status=e["response"]["status"]))
        on("Network.loadingFinished", lambda i, e: i.update(bytes=e["encodedDataLength"]))
        on("Network.loadingFailed", lambda i, e: i.update(failed=e.get("errorText")) if not e.get("canceled") else None)

    async def _record_pictures(self, cdp) -> None:
        acknowledging: set[asyncio.Future] = set()

        def arrived(e):
            # A task nobody holds on to may be thrown away before it has run.
            task = asyncio.ensure_future(self._acknowledge(e["sessionId"]))
            acknowledging.add(task)
            task.add_done_callback(acknowledging.discard)
            self.latest = (round(self.now(), 2), base64.b64decode(e["data"]))
            if not self.out.pictures or self.latest[0] - self.out.pictures[-1][0] >= 0.12:  # eight a second is plenty
                self.out.pictures.append(self.latest)

        cdp.on("Page.screencastFrame", arrived)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 55, "maxWidth": 640, "maxHeight": 640})

    def _see(self) -> np.ndarray:
        """What is on the screen now. The browser sends nothing while the screen stands still, so the last
        picture of a burst has to be kept even if it came too soon after the one before."""
        if self.latest is not self.out.pictures[-1]:
            self.out.pictures.append(self.latest)
        return picture(self.latest[1], self.stills[0])

    async def _acknowledge(self, session_id) -> None:
        with contextlib.suppress(Error):
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": session_id})

    async def _collect(self, page) -> None:
        for frame in page.frames:
            try:
                w = await frame.evaluate("() => window.__watch ? { ...__watch, origin: performance.timeOrigin } : null")
            except Error:
                continue
            if not w:
                continue
            self.out.sounds += w["sounds"]
            self.out.popups += w["popups"]
            self.out.keys_let_through += [k for k, stopped in w["keys"].items() if not stopped]
            offset = self.now() - await frame.evaluate("() => performance.now()") / 1000
            if len(w["frames"]) > len(self.out.frames):
                self.out.frames = [(round(t / 1000 + offset, 2), ms) for t, ms in w["frames"]]
        self.out.graphics = await page.evaluate(GRAPHICS)

    # ---------------------------------------------------------------- hands

    async def _settle(self) -> None:
        """Wait until nothing more is downloading, as a player waits for a loading bar."""
        until = self.now() + 25
        while self.now() < until:
            busy = [d for d in self.out.downloads if d["status"] is None and d["failed"] is None]
            newest = max((d["at"] for d in self.out.downloads), default=0)
            if not busy and self.now() - newest > 0.8:
                return
            await asyncio.sleep(0.1)

    async def _do(self, act: Act) -> None:
        if act.kind == "wait":
            await asyncio.sleep(WAIT / 60)
            return
        if act.kind == "key":
            await self.page.keyboard.press(act.code, delay=70)
            return
        x, y = act.x * self.width, act.y * self.height
        if act.kind == "button":
            match = next((b for b in await find_buttons(self.page) if b["text"] == act.code), None)
            x, y = (match["x"], match["y"]) if match else (x, y)
        await self.page.mouse.click(x, y, delay=70)

    async def _walk(self, path: list[Act]) -> None:
        for i, act in enumerate(path):
            # Real files take real time. A press that lands on the loading screen is lost.
            shown = await self._until_it_shows(i, 40 if i == 0 else 5)
            if i == 0:
                self.out.ready_at = round(shown, 2)
            self.note("step", str(act))
            await self._do(act)
            await asyncio.sleep(AFTER_STEP / 60)
            if act.kind != "wait" and self._shows(i) and not self._shows(i + 1):
                await self._do(act)
                await asyncio.sleep(AFTER_STEP / 60)
        await self._until_it_shows(len(self.stills) - 1, 3)

    def _shows(self, i: int, here: np.ndarray | None = None) -> bool:
        """Is this the i-th screen of the way in? It may have moved on by itself since the scout saw it."""
        here = self._see() if here is None else here
        off = changed(self.stills[i], here)
        return off <= max(MOVED_ON, min(2 * self.states[i].ambient, 40)) and replaced(self.stills[i], here) < 0.3

    async def _until_it_shows(self, i: int, longest: float) -> float:
        """Wait for the i-th screen. The second in which it was there."""
        until = self.now() + longest
        before, since = None, self.now()
        past: list[tuple[float, np.ndarray]] = []
        flying = None
        while self.now() < until:
            if self.out.pictures:
                here = self._see()
                if self._shows(i, here):
                    return self.now()
                if self.states[i].ambient >= RUSHING:
                    # A camera that flies about never shows the same picture again. But it does keep flying, and
                    # a loading screen doesn't. Two seconds of it: a single cut looks the same for one.
                    past = [p for p in past if self.now() - p[0] < 1.3] + [(self.now(), here)]
                    moves = changed(past[0][1], here) >= self.states[i].ambient / 4
                    flying = (flying or self.now()) if moves else None
                    if flying and self.now() - flying > 2:
                        return flying
                moved = before is None or changed(before, here) > max(3, min(2 * self.states[i].ambient, 40))
                if moved or replaced(self.stills[i], here) >= NOTHING_LEFT:
                    before, since = here, self.now()
                elif self.now() - since > 4:
                    return since  # not the picture the scout saw, but close to it: a title that differs every time
            await asyncio.sleep(0.2)
        return self.now()

    def _useful(self) -> tuple[list[str], list[str], bool]:
        good = [a for a in self.states[-1].answers if a.seen and a.back_to is None and not a.navigated and not a.pauses]
        moves = [a.act.code for a in good if a.act.kind == "key" and a.act.code in MOVES]
        deeds = [
            a.act.code
            for a in good
            if a.act.kind == "key" and a.act.code not in MOVES and a.act.code not in PAUSE_KEYS and not a.new_screen
        ]
        clicks = any(a.act.kind == "click" and not a.new_screen for a in good)
        deeds += [a.act.code for a in self.states[-1].clock]
        self.targets = [(a.act.x, a.act.y) for a in good if a.act.kind == "click" and not a.new_screen]
        return moves, deeds, clicks

    async def _play(self) -> None:
        moves, deeds, clicks = self._useful()
        end = self.now() + self.seconds
        self.active = True
        hands = [asyncio.create_task(self._watch_screen(end))]
        if moves:
            hands.append(asyncio.create_task(self._hold(moves, end, 0.15, 0.9, 0.05, 0.3)))
        if deeds:
            rest = (1, 4) if self.states[-1].clock else (0.15, 0.8)  # a clock is there to be watched
            hands.append(asyncio.create_task(self._hold(deeds, end, 0.05, 0.25, *rest)))
        if clicks:
            hands.append(asyncio.create_task(self._click_about(end)))
        await asyncio.gather(*hands)

    async def _hold(self, keys: list[str], end: float, short: float, long: float, rest: float, longest_rest: float):
        while self.now() < end:
            if not self.active:
                await asyncio.sleep(0.1)
                continue
            key = self.random.choice(keys)
            press = self.note("input", str(Act("key", key)))
            await self.page.keyboard.down(key)
            await asyncio.sleep(self.random.uniform(short, long))
            await self.page.keyboard.up(key)
            press.until = round(self.now(), 2)
            await asyncio.sleep(self.random.uniform(rest, longest_rest))

    async def _click_about(self, end: float) -> None:
        """Click where something just moved, which is what a stranger's eye goes to."""
        while self.now() < end:
            if self.active:
                known = self.random.choice(self.targets) if self.random.random() < 0.4 else None
                x, y = known or self._where_it_moves() or (self.random.uniform(0.15, 0.85), self.random.uniform(0.2, 0.8))
                await self.page.mouse.move(x * self.width, y * self.height, steps=4)
                press = self.note("input", f"click at {x:.0%}, {y:.0%}")
                await self.page.mouse.down()
                await asyncio.sleep(0.06)
                await self.page.mouse.up()
                press.until = round(self.now(), 2)
            await asyncio.sleep(self.random.uniform(0.25, 0.8))

    def _where_it_moves(self) -> tuple[float, float] | None:
        if len(self.out.pictures) < 3 or self.random.random() < 0.25:
            return None
        a, b = (picture(self.out.pictures[i][1]) for i in (-3, -1))
        if a.shape != b.shape:
            return None
        moved = np.abs(a - b).max(axis=2) > 40
        if not 0.0002 < moved.mean() < 0.2:
            return None
        ys, xs = np.nonzero(moved)
        i = self.random.randrange(len(xs))
        return (xs[i] / moved.shape[1], ys[i] / moved.shape[0])

    # ---------------------------------------------------------------- eyes

    async def _watch_screen(self, end: float) -> None:
        """Notice when the bot is no longer in the game, and get it back the way a player would."""
        in_game = set(self.states[-1].buttons)
        before, since = None, self.now()
        while self.now() < end:
            await asyncio.sleep(0.5)
            if not self.out.pictures:
                continue
            here = self._see()
            if before is None or changed(before, here) > 0.05:
                before, since = here, self.now()
            off = changed(self.stills[-1], here)
            earlier = next((i for i, s in enumerate(self.stills[:-1]) if self._shows(i, here) and changed(s, here) < off / 2), None)
            offer = next(
                (
                    b
                    for b in await find_buttons(self.page)
                    if b["text"]
                    and b["text"] not in in_game
                    and not b["link"]
                    and not b["field"]
                    and not AWAY_WORDS.search(b["text"])
                    and (AGAIN_WORDS.search(b["text"]) or START_WORDS.search(b["text"]))
                ),
                None,
            )
            still = self.now() - since >= STILL_SECONDS
            if earlier is None and offer is None and not still:
                continue
            await self._get_back(earlier, offer, since)
            before, since = None, self.now()

    async def _get_back(self, earlier: int | None, offer: dict | None, since: float) -> None:
        self.active = False
        if offer:
            left = self.note("out", f"the game stopped and offered “{offer['text']}”")
            ways = [[Act("button", offer["text"], offer["x"] / self.width, offer["y"] / self.height)]]
        elif earlier is not None:
            place = "the first screen" if earlier == 0 else f"the screen after {self.states[earlier].path[-1]}"
            left = self.note("out", f"the game went back to {place}")
            ways = [self.states[-1].path[earlier:]]
        else:
            left = next((m for m in self.out.moments if m.kind == "stuck" and m.until is None), None)
            if left is None:
                left = self.note("stuck", "nothing on the screen changed, whatever the bot pressed")
                left.at = round(since, 2)
            ways = []
        # A dead end: try what a player would try, one thing at a time.
        ways += [[Act("click")], [Act("key", "Enter")], [Act("key", "Space")], *([a] for a in self.states[-1].path if a.kind == "key")]
        drawn = [[Act("click", "", round(x, 3), round(y, 3))] for x, y, _, _ in spots(self._see())]
        # What didn't help the last time won't help now either: on to the less likely ones.
        self.rounds = self.rounds + 1 if left.kind == "stuck" and left is self.last else 0
        self.last = left
        drawn = drawn[6 * self.rounds :][:6] or drawn[:6]
        ways = [*drawn[:2], *ways, *drawn[2:]] if left.kind == "stuck" else [*ways, *drawn]
        ways.append([Act("key", "Escape")])
        for way in ways:
            was = self._see()
            for act in way:
                await self._do(act)
                await asyncio.sleep(1.2 if act.kind != "wait" else 0)
            if changed(was, self._see()) > 1:
                left.until = round(self.now(), 2)
                self.note("back", " → ".join(str(a) for a in way))
                break
        self.active = True
