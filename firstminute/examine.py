"""One game, start to finish: scout, play, check, write the report."""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error

from firstminute import __version__
from firstminute.browser import launch
from firstminute.checks import READ_ON, at_other_sizes, portal_rules, without_storage
from firstminute.findings import controls, find
from firstminute.place import CannotOpen, find_game
from firstminute.play import Player
from firstminute.report import write_report
from firstminute.scout import Scout, State


async def examine(url: str, out: Path, *, seconds: int = 45, say: Callable[[str], None] = print) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    for name in ("screens", "sizes", "replay"):
        (out / name).mkdir(exist_ok=True)
    began = time.monotonic()
    states: list[State] = []

    def reached(state: State) -> None:
        (out / "screens" / f"{len(states)}.png").write_bytes(state.still)
        states.append(state)
        works = sum(a.seen for a in state.answers)
        how = f"After {state.path[-1]}" if state.path else "First screen"
        say(f"{how}: {works} of {len(state.answers)} things the bot tried do something")

    place = await find_game(url)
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
        "url": url,
        "name": place.name,
        "game": place.url,
        **size,
        "made": time.strftime("%Y-%m-%d %H:%M"),
        "took": round(time.monotonic() - began),
        "starts": scout.runs + 8,
        "graphics": session.graphics,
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
    write_report(data, out / "index.html")
    say("Done")
    return data
