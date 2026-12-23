"""Finding the way into a game nobody explained, and which inputs it answers to.

Every try is a fresh load from the same seed, on a clock we control. One run does nothing; the others
do one thing each. What differs from the quiet run was caused by that one thing.
"""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, fields
from itertools import pairwise
from urllib.parse import urlsplit

import numpy as np
from playwright.async_api import Browser, Error

from firstminute.browser import ClockedPage, Files, changed, picture, replaced, spots

MOVES = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "KeyA", "KeyD", "KeyW", "KeyS"]
DEEDS = ["Space", "Enter", "ShiftLeft", "KeyZ", "KeyX", "KeyE", "Escape", "KeyP"]
#: Pressed to pause. Never a way in: a pause menu looks like progress and isn't.
PAUSE_KEYS = {"Escape", "KeyP"}
#: Enough to tell a menu from the game. The other keys are only tried once the game is reached.
FIRST_KEYS = ["ArrowLeft", "ArrowRight", "Space", "Enter"]
#: Frames after the input at which a picture is taken.
SAMPLES = [1, 2, 3, 4, 6, 8, 12, 18, 24, 36, 60]
HOLD = 24
WARMUP = 120
AFTER_STEP = 90
#: A change smaller than this share of the screen, in percent, isn't an answer a player could see.
VISIBLE = 0.02
#: A change this big that stays is another screen: a menu closed, a level began.
NEW_SCREEN = 25.0
#: Or a smaller one that leaves almost nothing of what was drawn (menus on a plain background), or that
#: touches this share of the screen's tiles. What a player's own move changes is small or in one place.
REPLACED = (4.0, 0.65)
SPREAD = (1.5, 0.25)
#: What one button does in a game stays in one place: a jump, a shot.
LOCAL = 0.15
#: A click has to do more than this, in percent: pages around a game light up their own icons when clicked.
CLICKED = 1.0
#: A screen that changes this much by itself, in percent, may be an intro: wait before searching it.
RESTLESS = 1.0
#: A world that runs past the player by itself changes this much of the screen, in percent.
RUSHING = 10.0
#: An effect that keeps changing in this many of 7 moments is a movement. A mark in a menu jumps once.
FLOWS = 4
MAX_DEPTH = 7
#: Seconds after which no new idea is started. Engines that compile for seconds at every start need a limit.
PATIENCE = 200
#: Further screens looked at once something works, in case it was a menu that looks like a game.
DOUBTS = 6
#: Games bigger than this, in megabytes, are started half as many at a time.
HEAVY = 60
#: Things on the picture that are clicked, in case they are buttons drawn by the game.
PROBES = 8
#: How long to watch when nothing answers: a countdown or an intro may be running.
WAIT = 270
#: Two pictures closer than this, in percent, show the same screen.
SAME_SCREEN = 2.0
#: Where hardly anything moves by itself, less is enough: two pages of a story differ in a few words. The limit is
#: this, or this many times what the screen changes with nobody playing.
SAME_CALM_SCREEN = (1.0, 3)

START_WORDS = re.compile(
    r"\b(play|start|begin|new game|continue|resume|go|launch|enter|next|ok|okay|ready|skip|level 1|race|"
    r"fight|run|tap|click|got it|let'?s|close|accept|easy|normal|solo|single)\b|[▶►]",
    re.IGNORECASE,
)
AWAY_WORDS = re.compile(
    r"\b(settings?|options?|credits?|about|github|share|tweet|discord|sign|log ?in|download|sound|music|mute|"
    r"fullscreen|language|pause|menu|quit|exit|leaderboard|achievements?|trophies|stats|statistics|garage|collection|codex|"
    r"shop|store|reset|delete|upload|help|how to|"
    # Other people are there, and the bot would walk in on them dozens of times.
    r"online|multiplayer|multi|co-?op|pvp|versus|vs|friends?|host|join|invite|lobby|room|chat|"
    r"submit|send|donate|buy|support|wishlist|feedback|email|subscribe|"
    r"guide|manual|rules|setup|lab|accessibility|contrast|text size)\b|(\boff|:\s*on)\W*$",  # the last: a switch
    re.IGNORECASE,
)
LEVEL_WORDS = re.compile(r"^\W*(level|stage|chapter|world|day|wave|puzzle)?\W*\d+\W*$", re.IGNORECASE)


