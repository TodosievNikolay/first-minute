"""The computer that plays: takes one game at a time from the web page, sends back the report, keeps nothing.

It opens strangers' games, so it knows nothing worth stealing: no other reports, no visitors, no keys but the
one that lets the page in. It switches itself off when there is nothing to do, because by then it costs money.
"""

import asyncio
import hmac
import json
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from firstminute import __version__
from firstminute.bot import FILES, play_here

#: Something is sent at least this often, else the network in between takes the connection for dead.
SIGN_OF_LIFE = 10


def _line(**message) -> bytes:
    return json.dumps(message).encode() + b"\n"


def _file(out: Path, file: Path) -> bytes:
    data = file.read_bytes()
    return _line(file=file.relative_to(out).as_posix(), size=len(data)) + data


async def game(url: str, seconds: int) -> AsyncIterator[bytes]:
    """The game as it is played, in the form receive() in bot.py understands."""
    with tempfile.TemporaryDirectory(prefix="game-", ignore_cleanup_errors=True) as folder:
        out = Path(folder)
        said: list[str] = []
        shown: set[str] = set()
        sent = time.monotonic()
        work = asyncio.ensure_future(play_here(url, out, seconds, public=True, say=said.append))
        try:
            while said or not work.done():
                if said:
                    yield _line(say=said.pop(0))
                    for screen in sorted((out / "screens").glob("*.png")):  # written before the bot speaks of it
                        if screen.name not in shown:
                            shown.add(screen.name)
                            yield _file(out, screen)
                elif time.monotonic() - sent > SIGN_OF_LIFE:
                    yield _line(alive=True)
                else:
                    await asyncio.wait({work}, timeout=0.2)
                    continue
                sent = time.monotonic()
            result = await work
            if result.done:
                yield _line(afresh=True)
                for file in sorted(f for f in out.rglob("*") if f.is_file()):
                    if FILES.match(file.relative_to(out).as_posix()):
                        yield _file(out, file)
            yield _line(end={"done": result.done, "why": result.why, "log": [] if result.done or result.why else result.log[-30:]})
        finally:
            work.cancel()  # the page hung up
            await asyncio.gather(work, return_exceptions=True)


def create_player(key: str, *, idle_seconds: float = 0) -> FastAPI:
    busy = asyncio.Lock()
    last = time.monotonic()

    async def switch_off_when_idle():
        while busy.locked() or time.monotonic() - last < idle_seconds:
            await asyncio.sleep(1)
        app.state.leave()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(switch_off_when_idle()) if idle_seconds else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="First Minute player", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.leave = lambda: None

    @app.post("/games")
    async def games(request: Request):
        if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {key}".encode()):
            raise HTTPException(401)
        wanted = await request.json()
        url, seconds = str(wanted["url"]), int(wanted["seconds"])

        async def answer():
            nonlocal last
            while busy.locked():  # the page was started anew, and the game it had asked for before is being stopped
                yield _line(alive=True)
                await asyncio.sleep(1)
            async with busy, aclosing(game(url, seconds)) as parts:
                try:
                    async for part in parts:
                        yield part
                finally:
                    last = time.monotonic()

        return StreamingResponse(answer(), media_type="application/octet-stream")

    @app.get("/health")
    async def health():
        return JSONResponse({"ok": True, "version": __version__, "busy": busy.locked()})

    return app
