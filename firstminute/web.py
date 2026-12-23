"""The web page: paste a link, watch the bot find its way in, read the report.

Local only for now. The browser can open anything this computer can, so before this goes on the
internet it needs a sandbox and a rule against private addresses. See README.md.
"""

import asyncio
import json
import os
import re
import sys
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from firstminute.report import ENV

#: Long enough for a heavy 3D game, short enough that one broken game doesn't block the queue.
LIMIT_SECONDS = 600
RUN_ID = re.compile(r"^[0-9a-f]{12}$")


def tidy_address(text: str) -> str | None:
    """The address as a browser needs it, or None if it isn't one."""
    text = text.strip()
    if text and "://" not in text:
        local = re.match(r"(localhost|127\.|\[::1\])", text)
        text = ("http://" if local else "https://") + text
    try:
        parts = urlsplit(text)
        _ = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or " " in text or len(text) > 2000:
        return None
    return text


class Desk:
    """Takes games in and has them played one at a time: two at once would slow each other down."""

    def __init__(self, runs: Path, seconds: int):
        self.runs, self.seconds = runs, seconds
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.waiting: list[str] = []

    def file(self, run: str) -> Path:
        return self.runs / run / "run.json"

    def read(self, run: str) -> dict | None:
        if not RUN_ID.match(run) or not self.file(run).exists():
            return None
        return json.loads(self.file(run).read_text(encoding="utf-8"))

    def save(self, run: str, info: dict) -> None:
        self.file(run).parent.mkdir(parents=True, exist_ok=True)
        temporary = self.file(run).with_suffix(".tmp")
        temporary.write_text(json.dumps(info), encoding="utf-8")
        os.replace(temporary, self.file(run))

    def take(self, url: str) -> str:
        run = uuid.uuid4().hex[:12]
        self.save(run, {"id": run, "url": url, "state": "waiting", "steps": [], "asked": time.time()})
        self.waiting.append(run)
        self.queue.put_nowait(run)
        return run

    def recent(self, n: int = 8) -> list[dict]:
        every = [json.loads(f.read_text(encoding="utf-8")) for f in self.runs.glob("*/run.json")]
        return sorted(every, key=lambda r: -r["asked"])[:n]

    def forget_unfinished(self) -> None:
        """Runs that were going when the program stopped will never finish."""
        for f in self.runs.glob("*/run.json"):
            info = json.loads(f.read_text(encoding="utf-8"))
            if info["state"] in ("waiting", "playing"):
                self.save(info["id"], {**info, "state": "failed", "why": "The program was stopped before this finished."})

    async def work(self) -> None:
        while True:
            run = await self.queue.get()
            self.waiting.remove(run)
            try:
                await self.play(run)
            except Exception as e:  # noqa: BLE001 - one bad game must not stop the queue
                self.save(run, {**self.read(run), "state": "failed", "why": f"Something went wrong here: {e}"})

    async def play(self, run: str) -> None:
        """A process of its own, so a game that hangs can be stopped with everything it started."""
        info = {**self.read(run), "state": "playing", "started": time.time()}
        self.save(run, info)
        out = self.file(run).parent
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "firstminute",
            info["url"],
            "--out",
            str(out),
            "--seconds",
            str(self.seconds),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=Path(__file__).parent.parent,
        )
        lines: list[str] = []

        async def listen():
            async for raw in process.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                lines.append(line)
                if not line.startswith((" ", "Report:", "Traceback")):
                    info["steps"].append(line)
                    self.save(run, info)
            await process.wait()

        try:
            await asyncio.wait_for(listen(), LIMIT_SECONDS)
        except TimeoutError:
            process.kill()
            info["why"] = f"The game took longer than {LIMIT_SECONDS // 60} minutes to get through."
        finally:
            if process.returncode is None:
                process.kill()
        if (out / "report.json").exists():
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
            weights = [f["weight"] for f in report["findings"]]
            info |= {"state": "done", "name": report["name"], "broken": weights.count("broken"), "costly": weights.count("costly")}
        else:
            (out / "log.txt").write_text("\n".join(lines), encoding="utf-8")
            cannot = next((x for x in lines if x.startswith("Cannot open")), None)
            info |= {"state": "failed", "why": info.get("why") or cannot or "The bot crashed. Details are in log.txt next to the run."}
        self.save(run, info)


def create_app(runs: Path | None = None, *, seconds: int = 45, worker: bool = True) -> FastAPI:
    runs = (runs or Path(os.environ.get("FIRSTMINUTE_RUNS", "runs"))).resolve()
    runs.mkdir(parents=True, exist_ok=True)
    desk = Desk(runs, seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        desk.forget_unfinished()
        task = asyncio.create_task(desk.work()) if worker else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="First Minute", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.desk = desk

    def home(problem: str | None = None, url: str = "", status: int = 200) -> HTMLResponse:
        page = ENV.get_template("home.html").render(recent=desk.recent(), problem=problem, url=url)
        return HTMLResponse(page, status_code=status)

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return home()

    @app.post("/play")
    async def play(request: Request, url: str = Form("")):
        # A page on another site could otherwise make this browser open addresses on this network.
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            raise HTTPException(403, "This form only works from its own page.")
        address = tidy_address(url)
        if not address:
            return home("That isn't a web address. It should look like https://example.com/game/.", url, 422)
        return RedirectResponse(f"/run/{desk.take(address)}", status_code=303)

    @app.get("/run/{run}", response_class=HTMLResponse)
    async def watch(run: str):
        info = desk.read(run)
        if info is None:
            raise HTTPException(404)
        if info["state"] == "done":
            return RedirectResponse(f"/runs/{run}/index.html")
        return ENV.get_template("watch.html").render(run=info)

    @app.get("/run/{run}/state")
    async def state(run: str):
        info = desk.read(run)
        if info is None:
            raise HTTPException(404)
        screens = len(list((runs / run / "screens").glob("*.png"))) if (runs / run / "screens").exists() else 0
        ahead = desk.waiting.index(run) if run in desk.waiting else 0
        return JSONResponse({**info, "screens": screens, "ahead": ahead, "elapsed": round(time.time() - info.get("started", time.time()))})

    @app.get("/style.css")
    async def style():
        return FileResponse(Path(__file__).parent / "pages" / "style.css", media_type="text/css")

    app.mount("/runs", StaticFiles(directory=runs), name="runs")
    return app
