"""python -m firstminute URL [--out DIR] [--seconds N]    or    python -m firstminute serve [--port N]"""

import argparse
import asyncio
import sys
from pathlib import Path
from urllib.parse import urlsplit


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m firstminute", description="A bot plays the first minute of your browser game.")
    parser.add_argument("url", help='the game\'s address, or "serve" to start the web page')
    parser.add_argument("--out", type=Path, help="folder for the report (default: runs/<host>)")
    parser.add_argument("--seconds", type=int, default=45, help="how long the bot plays (default 45)")
    parser.add_argument("--port", type=int, default=8700, help="port for the web page (default 8700)")
    args = parser.parse_args()
    if args.url == "serve":
        import uvicorn

        from firstminute.web import create_app

        uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")
        return 0

    from firstminute.examine import CannotOpen, examine

    out = args.out or Path("runs") / (urlsplit(args.url).hostname or "game")
    try:
        data = asyncio.run(examine(args.url, out, seconds=args.seconds, say=lambda text: print(text, flush=True)))
    except CannotOpen as e:
        print(f"Cannot open {args.url}: {e}", flush=True)
        return 2
    for f in data["findings"]:
        print(f"  {f['weight']:<7} {f['title']}")
    print(f"Report: {out / 'index.html'}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
