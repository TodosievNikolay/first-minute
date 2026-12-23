"""A game that isn't online yet: a folder on this computer, handed to the browser the way itch.io does it."""

import contextlib
import html
import re
import threading
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from typing import ClassVar
from urllib.parse import quote, urlsplit

from firstminute.browser import Server
from firstminute.place import CannotOpen


class Files(SimpleHTTPRequestHandler):
    """Unity and others build files that are packed already. itch.io tells the browser so, and it unpacks them:
    https://itch.io/docs/creators/html5#compressed-build-support"""

    #: Said here and not left to the computer: some Windows call a script plain text, and Chrome refuses modules then.
    extensions_map: ClassVar[dict[str, str]] = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".html": "text/html",
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".css": "text/css",
        ".json": "application/json",
        ".wasm": "application/wasm",
        ".unityweb": "application/octet-stream",
    }

    def packing(self) -> str | None:
        file = Path(self.translate_path(self.path))
        if file.suffix == ".br":
            return "br"
        with contextlib.suppress(OSError), file.open("rb") as f:
            return "gzip" if f.read(2) == b"\x1f\x8b" else None
        return None

    def send_response(self, code, message=None):
        super().send_response(code, message)
        if code == 200 and (packing := self.packing()):
            self.send_header("Content-Encoding", packing)

    def guess_type(self, path):
        return super().guess_type(re.sub(r"\.(br|gz)$", "", str(path)))

    def log_message(self, *_):
        pass


def page_of(game: str) -> Path | None:
    """The page to open, if `game` is a folder or a file here and not an address."""
    if urlsplit(game).scheme in ("http", "https"):
        return None
    page = Path(game)
    if page.is_dir():
        page /= "index.html"
    if not page.is_file():
        raise CannotOpen(f"there is no file {page} here, and an address starts with https://")
    return page.resolve()


def title_of(page: Path) -> str:
    """What the page calls itself, else what its folder is called."""
    title = re.search(r"<title[^>]*>(.*?)</title>", page.read_text(encoding="utf-8", errors="replace"), re.DOTALL | re.IGNORECASE)
    words = " ".join(html.unescape(title[1]).split()) if title else ""
    return words or (page.parent.name if page.stem == "index" else page.stem)


@contextlib.contextmanager
def served(page: Path) -> Iterator[str]:
    """The address of the page, for as long as this lasts. Only this computer can open it."""
    server = Server(("127.0.0.1", 0), partial(Files, directory=page.parent))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/{quote(page.name)}"
    finally:
        server.shutdown()
        server.server_close()
