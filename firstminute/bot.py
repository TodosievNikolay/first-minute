"""Having a game played: by a process on this computer, or by another computer that does nothing else.

On the internet the second way is the better one. The machine with the browsers is the expensive one and only
has to run while there is a game, and a game that breaks out of its browser finds no other visitor's report there.
"""

import asyncio
import json
import re
import shutil
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from firstminute.report import write_report

#: Long enough for a heavy 3D game, short enough that one broken game doesn't block the queue.
LIMIT_SECONDS = 600
#: The files of a report that come from the bot. The page itself is made from report.json where it is shown.
FILES = re.compile(r"^(report\.json|screens/\d+\.png|replay/\d+\.jpg|sizes/\d+x\d+\.png)$")
#: The other computer opens strangers' games, so what it sends is taken with care.
MOST_IN_ONE_FILE, MOST_IN_ALL, MOST_LINES = 30_000_000, 200_000_000, 300

Say = Callable[[str], None]


@dataclass
class Outcome:
    done: bool
    why: str | None = None  # for the person who asked; None if there is only a crash to report
    log: list[str] = field(default_factory=list)


async def play_here(url: str, out: Path, seconds: int, *, public: bool, say: Say) -> Outcome:
    """A process of its own, so a game that hangs can be stopped with everything it started."""
    for name in ("screens", "sizes", "replay"):  # left over if this game was cut short before
        shutil.rmtree(out / name, ignore_errors=True)
    command = [sys.executable, "-m", "firstminute", url, "--out", str(out), "--seconds", str(seconds), "--home", "../../"]
    if public:
        command.append("--public")
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=Path(__file__).parent.parent
    )
    result = Outcome(False)

    async def listen():
        async for raw in process.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            result.log.append(line)
            if not line.startswith((" ", "Report:", "Traceback")):
                say(line)
        await process.wait()

    try:
        await asyncio.wait_for(listen(), LIMIT_SECONDS)
    except TimeoutError:
        result.why = f"The game took longer than {LIMIT_SECONDS // 60} minutes to get through."
    finally:
        if process.returncode is None:
            process.kill()
    result.done = process.returncode == 0 and (out / "report.json").exists()
    if not result.done and not result.why:
        result.why = next((line for line in result.log if line.startswith("Cannot open")), None)
    return result


# --- the other computer. Its answer is one line of JSON after another; a line that names a file is followed by it.


async def play_there(player: str, key: str, url: str, out: Path, seconds: int, *, say: Say) -> Outcome:
    timeout = httpx.Timeout(90)  # it may have to be started first; from then on it says something every few seconds
    request = {"json": {"url": url, "seconds": seconds}, "headers": {"authorization": f"Bearer {key}"}}
    async with (
        httpx.AsyncClient(timeout=timeout, trust_env=False) as client,
        client.stream("POST", f"{player}/games", **request) as answer,
    ):
        answer.raise_for_status()
        result = await receive(answer.aiter_bytes(), out, say)
    if result.done:
        data = json.loads((out / "report.json").read_text(encoding="utf-8"))
        if url != "example":
            data["url"] = url  # becomes a link on the page, so it is the one the visitor sent
        write_report(data, out / "index.html")
    return result


async def receive(stream: AsyncIterator[bytes], out: Path, say: Say) -> Outcome:
    buffer, total, lines = bytearray(), 0, 0

    async def more() -> None:
        nonlocal total
        data = await anext(stream, None)
        if data is None:
            raise ConnectionError("the computer that plays the games went away")
        total += len(data)
        if total > MOST_IN_ALL:
            raise ValueError("more than a report can be")
        buffer.extend(data)

    while True:
        while (end := buffer.find(b"\n")) < 0:
            if len(buffer) > 1_000_000:
                raise ValueError("a line without an end")
            await more()
        message = json.loads(buffer[:end])
        del buffer[: end + 1]
        if "say" in message:
            lines += 1
            if lines <= MOST_LINES:
                say(str(message["say"])[:500])
        elif "afresh" in message:  # the bot may have dropped a screen it had shown before
            shutil.rmtree(out / "screens", ignore_errors=True)
        elif "file" in message:
            name, size = message["file"], message["size"]
            if not isinstance(name, str) or not FILES.match(name) or not isinstance(size, int) or not 0 <= size <= MOST_IN_ONE_FILE:
                raise ValueError(f"not a file of a report: {name!r}")
            while len(buffer) < size:
                await more()
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            (out / name).write_bytes(buffer[:size])
            del buffer[:size]
        elif "end" in message:
            end = message["end"]
            done = end.get("done") is True and (out / "report.json").exists()
            return Outcome(done, str(end["why"])[:500] if end.get("why") else None, [str(line) for line in end.get("log", [])])
