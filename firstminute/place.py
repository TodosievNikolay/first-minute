"""Where the game itself is. A link often leads to a page around the game, not to the game."""

import asyncio
import html
import re
import urllib.request
from dataclasses import dataclass
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit

#: A size to play at when nothing says otherwise.
WIDTH, HEIGHT = 1280, 720


class CannotOpen(Exception):
    """The address didn't lead to a game."""


@dataclass(frozen=True)
class Place:
    url: str  # the game's own address, without the page around it
    width: int = WIDTH
    height: int = HEIGHT
    name: str | None = None
    page: str | None = None  # the page the game was found on
    hosts: frozenset[str] = frozenset()  # what the site adds to every game; not the developer's doing
    sized: bool = False  # the page shows the game at one size its developer picked


async def find_game(url: str) -> Place:
    host = urlsplit(url).hostname or ""
    if host.endswith(".itch.io") and urlsplit(url).path.strip("/"):
        return on_itch(url, await asyncio.to_thread(_download, url))
    return Place(url)


def _download(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; FirstMinute/0.1)"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read(4_000_000).decode("utf-8", "replace")
    except (URLError, TimeoutError) as e:
        raise CannotOpen(str(e)) from e


def on_itch(url: str, page: str) -> Place:
    """An itch.io page names the game's address and the size its developer chose for it."""
    waiting = re.search(r'data-iframe="([^"]*)"', page)  # behind a "Run game" button
    frame = html.unescape(waiting[1]) if waiting else "".join(re.findall(r'<iframe[^>]*id="game_drop"[^>]*>', page)[:1])
    source = re.search(r'src="([^"]+)"', frame)
    if not source:
        if "Loading game for the first time" in page:
            raise CannotOpen("itch.io is still unpacking a new version of this game, try again in a few minutes")
        raise CannotOpen("this itch.io page has no game that runs in the browser")
    title = re.search(r"<title>(.*?)</title>", page, re.DOTALL)
    name = html.unescape(title[1]).strip().rsplit(" by ", 1)[0] if title else None
    box = re.search(r'<div[^>]*class="game_frame([^"]*)"[^>]*data-width="(\d+)"[^>]*data-height="(\d+)"', page)
    size = (int(box[2]), int(box[3])) if box else (0, 0)
    sized = "start_maximized" not in (box[1] if box else "") and 200 <= size[0] <= 1920 and 200 <= size[1] <= 1200
    if not sized:
        size = (WIDTH, HEIGHT)
    return Place(urljoin(url, html.unescape(source[1])), *size, name, url, frozenset({"itch.io", "static.itch.io"}), sized)
