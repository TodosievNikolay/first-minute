"""The web page: paste a link, watch the bot find its way in, read the report.

On your own computer it opens any address, lists every game played, and only listens to this computer. On the
internet (`site` is set, see site.py) strangers choose the games: the bot goes out through the guard, visitors have
limits, see only their own games, and reports are deleted after a while.
"""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from firstminute import __version__, guard
from firstminute.bot import play_here, play_there
from firstminute.report import ENV
from firstminute.site import DAY, Site, Visitors

EXAMPLE = "example"
RUN_ID = re.compile(rf"^([0-9a-f]{{12}}|{EXAMPLE})$")
#: What of a run's folder a browser may ask for. The rest is notes for whoever runs the page.
PARTS = re.compile(r"^(index\.html|report\.json|screens/\d+\.png|replay/\d+\.jpg|sizes/\d+x\d+\.png)$")
PAGES = Path(__file__).parent / "pages"
ASSETS = {"style.css": "text/css", "waiting.js": "text/javascript", "icon.svg": "image/svg+xml", "report.png": "image/png"}
POLICY = (
    "default-src 'none'; img-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'{inline}; connect-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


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
    if parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"\s", text) or len(text) > 2000:
        return None
    return text


def hours(seconds: float) -> str:
    n = max(1, round(seconds / 3600))
    return "an hour" if n == 1 else f"{n} hours"


class Desk:
    """Takes games in and has them played one at a time: two at once would slow each other down."""

    def __init__(self, runs: Path, seconds: int, site: Site | None = None):
        self.runs, self.seconds, self.site = runs, seconds, site
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.waiting: list[str] = []
        self.playing: str | None = None
        self.senders: dict[str, str] = {}  # who sent a game that isn't finished; never written down with the game
        self.visitors = Visitors(runs, site.per_visitor) if site else None

    # ---------------------------------------------------------------- the notes about a run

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

    def every(self) -> list[dict]:
        """All runs, the newest first. The example isn't one of them: nobody asked for it."""
        found = [json.loads(f.read_text(encoding="utf-8")) for f in self.runs.glob("*/run.json") if f.parent.name != EXAMPLE]
        return sorted(found, key=lambda r: -r["asked"])

    def example(self) -> dict | None:
        """The example's report, if this version of the program made it."""
        info = self.read(EXAMPLE)
        return info if info and info["state"] == "done" and info["version"] == __version__ else None

    # ---------------------------------------------------------------- taking games in

    def take(self, url: str, *, owner: str | None = None, sender: str | None = None) -> str:
        run = uuid.uuid4().hex[:12]
        self.save(run, {"id": run, "url": url, "state": "waiting", "steps": [], "asked": time.time(), "owner": owner})
        if self.visitors and sender:
            self.visitors.count(sender)
            self.senders[run] = sender
        self.line_up(run)
        return run

    def make_example(self) -> None:
        if EXAMPLE in self.waiting or self.playing == EXAMPLE:
            return
        info = {"id": EXAMPLE, "url": EXAMPLE, "name": "the example game", "version": __version__}
        self.save(EXAMPLE, {**info, "state": "waiting", "steps": [], "asked": time.time()})
        self.line_up(EXAMPLE)

    def line_up(self, run: str) -> None:
        self.waiting.append(run)
        self.queue.put_nowait(run)

    def too_much(self, sender: str) -> tuple[str, str | None] | None:
        """Why this visitor's game can't be taken now, and a run to point to."""
        if not self.site or not self.visitors:
            return None
        busy = next((r for r in [*self.waiting, self.playing] if r and self.senders.get(r) == sender), None)
        if busy:
            return "One game at a time from one network, please. The last one isn't finished yet.", busy
        if len(self.waiting) >= self.site.line:
            return f"{len(self.waiting)} games are waiting already. Please come back in {hours(len(self.waiting) * 180)}.", None
        if wait := self.visitors.wait(sender):
            return (
                f"You have sent {self.site.per_visitor} games in 24 hours, which is the limit. The next one can go in {hours(wait)}.",
                None,
            )
        if self.visitors.today() >= self.site.per_day:
            return "The bot has played as many games as it can in one day. Please come back tomorrow.", None
        return None

    def delete(self, run: str) -> bool:
        """A game that waits leaves the line. One that is being played stays."""
        if run == self.playing:
            return False
        if run in self.waiting:
            self.waiting.remove(run)
        self.senders.pop(run, None)
        shutil.rmtree(self.runs / run)
        return True

    # ---------------------------------------------------------------- keeping house

    def pick_up(self) -> None:
        """What was going on when the program stopped. On the internet that is nobody's wish, so it goes on."""
        for info in reversed(self.every()):
            if info["state"] in ("waiting", "playing"):
                if self.site and info.get("tries", 0) < 2:
                    self.save(info["id"], {**info, "state": "waiting", "steps": []})
                    self.line_up(info["id"])
                else:
                    self.save(info["id"], {**info, "state": "failed", "why": "The program was stopped before this finished."})

    def tidy(self) -> None:
        """Old reports go, and the oldest of the others while there are too many. Only on the internet."""
        if not self.site or not self.visitors:
            return
        self.visitors.forget()
        room = self.site.keep_gigabytes * 1e9
        for info in self.every():
            if info["state"] in ("waiting", "playing"):
                continue
            folder = self.runs / info["id"]
            room -= sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
            if info["asked"] < time.time() - self.site.keep_days * DAY or room < 0:
                shutil.rmtree(folder)

    async def keep_house(self) -> None:
        while True:
            try:
                self.tidy()
            except OSError as e:  # one file that can't go must not keep all the others
                print(f"tidying up: {e!r}", file=sys.stderr, flush=True)
            await asyncio.sleep(3600)

    # ---------------------------------------------------------------- playing

    async def work(self) -> None:
        while True:
            run = await self.queue.get()
            if run not in self.waiting:
                continue  # deleted while it waited
            self.waiting.remove(run)
            self.playing = run
            try:
                await self.play(run)
            except Exception as e:  # noqa: BLE001 - one bad game must not stop the queue
                print(f"run {run}: {e!r}", file=sys.stderr, flush=True)
                self.save(run, {**self.read(run), "state": "failed", "why": self.fault(f"Something went wrong here: {e}")})
            finally:
                self.playing = None
                self.senders.pop(run, None)

    def fault(self, details: str) -> str:
        """The reason somebody at this computer can use, and the one a stranger can."""
        return "The bot broke down on this game. That is a fault of First Minute, not of the game." if self.site else details

    async def play(self, run: str) -> None:
        info = self.read(run)
        info |= {"state": "playing", "started": time.time(), "steps": [], "tries": info.get("tries", 0) + 1}
        self.save(run, info)
        out = self.file(run).parent

        def say(line: str) -> None:
            info["steps"].append(line)
            self.save(run, info)

        if self.site and self.site.player:
            result = await play_there(self.site.player, self.site.player_key, info["url"], out, self.seconds, say=say)
        else:
            result = await play_here(info["url"], out, self.seconds, public=bool(self.site), say=say)
        if result.done:
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
            weights = [f["weight"] for f in report["findings"]]
            info |= {"state": "done", "name": report["name"], "broken": weights.count("broken"), "costly": weights.count("costly")}
        else:
            (out / "log.txt").write_text("\n".join(result.log), encoding="utf-8")
            if self.site and not result.why:
                print(f"run {run} crashed:", *result.log[-30:], sep="\n", file=sys.stderr, flush=True)
            info |= {"state": "failed", "why": result.why or self.fault("The bot crashed. Details are in log.txt next to the run.")}
        self.save(run, info)


