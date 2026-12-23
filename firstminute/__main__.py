"""python -m firstminute URL-OR-FOLDER [--out DIR] [--seconds N]    or    example    or    serve [--port N] [--public]    or    player"""

import argparse
import asyncio
import os
import sys
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

EXAMPLE = Path(__file__).parent / "example" / "moth.html"
EXAMPLE_SOURCE = "https://github.com/TodosievNikolay/first-minute/blob/main/firstminute/example/moth.html"
#: Where a report that lies in a folder of its own leads back to.
HOME = "https://todosievnikolay.github.io/first-minute/"


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m firstminute", description="A bot plays the first minute of your browser game.")
    parser.add_argument(
        "url",
        help="the game's address, or its folder on this computer; "
        "or: example, the game that comes with this; serve, the web page; player, see DEPLOY.md",
    )
    parser.add_argument("--out", type=Path, help="folder for the report (default: runs/<host>)")
    parser.add_argument("--seconds", type=int, default=45, help="how long the bot plays (default 45)")
    parser.add_argument("--port", type=int, default=8700, help="port for the web page (default 8700)")
    parser.add_argument(
        "--public", action="store_true", help="strangers choose the games: nothing on this computer or its network can be reached"
    )
    parser.add_argument("--home", default=HOME, help="where the name at the top of the report leads (default: the project's page)")
    args = parser.parse_args()
    if args.url in ("serve", "player"):
        return serve(args.port, args.public) if args.url == "serve" else player(args.port)

    from firstminute.examine import CannotOpen

    out = args.out or Path("runs") / (urlsplit(args.url).hostname or Path(args.url).resolve().stem)
    try:
        data = asyncio.run(play(args.url, out, args.seconds, args.public, args.home))
    except CannotOpen as e:
        print(f"Cannot open {args.url}: {e}", flush=True)
        return 2
    for f in data["findings"]:
        print(f"  {f['weight']:<7} {f['title']}")
    print(f"Report: {out / 'index.html'}")
    return 0


async def play(url: str, out: Path, seconds: int, public: bool, home: str = HOME) -> dict:
    from firstminute import guard
    from firstminute.examine import examine
    from firstminute.folder import page_of, served, title_of

    run = partial(examine, out=out, seconds=seconds, say=partial(print, flush=True), home=home)
    if url == "example":
        with served(EXAMPLE) as address:
            return await run(address, name="Moth, a game with five planted faults", shown=EXAMPLE_SOURCE)
    if public:  # strangers get no answer about files on this computer, not even whether there is one
        async with guard.on():
            return await run(url)
    if page := page_of(url):
        with served(page) as address:
            return await run(address, name=title_of(page), shown=url)
    return await run(url)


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
