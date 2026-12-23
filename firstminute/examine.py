"""One game, start to finish: scout, play, check, write the report."""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error

from firstminute import __version__, guard
from firstminute.browser import launch, no_graphics_card
from firstminute.checks import READ_ON, at_other_sizes, portal_rules, without_storage
from firstminute.findings import controls, find
from firstminute.place import CannotOpen, find_game
from firstminute.play import Player
from firstminute.report import write_report
from firstminute.scout import Scout, State

#: Without a graphics card a big 3D scene takes half a second a frame, and the scout looks at thousands of them. After
#: this many seconds without news it is clear that the game won't be through in time, and others are waiting.
NO_NEWS = 150


async def examine(url: str, out: Path, *, say: Callable[[str], None] = print, **options) -> dict:
    """Plays one game and leaves the report in `out`. Stops a game that is more than this computer can take on."""
    heard = time.monotonic()

    def tell(line: str) -> None:
        nonlocal heard
        heard = time.monotonic()
        say(line)

    work = asyncio.ensure_future(_examine(url, out, say=tell, **options))
    door = guard.current
    try:
        while True:
            await asyncio.wait({work}, timeout=0.5)
            if door and door.spent:  # what the game does from here on says nothing about the game
                raise CannotOpen(f"it loads more than {door.most_bytes // 1_000_000} MB, and that is as much as one game may")
            if work.done():
                return work.result()
            if no_graphics_card() and time.monotonic() - heard > NO_NEWS:
                raise CannotOpen("the bot's computer has no graphics card, and this game draws too slowly without one")
    finally:
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)


async def _may_open(url: str) -> None:
    if guard.current:
        try:
            await guard.check(url)
        except guard.Unreachable as e:
            raise CannotOpen(str(e)) from e


async def _examine(
    url: str,
    out: Path,
    *,
    say: Callable[[str], None],
    seconds: int = 45,
    name: str | None = None,
    shown: str | None = None,
    home: str = "../../",
) -> dict:
    """The report calls the game `name`, says it came from `shown`, if they are given. `home` is for `write_report`."""
    out.mkdir(parents=True, exist_ok=True)
    for folder in ("screens", "sizes", "replay"):
        (out / folder).mkdir(exist_ok=True)
    began = time.monotonic()
    states: list[State] = []

    def reached(state: State) -> None:
        (out / "screens" / f"{len(states)}.png").write_bytes(state.still)
        states.append(state)
        works = sum(a.seen for a in state.answers)
        how = f"After {state.path[-1]}" if state.path else "First screen"
        say(f"{how}: {works} of {len(state.answers)} things the bot tried do something")

    await _may_open(url)
    place = await find_game(url)
    await _may_open(place.url)
    size = {"width": place.width, "height": place.height}
    async with launch() as a, launch() as b, launch() as c, launch() as d:
        browsers = [a, b, c, d]
        say("Opening the game")
        scout = Scout(browsers, place.url, **size, reached=reached)
        try:
            states_found = await scout.find_way_in()
        except Error as e:
            if not states:
                raise CannotOpen(str(e).split("\n")[0]) from e
            raise
        # The scout may have dropped a detour at the end, so the pictures follow its final list.
        for old in (out / "screens").iterdir():
            old.unlink()
        for i, state in enumerate(states_found):
            (out / "screens" / f"{i}.png").write_bytes(state.still)
        say(f"Playing for {seconds} seconds")
        session = await Player(a, place.url, states_found, **size, seconds=seconds).run()
        say("Trying portal sizes and a browser that blocks storage")
        sizes, storage = await asyncio.gather(
            at_other_sizes(browsers, place.url, states_found, scout.files),
            without_storage(browsers, place, states_found, scout.files),
        )
    say("Writing the report")
    links = [link for s in states_found for link in s.links]
    rules = portal_rules(place, states_found, session, sizes, storage, links)
    for i, (_, data) in enumerate(session.pictures):
        (out / "replay" / f"{i:04d}.jpg").write_bytes(data)
    for s in sizes:
        (out / "sizes" / f"{s['width']}x{s['height']}.png").write_bytes(s.pop("picture"))
    storage.pop("picture")
    data = {
        "version": __version__,
        "url": shown or url,
        "name": name or place.name,
        "game": place.url,
        **size,
        "made": time.strftime("%Y-%m-%d %H:%M"),
        "took": round(time.monotonic() - began),
        "starts": scout.runs + 8,
        "graphics": session.graphics,
        "drawn_by_processor": session.drawn_by_processor,
        "states": [s.as_dict() for s in states_found],
        "playable": states_found[-1].playable,
        "sure": states_found[-1].grade == 2,
        "findings": [asdict(f) for f in find(states_found, session, rules, sizes, storage, sized=place.sized)],
        "controls": [asdict(g) for g in controls(states_found[-1])],
        "session": {
            "seconds": session.seconds,
            "ready_at": session.ready_at,
            "playing_at": session.playing_at,
            "moments": [asdict(m) for m in session.moments],
            "pictures": [t for t, _ in session.pictures],
            "frames": session.frames,
            "errors": session.errors,
            "downloads": sorted(session.downloads, key=lambda d: -d["bytes"]),
            "sounds": session.sounds,
            "held": [u for u in session.held if urlsplit(u).netloc not in place.hosts],
        },
        "rules": [asdict(r) for r in rules],
        "rules_read_on": READ_ON,
        "sizes": sizes,
        "storage": storage,
    }
    (out / "report.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    write_report(data, out / "index.html", home)
    say("Done")
    return data