def create_app(runs: Path | None = None, *, seconds: int = 45, worker: bool = True, site: Site | None = None) -> FastAPI:
    runs = (runs or Path(os.environ.get("FIRSTMINUTE_RUNS", "runs"))).resolve()
    runs.mkdir(parents=True, exist_ok=True)
    desk = Desk(runs, seconds, site)
    tasks: list[asyncio.Task] = []

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        if site and not desk.example():
            desk.make_example()
        desk.pick_up()
        if worker:
            tasks.extend([asyncio.create_task(desk.work()), asyncio.create_task(desk.keep_house())])
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="First Minute", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.desk = desk
    if not site:
        # Another site can give its own name this computer's address, and its pages would pass for this one.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def around(request: Request, answer):
        path = request.url.path
        size = request.headers.get("content-length", "")
        if request.method == "POST" and not (size.isdigit() and int(size) <= 10_000):
            return Response(status_code=413)
        response = await answer(request)
        report = path.startswith("/runs/")  # its one script is inside; the page itself names it, see report.py
        response.headers["content-security-policy"] = POLICY.format(inline=" 'unsafe-inline'" if report else "")
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["referrer-policy"] = "same-origin"  # the address of a report is all it takes to read it
        if path.startswith("/run") and f"/{EXAMPLE}/" not in path:
            response.headers["x-robots-tag"] = "noindex"
        if site:
            response.headers["strict-transport-security"] = "max-age=31536000"
        return response

    def owner(request: Request) -> str | None:
        """Stands for the browser that sent a game. The notes keep this, not the cookie itself."""
        mine = request.cookies.get("mine")
        return hashlib.sha256(mine.encode()).hexdigest() if mine else None

    def sender(request: Request) -> str:
        # The hosting's proxy adds its entry at the end. Whatever stands before it, the visitor may have made up.
        told = request.headers.get(site.address_from, "").rsplit(",", 1)[-1]
        return desk.visitors.scrambled(told)

    def page(name: str, status: int = 200, **values) -> HTMLResponse:
        return HTMLResponse(ENV.get_template(name).render(site=site, **values), status_code=status)

    def home(request: Request, problem: str | None = None, url: str = "", status: int = 200, busy: str | None = None) -> HTMLResponse:
        me = owner(request)
        mine = [r for r in desk.every() if r.get("owner") == me] if site and me else [] if site else desk.every()[:8]
        return page("home.html", status, recent=mine, problem=problem, url=url, busy=busy, example=desk.example())

    def from_this_page(request: Request) -> None:
        # A page on another site could otherwise make this browser open addresses on this network.
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            raise HTTPException(403, "This form only works from its own page.")

    def known(run: str) -> dict:
        info = desk.read(run)
        if info is None:
            raise HTTPException(404)
        return info

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        return home(request)

    @app.post("/play")
    async def play(request: Request, url: str = Form("")):
        from_this_page(request)
        address = tidy_address(url)
        if not address:
            return home(request, "That isn't a web address. It should look like https://example.com/game/.", url, 422)
        if not site:
            return RedirectResponse(f"/run/{desk.take(address)}", status_code=303)
        if "@" in urlsplit(address).netloc:
            return home(request, "This address has a name or password in it, and the report would show it.", "", 422)
        try:
            await guard.check(address)
        except guard.Unreachable as e:
            return home(request, f"The bot can't open this: {e}.", url, 422)
        who = sender(request)
        if refusal := desk.too_much(who):
            # Whole offices share an address. A game somebody else there has sent is none of this visitor's business.
            theirs = refusal[1] and desk.read(refusal[1])["owner"] != owner(request)
            return home(request, refusal[0], url, 429, None if theirs else refusal[1])
        mine = request.cookies.get("mine") or secrets.token_urlsafe(24)
        answer = RedirectResponse(f"/run/{desk.take(address, owner=hashlib.sha256(mine.encode()).hexdigest(), sender=who)}", 303)
        answer.set_cookie("mine", mine, max_age=site.keep_days * DAY, httponly=True, secure=True, samesite="lax")
        return answer

    @app.post("/example")
    async def example(request: Request):
        from_this_page(request)
        if not site and not desk.example():
            desk.make_example()
        return RedirectResponse(f"/run/{EXAMPLE}", status_code=303)

    @app.post("/run/{run}/delete")
    async def delete(request: Request, run: str):
        from_this_page(request)
        info = known(run)
        if site and (not info.get("owner") or info["owner"] != owner(request)):
            raise HTTPException(404)
        if not desk.delete(run):
            return home(request, "This game is being played right now. You can delete it when that is over.", status=409)
        return RedirectResponse("/", status_code=303)

    @app.get("/run/{run}", response_class=HTMLResponse)
    async def watch(run: str):
        info = known(run)
        if info["state"] == "done":
            return RedirectResponse(f"/runs/{run}/index.html")
        return page("watch.html", run=info)

    @app.get("/run/{run}/state")
    async def state(run: str):
        info = known(run)
        screens = len(list((runs / run / "screens").glob("*.png"))) if (runs / run / "screens").exists() else 0
        ahead = desk.waiting.index(run) + bool(desk.playing) if run in desk.waiting else 0
        elapsed = round(time.time() - info.get("started", time.time()))
        shown = {k: info.get(k) for k in ("state", "url", "steps", "why")}
        return JSONResponse({**shown, "screens": screens, "ahead": ahead, "elapsed": elapsed})

    @app.get("/runs/{run}/{part:path}")
    async def report(run: str, part: str):
        file = runs / run / part
        if not RUN_ID.match(run) or not PARTS.match(part) or not file.is_file():
            raise HTTPException(404)
        return FileResponse(file)

    @app.get("/rules", response_class=HTMLResponse)
    async def rules():
        if not site:
            raise HTTPException(404)
        return page("rules.html")

    @app.get("/health")
    async def health():
        well = not any(t.done() for t in tasks)
        return JSONResponse({"ok": well, "version": __version__, "waiting": len(desk.waiting)}, 200 if well else 503)

    @app.get("/{name}")
    async def asset(name: str) -> Response:
        if name not in ASSETS:
            raise HTTPException(404)
        return FileResponse(PAGES / name, media_type=ASSETS[name])

    return app
