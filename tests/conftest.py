import asyncio
import threading
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from firstminute.examine import examine

GAMES = Path(__file__).parent / "games"
EXAMPLES = Path(__file__).parent.parent / "examples"


class Quiet(SimpleHTTPRequestHandler):
    seen: ClassVar[dict[str, int]] = {}

    def do_GET(self):
        self.seen[self.path] = self.seen.get(self.path, 0) + 1
        if self.path != "/big.bin":
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Length", "24000000")
        self.end_headers()
        self.wfile.write(bytes(24_000_000))

    def do_POST(self):
        self.seen["POST"] = self.seen.get("POST", 0) + 1
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


@contextmanager
def served(folder: Path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=folder))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="session")
def games():
    with served(GAMES) as address:
        yield address


@pytest.fixture(scope="session")
def known(games, tmp_path_factory):
    """One full examination of the game whose faults are known."""
    out = tmp_path_factory.mktemp("known")
    steps: list[str] = []
    data = asyncio.run(examine(f"{games}/known.html", out, seconds=14, say=steps.append))
    return data, out, steps


@pytest.fixture(scope="session")
def drawn(games, tmp_path_factory):
    out = tmp_path_factory.mktemp("drawn")
    return asyncio.run(examine(f"{games}/drawn.html", out, seconds=5, say=lambda _: None))


@pytest.fixture(scope="session")
def countdown(games, tmp_path_factory):
    out = tmp_path_factory.mktemp("countdown")
    return asyncio.run(examine(f"{games}/countdown.html", out, seconds=5, say=lambda _: None))


@pytest.fixture(scope="session")
def moth(tmp_path_factory):
    """The example from the README."""
    out = tmp_path_factory.mktemp("moth")
    with served(EXAMPLES) as address:
        return asyncio.run(examine(f"{address}/moth.html", out, seconds=5, say=lambda _: None))
