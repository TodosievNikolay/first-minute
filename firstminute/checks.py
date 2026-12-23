"""What two big web portals ask of a game, as far as a machine can tell by opening it.

The rules are quoted from the portals' own pages, read on 2026-12-22. They change; every rule links to
its source so it can be checked again.
"""

import asyncio
from dataclasses import dataclass
from urllib.parse import urlsplit

import numpy as np

from firstminute.browser import ClockedPage, Files, changed, picture
from firstminute.place import Place
from firstminute.play import Session
from firstminute.scout import AFTER_STEP, WARMUP, State, perform

READ_ON = "2026-12-22"
CRAZY_TECH = "https://docs.crazygames.com/requirements/technical/"
CRAZY_PLAY = "https://docs.crazygames.com/requirements/gameplay/"
POKI = "https://developers.poki.com/guide/requirements-quality"

#: The sizes portals say they show games at. The first is the smallest CrazyGames lists.
SIZES = [(800, 450), (640, 360), (836, 470), (1031, 580), (1920, 1080)]
MB = 1_000_000
#: Used to turn a download into a wait, because the bot may sit next to the game's server.
MEGABITS = 10

LAYOUT = r"""
() => {
  const page = document.scrollingElement ?? document.documentElement;
  const hides = (el) => ['hidden', 'clip'].includes(getComputedStyle(el).overflowY);
  const scrolls = page.scrollHeight > innerHeight + 2 && !hides(document.body) && !hides(document.documentElement);
  let canvas = null;
  for (const c of document.querySelectorAll('canvas')) {
    const r = c.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || !c.checkVisibility({ visibilityProperty: true })) continue;
    if (canvas && r.width * r.height <= canvas.area) continue;
    const w = Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0));
    const h = Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0));
    canvas = { area: r.width * r.height, visible: r.width * r.height ? (w * h) / (r.width * r.height) : 0,
      covers: (w * h) / (innerWidth * innerHeight) };
  }
  const small = {};
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const text = walker.currentNode.data.trim();
    const el = walker.currentNode.parentElement;
    if (!text || !el?.checkVisibility?.({ opacityProperty: true, visibilityProperty: true })) continue;
    const r = el.getBoundingClientRect();
    if (!r.width || r.bottom < 0 || r.top > innerHeight) continue;
    const size = parseFloat(getComputedStyle(el).fontSize) * (r.height / (el.offsetHeight || r.height));
    if (size < 11 && ['SCRIPT', 'STYLE', 'NOSCRIPT'].indexOf(el.tagName) < 0) small[text.slice(0, 40)] = Math.round(size * 10) / 10;
  }
  return { scrolls, canvas, small };
}
"""
#: What a browser does to a game in someone else's frame when the visitor blocks third-party storage.
NO_STORAGE = """
for (const name of ['localStorage', 'sessionStorage'])
  Object.defineProperty(window, name, { get() { throw new DOMException('Access is denied for this document.', 'SecurityError'); } });
"""


@dataclass
class Rule:
    portal: str
    rule: str
    source: str
    verdict: str  # pass | fail | look
    found: str


async def at_other_sizes(browsers, url: str, states: list[State], files: Files) -> list[dict]:
    """The game at each portal size: a picture, and whether anything is cut off or scrolls."""

    async def one(i, width, height):
        page = await ClockedPage.open(browsers[i % len(browsers)], url, width=width, height=height, files=files)
        try:
            await page.warm_up(WARMUP)
            worst: dict = {"scrolls": False, "small": {}, "canvas": None}
            for step in [None, *states[-1].path]:
                if step:
                    await perform(page, step, width=width, height=height)
                    await page.settle(AFTER_STEP)
                for layout in await page.everywhere(LAYOUT):
                    if not layout:
                        continue
                    worst["scrolls"] |= layout["scrolls"]
                    worst["small"].update(layout["small"])
                    if layout["canvas"]:
                        worst["canvas"] = layout["canvas"]
            return {"width": width, "height": height, "picture": await page.shot(), **worst}
        finally:
            await page.close()

    return await asyncio.gather(*(one(i, *size) for i, size in enumerate(SIZES)))


async def without_storage(browsers, place: Place, states: list[State], files: Files) -> dict:
    """Does the game still start when the browser refuses it localStorage?"""
    size = {"width": place.width, "height": place.height}

    async def walk_in(browser, before: str) -> tuple[bytes, list[str]]:
        page = await ClockedPage.open(browser, place.url, **size, files=files, before=before)
        errors: list[str] = []
        try:
            page.page.on("pageerror", lambda e: errors.append(str(e).split("\n")[0]))
            await page.page.reload(wait_until="load")
            await page.warm_up(WARMUP)
            for step in states[-1].path:
                await perform(page, step, **size)
                await page.settle(AFTER_STEP)
            return await page.shot(), errors
        finally:
            await page.close()

    # Two runs that differ in nothing else, so a racing background can't look like a game that didn't start.
    (usual, _), (shot, errors) = await asyncio.gather(walk_in(browsers[0], ""), walk_in(browsers[1], NO_STORAGE))
    here = picture(shot)
    differs = changed(here, picture(usual))
    blank = float(np.std(here)) < 2
    denied = [e for e in errors if "denied" in e.lower() or "storage" in e.lower() or "SecurityError" in e]
    enough = max(25, min(2 * states[-1].ambient, 60))  # a game that races along never shows the same picture twice
    return {"ok": not blank and differs < enough and not denied, "errors": errors[:5], "differs": round(differs, 1), "picture": shot}