@dataclass(frozen=True)
class Act:
    """One thing a player can do. Clicks are fractions of the screen, so they work at any size."""

    kind: str  # key | click | button | move | wait
    code: str = ""
    x: float = 0.5
    y: float = 0.5

    def __str__(self) -> str:
        if self.kind == "key":
            if self.code.startswith("Arrow"):
                return self.code.removeprefix("Arrow") + " arrow"
            return {"ShiftLeft": "Shift", "Escape": "Esc"}.get(self.code, self.code.removeprefix("Key"))
        if self.kind == "button":
            return f"“{self.code}”"
        if self.kind == "move":
            return "moving the mouse"
        if self.kind == "wait":
            return f"waiting {WAIT / 60:.1f} s"
        return "a click in the middle" if (self.x, self.y) == (0.5, 0.5) else f"a click at {self.x:.0%}, {self.y:.0%}"


@dataclass
class Answer:
    act: Act
    first_frame: int | None = None  # first picture on which something changed
    peak: float = 0.0  # biggest change within 12 frames of the first, % of the screen
    end: float = 0.0  # still changed 60 frames later, % of the screen
    sound: bool = False
    navigated: bool = False
    back_to: int | None = None  # it threw the player back to this earlier state
    renewed: float = 0.0  # how much of what was drawn is replaced 60 frames later, 0 to 1
    spread: float = 0.0  # in how much of the screen something is different by then, 0 to 1
    flow: int = 0  # in how many of 7 moments while a key was held the effect kept changing
    pauses: bool = False  # everything that moved stands still afterwards
    after: np.ndarray | None = field(repr=False, compare=False, default=None)  # the picture 24 frames later

    @property
    def seen(self) -> bool:
        return self.first_frame is not None

    @property
    def new_screen(self) -> bool:
        return self.surely_new or (self.end >= SPREAD[0] and self.spread >= SPREAD[1])

    @property
    def surely_new(self) -> bool:
        """Not just a mark that moved along a long list."""
        return self.end >= NEW_SCREEN or (self.end >= REPLACED[0] and self.renewed >= REPLACED[1])

    def as_dict(self) -> dict:
        plain = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in ("act", "after")}
        act = {f.name: getattr(self.act, f.name) for f in fields(self.act)}
        return {**plain, "act": act, "name": str(self.act), "seen": self.seen, "new_screen": self.new_screen}


def alike_after(a: Answer, b: Answer) -> bool:
    return a.after is not None and b.after is not None and changed(a.after, b.after) <= VISIBLE


def different(answers: list[Answer]) -> int:
    """How many different things these inputs do."""
    kinds: list[Answer] = []
    for a in answers:
        if not any(alike_after(a, k) for k in kinds):
            kinds.append(a)
    return len(kinds)


