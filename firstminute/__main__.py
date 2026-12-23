"""python -m firstminute URL [--out DIR] [--seconds N]    or    example    or    serve [--port N] [--public]    or    player"""

import argparse
import asyncio
import contextlib
import os
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

EXAMPLE = Path(__file__).parent / "example"
EXAMPLE_SOURCE = "https://github.com/TodosievNikolay/first-minute/blob/main/firstminute/example/moth.html"


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m firstminute", description="A bot plays the first minute of your browser game.")
    parser.add_argument(
        "url", help="the game's address; or: example, the game that comes with this; serve, the web page; player, see DEPLOY.md"
    )
    parser.add_argument("--out", type=Path, help="folder for the report (default: runs/<host>)")
    parser.add_argument("--seconds", type=int, default=45, help="how long the bot plays (default 45)")
    parser.add_argument("--port", type=int, default=8700, help="port for the web page (default 8700)")
    parser.add_argument(
        "--public", action="store_true", help="strangers choose the games: nothing on this computer or its network can be reached"
    )
    args = parser.parse_args()
    if args.url in ("serve", "player"):
        return serve(args.port, args.public) if args.url == "serve" else player(args.port)

    from firstminute.examine import CannotOpen

    out = args.out or Path("runs") / (urlsplit(args.url).hostname or args.url)
    try:
        data = asyncio.run(play(args.url, out, args.seconds, args.public))
    except CannotOpen as e:
        print(f"Cannot open {args.url}: {e}", flush=True)
        return 2
    for f in data["findings"]:
        print(f"  {f['weight']:<7} {f['title']}")
    print(f"Report: {out / 'index.html'}")
    return 0


async def play(url: str, out: Path, seconds: int, public: bool) -> dict:
    from firstminute import guard
    from firstminute.examine import examine

    say = partial(print, flush=True)
    if url == "example":
        with example_server() as address:
            return await examine(address, out, seconds=seconds, say=say, name="Moth, a game with five planted faults", shown=EXAMPLE_SOURCE)
    if not public:
        return await examine(url, out, seconds=seconds, say=say)
    async with guard.on():
        return await examine(url, out, seconds=seconds, say=say)


@contextlib.contextmanager
def example_server():
    from firstminute.browser import Server

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

    server = Server(("127.0.0.1", 0), partial(Quiet, directory=EXAMPLE))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/moth.html"
    finally:
        server.shutdown()


def serve(port: int, public: bool) -> int:
    import uvicorn

    from firstminute.site import Misconfigured, Site
    from firstminute.web import create_app

    try:
        site = Site.from_environment() if public else None
    except Misconfigured as e:
        print(f"Not started: {e}", file=sys.stderr)
        return 2
    uvicorn.run(create_app(site=site), host="0.0.0.0" if public else "127.0.0.1", port=port, log_level="warning", server_header=False)
    return 0


def player(port: int) -> int:
    """Plays games for a web page on another computer. See player.py."""
    import uvicorn

    from firstminute.player import create_player
    from firstminute.site import MIN_KEY

    key = os.environ.get("FIRSTMINUTE_PLAYER_KEY", "").strip()
    if len(key) < MIN_KEY:
        print(f"Not started: set FIRSTMINUTE_PLAYER_KEY to at least {MIN_KEY} random characters. DEPLOY.md says how.", file=sys.stderr)
        return 2
    app = create_player(key, idle_seconds=float(os.environ.get("FIRSTMINUTE_IDLE_SECONDS") or 0))
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning", server_header=False))
    app.state.leave = lambda: setattr(server, "should_exit", True)
    server.run()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