def portal_rules(place: Place, states: list[State], session: Session, sizes: list[dict], storage: dict, links: list[str]) -> list[Rule]:
    own = urlsplit(place.url).netloc
    game = [d for d in session.downloads if d["host"] not in place.hosts]
    before = [d for d in game if session.playing_at is None or d["at"] <= session.playing_at]
    size = sum(d["bytes"] for d in before) / MB
    wait = size * 8 / MEGABITS
    strangers = sorted({d["host"] for d in game if d["host"] != own})
    presses = [a for a in states[-1].path if a.kind != "wait"]
    playable = states[-1].playable
    rules = []

    def add(portal, rule, source, verdict, found):
        rules.append(Rule(portal, rule, source, verdict, found))

    add(
        "CrazyGames",
        "Initial download ≤ 50 MB, ≤ 20 MB for the mobile homepage",
        CRAZY_TECH,
        "fail" if size > 50 else "look" if size > 20 else "pass",
        f"{size:.1f} MB before the game could be played",
    )
    add("CrazyGames", "At most 1500 files", CRAZY_TECH, "fail" if len(game) > 1500 else "pass", f"{len(game)} files requested")
    add(
        "CrazyGames",
        "Time to reach gameplay ≤ 20 seconds",
        CRAZY_TECH,
        "fail" if wait > 20 else "pass",
        f"about {wait:.0f} s of downloading at {MEGABITS} Mbit/s",
    )
    add(
        "Poki",
        "Players tend to move on if loading takes more than 10 seconds",
        POKI,
        "fail" if wait > 10 else "pass",
        f"about {wait:.0f} s of downloading at {MEGABITS} Mbit/s",
    )
    add(
        "CrazyGames",
        "A maximum of 1 click before gameplay",
        CRAZY_PLAY,
        "pass" if playable and len(presses) <= 1 else "fail" if states[-1].grade == 2 else "look",
        f"{len(presses)}: {', '.join(str(a) for a in presses)}" if presses else "none needed",
    )
    home = "its own server" if own.startswith("127.0.0.1") else own  # a game in a folder: the number says nothing
    add(
        "Poki",
        "No external requests, Poki blocks them by default",
        POKI,
        "fail" if strangers else "pass",
        f"asks {', '.join(strangers)}" if strangers else f"everything comes from {home}",
    )
    add(
        "Poki",
        "No outgoing links",
        POKI,
        "fail" if links or session.popups else "pass",
        ", ".join(dict.fromkeys(links + session.popups)) or "none seen",
    )
    through = list(session.keys_let_through)
    pressed = {m.text for m in session.moments if m.kind == "input"}
    add(
        "Poki",
        "Playing must not scroll the page around the game",
        POKI,
        "fail" if through else "pass" if pressed else "look",
        f"{', '.join(through)} also scroll the page" if through else "the keys the bot used stay in the game",
    )
    pause = [a for a in states[-1].answers if a.act.code in ("Escape", "KeyP") and a.seen]
    stops = [str(a.act) for a in states[-1].answers if a.pauses and a.seen]
    add(
        "Poki",
        "Escape or Space pauses the game",
        POKI,
        "pass" if {"Esc", "Space"} & set(stops) or any(a.act.code == "Escape" and a.back_to is None for a in pause) else "look",
        f"{', '.join(stops)} stops everything"
        if stops
        else "Esc does something"
        if any(a.act.code == "Escape" for a in pause)
        else "Esc does nothing the bot can see",
    )
    small = next(s["small"] for s in sizes if (s["width"], s["height"]) == (800, 450))
    add(
        "CrazyGames",
        "Text at least 11 px at 800×450",
        CRAZY_PLAY,
        "fail" if small else "pass",
        "; ".join(f"“{t}” is {px} px" for t, px in list(small.items())[:3])
        if small
        else "no small page text (text drawn on a canvas isn't measured)",
    )
    cut = [s for s in sizes if s["scrolls"] or (s["canvas"] and s["canvas"]["visible"] < 0.98)]
    add(
        "Poki",
        "Scales to 640×360, 836×470 and 1031×580",
        POKI,
        "fail" if cut else "pass",
        "cut off or scrolling at " + ", ".join(f"{s['width']}×{s['height']}" for s in cut)
        if cut
        else "nothing is cut off at the sizes tried",
    )
    add(
        "Poki",
        "Keeps working when the browser blocks storage",
        POKI,
        "pass" if storage["ok"] else "fail",
        "starts without localStorage" if storage["ok"] else (storage["errors"] or ["the game looks different without localStorage"])[0],
    )
    return rules