@dataclass
class State:
    """What was found after a list of steps from the title screen."""

    path: list[Act]
    answers: list[Answer]
    buttons: list[str]
    noise: float  # how much two identical runs differ, %: above zero the game isn't fully repeatable
    ambient: float  # how much the screen moves with nobody playing, %
    still: bytes = field(repr=False, default=b"")
    links: list[str] = field(default_factory=list)  # links that leave the game's own site
    fields: list[str] = field(default_factory=list)  # what a player could type into
    waited: bool = False  # a countdown would be over by now
    all_keys: bool = False
    away: "State | None" = field(repr=False, default=None)  # the same place, a few steps from the wall
    points: list[tuple[float, float]] | None = None  # what may be a button and wasn't clicked yet; None: not looked for
    ask: Callable[[Act], Awaitable[Answer]] | None = field(repr=False, default=None)

    @property
    def playable(self) -> bool:
        """At least two directions do two different things. "Press any key" does one."""
        if self.directions >= 2:
            return True
        # A game played with the mouse or one button. Only once a countdown has had time to end: before
        # that, a game played with keys looks the same. Where everything rushes past already, none is running,
        # and waiting would only cost the player's life.
        # Only a key counts for that: a click means something to a loading screen, too.
        if self.ambient >= RUSHING and any(a.act.kind == "key" for a in self.one_button):
            return True
        if self.clock:
            return True
        return self.waited and any(a.seen and not a.new_screen and not a.pauses for a in self.deeds)

    @property
    def clock(self) -> list[Answer]:
        """Something runs, and all a player can do is stop it: a game of timing. Enter would end an intro, too."""
        seen = [a for a in self.answers if a.seen and a.back_to is None and a.act.code not in PAUSE_KEYS and a.act.kind != "button"]
        # Two runs of a clock may be a frame apart: one digit differs, and no key did that.
        loudest = max((a.peak for a in seen), default=0)
        seen = [a for a in seen if a.flow or a.peak > loudest / 10]
        stops = self.ambient > VISIBLE and all(a.pauses and a.act.code not in ("Enter", *MOVES) for a in seen)
        return [a for a in seen if a.act.kind == "key"] if stops else []

    @property
    def deeds(self) -> list[Answer]:
        return [
            a
            for a in self.answers
            if a.act.kind == "click"
            or (a.act.kind == "key" and a.act.code not in PAUSE_KEYS and a.act.code not in MOVES)
            or a.act.code == "ArrowUp"
        ]

    @property
    def grade(self) -> int:
        """2: something moves for as long as a key is held, or goes on moving after a press. That's a game.
        1: something answers, which is a board game or a menu. 0: nothing to control."""
        if self.inviting or not self.playable:
            return 0
        # In a list, "right" often does what Enter does, down to the flash that fades out while the key is held.
        enter = self.answer("key", "Enter")
        steers = [a for a in self.movers if a.flow >= FLOWS and not (enter and enter.seen and alike_after(a, enter))]
        if different(steers) >= 2:
            return 2
        # Arrows that jump a mark along belong to a menu, whatever its other keys do.
        return 2 if self.one_button and all(a.flow >= FLOWS for a in self.movers) and self.ambient > VISIBLE else 1

    @property
    def one_button(self) -> list[Answer]:
        """What does something in one place, and goes on doing it: a jump, a shot, an engine."""
        near = SPREAD[1] if self.ambient >= RUSHING else LOCAL  # a jump also changes what rushes past
        return [
            a
            for a in self.deeds
            if a.seen
            and not a.new_screen
            and not a.pauses
            and a.flow >= FLOWS
            and a.spread <= near
            and (a.act.kind == "key" or a.peak >= CLICKED)
        ]

    @property
    def directions(self) -> int:
        return different(self.movers)

    @property
    def at_a_wall(self) -> bool:
        """One direction moves something, the others nothing: many games start the player at an edge."""
        return self.directions == 1 and all(a.flow >= FLOWS for a in self.movers)

    @property
    def doors(self) -> list[Answer]:
        """What opens another screen that isn't an earlier one."""
        return [
            a
            for a in self.answers
            if a.new_screen
            and a.seen
            and not a.navigated
            and a.back_to is None
            and not a.pauses
            and a.act.kind != "move"
            and a.act.code not in PAUSE_KEYS
            and a.act.code not in MOVES
        ]

    def answer(self, kind: str, code: str = "") -> Answer | None:
        return next((a for a in self.answers if a.act.kind == kind and a.act.code == code), None)

    @property
    def inviting(self) -> list[Answer]:
        """Buttons that say something like "play" and do something."""
        return [
            a
            for a in self.answers
            if a.act.kind == "button"
            and START_WORDS.search(a.act.code)
            and a.end >= 2
            and not a.navigated
            and a.back_to is None
            and not self.led_here(a.act)
        ]

    def leads_on(self, act: Act) -> bool:
        """A step towards the game, as far as one can tell. A button with a name that says nothing about playing isn't."""
        if act.kind == "button" and not START_WORDS.search(act.code) and not LEVEL_WORDS.search(act.code):
            return False
        return any(a.act == act for a in self.doors + self.inviting)

    def led_here(self, act: Act) -> bool:
        """A button that was already pressed on the way: "New run" deals another board, for ever."""
        return act.kind == "button" and any(step.kind == "button" and step.code == act.code for step in self.path)

    @property
    def movers(self) -> list[Answer]:
        return [a for a in self.answers if a.act.kind == "key" and a.act.code in MOVES and a.seen]

    def as_dict(self) -> dict:
        return {
            "path": [str(a) for a in self.path],
            "answers": [a.as_dict() for a in self.answers],
            "buttons": self.buttons,
            "fields": self.fields,
            "noise": round(self.noise, 3),
            "ambient": round(self.ambient, 2),
        }


async def perform(page: ClockedPage, act: Act, *, width: int, height: int, hold: int = 4) -> None:
    """Do one step of the way in, the way a player would, and let the game react."""
    if act.kind == "wait":
        await page.step(WAIT)
        return
    await start(page, act, width=width, height=height)
    await page.step(hold)
    await stop(page, act)


async def start(page: ClockedPage, act: Act, *, width: int, height: int) -> None:
    if act.kind == "key":
        await page.page.keyboard.down(act.code)
        return
    x, y = act.x * width, act.y * height
    if act.kind == "button":
        for b in await page.buttons():
            if b["text"] == act.code:
                x, y = b["x"], b["y"]
                break
    await page.page.mouse.move(x, y)
    if act.kind != "move":
        await page.step(1)
        await page.page.mouse.down()


async def stop(page: ClockedPage, act: Act) -> None:
    if act.kind == "key":
        await page.page.keyboard.up(act.code)
    elif act.kind != "move":
        await page.page.mouse.up()


class Scout:
    def __init__(self, browsers: list[Browser], url: str, *, width=1280, height=720, reached=lambda state: None):
        # Pages of one browser share a graphics process, so a few browsers get through 3D games faster.
        self.browsers, self.url = browsers, url
        self.width, self.height = width, height
        self.slots = asyncio.Semaphore(2 * len(browsers))
        self.files = Files()
        self.reached = reached
        self.runs = 0

    async def _run(self, path: list[Act], act: Act | None):
        """The pictures after one act (or after nothing) at the end of a path."""
        for patience in (1, 4, None):
            try:
                return await self._run_once(path, act)
            except Error:  # a heavy 3D game can take a tab down when several run at once
                if patience is None:
                    raise
                await asyncio.sleep(patience)

    async def _run_once(self, path: list[Act], act: Act | None):
        async with self.slots:
            browser = self.browsers[self.runs % len(self.browsers)]
            self.runs += 1
            page = await ClockedPage.open(browser, self.url, width=self.width, height=self.height, files=self.files)
            try:
                size = {"width": self.width, "height": self.height}
                await page.warm_up(WARMUP)
                for step in path:
                    await perform(page, step, **size)
                    await page.settle(AFTER_STEP)
                buttons = await page.buttons()
                here = page.page.url
                still = await page.shot()
                quiet = await page.sounds()
                shots: dict[int, np.ndarray] = {0: picture(still)}
                if act:
                    await start(page, act, **size)
                at = 0
                for frame in SAMPLES:
                    if act and at < HOLD <= frame:
                        await page.step(HOLD - at)
                        await stop(page, act)
                        at = HOLD
                    await page.step(frame - at)
                    at = frame
                    shots[frame] = picture(await page.shot())
                return shots, await page.sounds() - quiet, buttons, still, page.page.url != here
            finally:
                await page.close()

    async def look(self, path: list[Act], earlier: list[State] = ()) -> State:
        """Try every input once from the state a path leads to."""
        known = [picture(s.still) for s in earlier]
        first = [Act("key", k) for k in FIRST_KEYS] + [Act("click")]
        # Games draw a pointer of their own, so a click is compared with a mouse that only rests there.
        quiet, again, resting, *tried = await asyncio.gather(*(self._run(path, act) for act in (None, None, Act("move"), *first)))
        # A run that loaded in an odd order starts from another picture. Two that agree are the norm.
        if changed(quiet[0][0], again[0][0]) > VISIBLE:
            runs = [quiet, again, await self._run(path, None)]
            i, j = min(((0, 1), (0, 2), (1, 2)), key=lambda p: changed(runs[p[0]][0][0], runs[p[1]][0][0]))
            quiet, again = runs[i], runs[j]
        control, control_sounds, found, still, _ = quiet
        noise = {f: changed(control[f], again[0][f]) for f in control}
        floor = {f: max(VISIBLE, noise[f] * 3) for f in control}
        pointer = {f: changed(resting[0][f], control[f]) for f in control}
        # Where things move with nobody playing. An input that only shifts that by a frame isn't an answer.
        trail = np.any([np.abs(control[b] - control[a]).max(axis=2) > 24 for a, b in pairwise(control)], axis=0)
        calm = ~trail if trail.mean() <= 0.15 else np.ones_like(trail)  # all of it moves: every change counts

        async def ask(act: Act, run=None) -> Answer:
            for _ in range(3):
                shots, sounds, _, _, navigated = run or await self._run(path, act)
                if changed(shots[0], control[0]) <= floor[0]:
                    break
                run = None  # this one started from another picture: once more
            centre = act == Act("click") and changed(resting[0][0], control[0]) <= floor[0]
            base = resting[0] if centre else control
            enough = {f: max(floor[f], 2 * pointer[f]) if act.kind == "click" and not centre else floor[f] for f in SAMPLES}
            odd = changed(shots[0], control[0])
            if odd > max(floor[0], SAME_SCREEN):  # never got to the same picture, so this difference isn't the key's doing
                enough = {f: max(enough[f], 2 * odd) for f in SAMPLES}
            diffs = {f: changed(shots[f], base[f]) for f in SAMPLES}
            seen = next((f for f in SAMPLES if diffs[f] >= enough[f]), None)
            peak = max((diffs[f] for f in SAMPLES if seen and f <= seen + 12), default=0.0)
            effect = {f: (np.abs(shots[f] - base[f]).max(axis=2) > 24) & calm for f in SAMPLES}
            if all(float(effect[f].mean() * 100) < enough[f] for f in SAMPLES):
                seen, peak = None, 0.0
            answer = Answer(act, seen, round(peak, 2), round(diffs[60], 2), sounds > control_sounds, navigated)
            answer.renewed = round(replaced(base[60], shots[60]), 2)
            answer.after = shots[24]
            different = np.abs(shots[60] - base[60]).max(axis=2) > 24
            answer.spread = round(tiles(different), 2)
            answer.pauses = changed(shots[36], shots[60]) == 0 and changed(base[36], base[60]) > VISIBLE
            held = [effect[f] for f in SAMPLES if 2 <= f <= HOLD]
            answer.flow = sum(float((x != y).mean() * 100) >= VISIBLE for x, y in pairwise(held))
            if answer.new_screen:
                answer.back_to = next((i for i, k in enumerate(known) if alike(k, shots[60])), None)
            return answer

        fields = [b["text"] for b in found if b["field"]]
        found = [b for b in found if not b["field"]]
        # A "button" as big as the screen is a title card: the click in the middle covers it.
        whole = 0.4 * self.width * self.height
        named = [b for b in found if b["text"] and not b["link"] and b["area"] < whole and not AWAY_WORDS.search(b["text"])]
        named.sort(key=lambda b: (not START_WORDS.search(b["text"]), -b["area"]))
        buttons = [Act("button", b["text"], b["x"] / self.width, b["y"] / self.height) for b in named[:4]]
        answers = await asyncio.gather(*(ask(a, run) for a, run in zip(first, tried, strict=False)), *(ask(a) for a in buttons))
        state = State(
            path,
            list(answers),
            [b["text"] for b in found if b["text"]],
            max(noise.values()),
            changed(control[0], control[60]),
            still,
            ask=ask,
            fields=fields,
            waited=Act("wait") in path,
        )
        own = urlsplit(self.url).netloc
        state.links = [b["link"] for b in found if b["link"] and urlsplit(b["link"]).netloc not in ("", own)]
        if state.playable and not state.inviting:
            await self.try_all_keys(state)
        return state

    async def try_all_keys(self, state: State) -> None:
        rest = [Act("key", k) for k in MOVES + DEEDS if k not in FIRST_KEYS] + [Act("move", x=0.25, y=0.35)]
        state.answers += await asyncio.gather(*(state.ask(a) for a in rest))
        state.all_keys = True

    async def step_off(self, state: State) -> None:
        """Walk away from the wall and ask the other directions again."""
        if state.away is None:
            state.away = await self.look([*state.path, *[state.movers[0].act] * 3])
        if state.all_keys and not state.away.all_keys:
            await self.try_all_keys(state.away)
        news = {a.act: a for a in state.away.movers}
        state.answers = [a if a.seen else news.get(a.act, a) for a in state.answers]

    async def probe(self, state: State) -> None:
        """Click what looks like a button on the picture, a few at a time, what reacts to the mouse first."""
        if state.points is None:
            state.points = await self._points(state)
        points, state.points = state.points[:PROBES], state.points[PROBES:]
        state.answers += await asyncio.gather(*(state.ask(Act("click", "", round(x, 3), round(y, 3))) for x, y in points))

    async def _points(self, state: State) -> list[tuple[float, float]]:
        here = picture(state.still)
        points = [(x, y) for x, y, _, _ in spots(here)[:24]]
        points += [
            p for p in ((0.5, 0.62), (0.5, 0.75), (0.5, 0.88)) if all(abs(p[0] - x) > 0.05 or abs(p[1] - y) > 0.05 for x, y in points)
        ]
        points = [p for p in points if abs(p[0] - 0.5) > 0.03 or abs(p[1] - 0.5) > 0.03]  # the middle was clicked already
        warm = await self._warm(state.path, points)
        return sorted(points, key=lambda p: p not in warm)

    async def _warm(self, path: list[Act], points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        """The points where the pointer turns into a hand or the picture lights up under it."""
        async with self.slots:
            page = await ClockedPage.open(self.browsers[0], self.url, width=self.width, height=self.height, files=self.files)
            try:
                await page.warm_up(WARMUP)
                for step in path:
                    await perform(page, step, width=self.width, height=self.height)
                    await page.settle(AFTER_STEP)
                hands, shots = [], [picture(await page.shot())]
                for x, y in points:
                    await page.page.mouse.move(x * self.width, y * self.height)
                    await page.step(3)
                    hands.append(any(await page.everywhere(HAND, [x * self.width, y * self.height])))
                    shots.append(picture(await page.shot()))
            except Error:
                return []
            finally:
                await page.close()
        rows, cols = shots[0].shape[:2]
        warm = []
        for i, (x, y) in enumerate(points):
            box = np.s_[int(max(0, y - 0.03) * rows) : int((y + 0.03) * rows), int(max(0, x - 0.05) * cols) : int((x + 0.05) * cols)]
            before, on = shots[i][box], shots[i + 1][box]
            after = shots[i + 2][box] if i + 2 < len(shots) else before
            if hands[i] or min(changed(before, on), changed(on, after)) > 12 > changed(before, after):
                warm.append((x, y))
        return warm

    async def find_way_in(self) -> list[State]:
        """Follow the most inviting step until a player can control something. The states, in order."""
        # The first visit fills the file cache.
        page = await ClockedPage.open(self.browsers[0], self.url, width=self.width, height=self.height, files=self.files)
        await page.warm_up(WARMUP)
        await self.files.complete(page.page.context)
        await page.close()
        if self.files.megabytes > HEAVY:
            self.slots = asyncio.Semaphore(len(self.browsers))
        until = time.monotonic() + PATIENCE
        states = [await self.look([])]
        self.reached(states[0])
        best, doubts = list(states), DOUBTS
        tried: set[tuple] = set()
        later: list[list[State]] = []

        def worth(way: list[State]) -> tuple:
            """The surest game, then the one behind the most doors, then the shortest way there."""
            last = way[-1]
            return (
                last.grade,
                bool(last.clock),
                sum(state.leads_on(step) for state, step in zip(way, last.path, strict=False)),
                -len(last.path),
            )

        while True:
            here = states[-1]
            if worth(states) > worth(best):  # a new screen, or another key found on this one
                best = list(states)
            if time.monotonic() > until or here.grade == 2 or doubts <= 0:
                break
            if here.at_a_wall and here.away is None:
                await self.step_off(here)
                continue
            fresh = [a for a in next_steps(here) if (tuple(here.path), a) not in tried]
            doors = {a.act for a in here.doors + here.inviting if here.leads_on(a.act)}
            sure = {a.act for a in here.doors if a.surely_new or a.spread >= 2 * SPREAD[1]} & doors | {a.act for a in here.inviting}
            sure = {act for act in sure if not here.led_here(act)}
            # Another screen first. Then what might be a button, then patience, then any trace, then odd keys.
            step = next((a for a in fresh if a in sure), None)
            if step is None and here.ambient >= RESTLESS and Act("wait") in fresh:
                step = Act("wait")
            if step is None and here.points != []:
                await self.probe(here)
                continue
            step = step or next((a for a in fresh if a in doors), None) or next(iter(fresh), None)
            if step is None and not here.all_keys:
                await self.try_all_keys(here)
                continue
            if step is None and later:
                states = later.pop(0)
                continue
            if step is None or len(states) > MAX_DEPTH:
                if len(states) == 1:
                    break
                states.pop()  # a dead end: back to where there was a choice
                continue
            tried.add((tuple(here.path), step))
            doubts -= best[-1].grade == 1
            there = await self.look([*here.path, step], states)
            if any(same(there, s) for s in states):
                here.waited |= step == Act("wait")  # nothing came of it, so no countdown is running
                continue  # a circle: try the next idea from the same place
            self.reached(there)
            if here.grade == there.grade == 1:
                later.append([*states, there])  # another menu, maybe: first see where the other keys lead from here
                if worth(later[-1]) > worth(best):
                    best = list(later[-1])
                continue
            states.append(there)
        states = await self.shorten(best)
        if not states[-1].all_keys:
            await self.try_all_keys(states[-1])
        if states[-1].away:
            await self.step_off(states[-1])
        return states

    async def shorten(self, states: list[State]) -> list[State]:
        """Leave out steps that weren't needed: a click during a loading screen, a wait that changed nothing."""
        last = states[-1]
        there = picture(last.still)
        moves = max(SAME_SCREEN, 2 * last.ambient)  # how different the place looks at another moment
        before = list(last.path)
        for i in reversed(range(len(last.path))):
            step = last.path[i]
            if len(last.path) == 1 or (i == len(last.path) - 1 and step.kind != "wait"):
                continue
            ways = [[*last.path[:i], *last.path[i + 1 :]]]
            if step.kind != "wait":
                ways.append([*last.path[:i], Act("wait"), *last.path[i + 1 :]])
            for way, run in zip(ways, await asyncio.gather(*(self._run(way, None) for way in ways)), strict=False):
                if changed(run[0][0], there) > moves or replaced(run[0][0], there) > 0.5:
                    continue
                if last.buttons and not {b["text"] for b in run[2]} & set(last.buttons):
                    continue  # two dark screens look much the same, but these are different buttons
                # The same place by a shorter way. What it answers to was measured on the longer one.
                last.path = way
                gone = states[i + 1] if i + 1 < len(states) - 1 else states[i]
                if len(way) < len(states) - 1 and gone is not last:
                    states = without(states, gone)
                for n, state in enumerate(states[:-1]):
                    state.path = way[:n]
                break
        if last.path == before:
            return states
        # What came after a dropped step may be another screen now.
        for n, state in enumerate(states[1:-1], 1):
            run = await self._run(state.path, None)
            if not alike(run[0][0], picture(state.still)):
                states[n] = await self.look(state.path, states[:n])
        return await self.shorten(states)  # with one step gone, another may turn out to be needless too


#: Whether the page shows a hand at a point.
HAND = """([x, y]) => {
  const box = window.frameElement?.getBoundingClientRect() ?? { x: 0, y: 0 };
  const el = document.elementFromPoint(x - box.x, y - box.y);
  return !!el && getComputedStyle(el).cursor === 'pointer';
}"""


def tiles(different: np.ndarray) -> float:
    """In how many of 16 by 9 tiles at least a hundredth of the pixels differ, 0 to 1."""
    rows, cols = different.shape[0] // 9, different.shape[1] // 16
    parts = different[: rows * 9, : cols * 16].reshape(9, rows, 16, cols).mean(axis=(1, 3))
    return float((parts >= 0.01).mean())


def alike(a: np.ndarray, b: np.ndarray, most: float = SAME_SCREEN) -> bool:
    """The same screen, give or take something small that moves."""
    return changed(a, b) < most and replaced(a, b) < 0.3


def same(there: State, before: State) -> bool:
    """The same picture, and nothing works that didn't work before."""
    asked = {a.act for a in before.answers}
    works = {a.act for a in there.answers if a.seen and a.act in asked} - {a.act for a in before.answers if a.seen}
    # After waiting, a small difference counts: the last digit of a countdown is gone.
    a, b = picture(before.still), picture(there.still)
    most = min(SAME_SCREEN, max(SAME_CALM_SCREEN[0], SAME_CALM_SCREEN[1] * max(before.ambient, there.ambient)))
    return (changed(a, b) < VISIBLE if there.path[-1:] == [Act("wait")] else alike(a, b, most)) and not works


def without(states: list[State], gone: State) -> list[State]:
    """The way in without one screen. Answers name the screens they lead back to by number, so those move up."""
    at = next(i for i, s in enumerate(states) if s is gone)
    left = [s for s in states if s is not gone]
    for answer in (a for s in left for a in s.answers if a.back_to is not None and a.back_to >= at):
        answer.back_to = answer.back_to - 1 if answer.back_to > at else None
    return left


def next_steps(state: State) -> list[Act]:
    """What a new player would try next, best idea first. Empty if this is clearly the game."""
    if state.grade == 2:
        return []
    inviting, doors = state.inviting, state.doors
    answers = [
        a
        for a in state.answers
        if a.end >= VISIBLE
        and a.seen
        and not a.navigated
        and a.back_to is None
        # A key that stops everything is a pause. A click may have led from a moving title to a still screen.
        and not (a.pauses and (a.act.kind == "key" or state.playable))
        and a.act.kind != "move"
        and a.act.code not in PAUSE_KEYS
    ]
    usual = {"button": 0, "click": 1, "Enter": 2, "Space": 3}

    def rank(a: Answer) -> tuple:
        return (a not in inviting, usual.get(a.act.code if a.act.kind == "key" else a.act.kind, 9), -a.end)

    # A button that says "play", then whatever opens another screen, then patience, then anything that
    # leaves a trace, beginning with buttons that are named after something else.
    answers.sort(key=rank)
    big = [a.act for a in answers if a in inviting or a in doors or a.new_screen]
    aside = [act for act in big if act.kind == "button" and not state.leads_on(act)]
    big = [act for act in big if act not in aside]
    small = aside + [a.act for a in answers if a.act not in big + aside and not (state.playable and a.act.code in MOVES)]
    # One wait is enough, unless a later step led to something that plays by itself: a wave flying in.
    patient = Act("wait") not in state.path or (state.path[-1] != Act("wait") and state.ambient >= RESTLESS)
    return [*big, *([Act("wait")] if patient else []), *small]


def describe(state: State) -> str:
    where = " → ".join(str(a) for a in state.path) or "first screen"
    heard = [
        f"{a.act} (frame {a.first_frame}, {a.peak}%→{a.end}%{f', BACK TO {a.back_to}' if a.back_to is not None else ''}"
        f", spread {a.spread:.2f}, flow {a.flow}{', PAUSES' if a.pauses else ''})"
        for a in state.answers
        if a.seen
    ]
    numbers = f"noise {state.noise:.2f}% ambient {state.ambient:.1f}% buttons {state.buttons[:6]}"
    return f"[{where}] {numbers}\n    answers: {', '.join(heard) or 'nothing'}"
