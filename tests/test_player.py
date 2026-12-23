"""The web page and the computer that plays, talking to each other over a real connection."""

import asyncio
import contextlib
import json
import sys
import threading
import time

import httpx
import pytest
import uvicorn

from firstminute import bot
from firstminute.bot import play_there, receive
from firstminute.player import create_player

KEY = "k" * 40
#: Stands for `python -m firstminute URL --out DIR --seconds N --public`: writes a report the way the bot does.
BOT = r"""
import json, pathlib, sys, time
url, out = sys.argv[1], pathlib.Path(sys.argv[3])
assert sys.argv[-1] == "--public"
if "missing" in url:
    print(f"Cannot open {url}: there is no server"); sys.exit(2)
if "crash" in url:
    print("Opening the game"); raise KeyError("details")
for folder in ("screens", "replay", "sizes"):
    (out / folder).mkdir(parents=True, exist_ok=True)
(out / "screens" / "0.png").write_bytes(b"first")
(out / "screens" / "1.png").write_bytes(b"a detour")
print("Opening the game", flush=True)
time.sleep(60 if "slow" in url else 0.6)
(out / "screens" / "1.png").unlink()
(out / "replay" / "0000.jpg").write_bytes(bytes(3_000_000))
(out / "log.bin").write_bytes(b"not a part of a report")
session = dict(seconds=2, ready_at=0.5, playing_at=1, moments=[], pictures=[0], frames=[], errors=[], downloads=[], sounds=0, held=[])
report = dict(version="0", url="javascript:alert(1)", name="A game", width=640, height=360, made="", took=1, starts=1, graphics=None,
    playable=True, sure=True, states=[dict(path=[], answers=[], buttons=[])], controls=[], rules=[], rules_read_on="", sizes=[],
    findings=[], session=session)
(out / "report.json").write_text(json.dumps(report))
(out / "index.html").write_text("made over there")
print("Done")
"""


@contextlib.contextmanager
def running(app):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    app.state.leave = lambda: setattr(server, "should_exit", True)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}", thread
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    script = tmp_path / "bot.py"
    script.write_text(BOT)
    start = asyncio.create_subprocess_exec
    started = []

    async def instead(python, _m, _name, *rest, **options):
        started.append(await start(sys.executable, str(script), *rest, **options))
        return started[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", instead)
    return started


def ask(player, url, out, key=KEY):
    said = []
    out.mkdir(exist_ok=True)
    return asyncio.run(play_there(player, key, url, out, 5, say=said.append)), said


def test_a_report_arrives_whole_and_its_page_is_made_here(stand_in, tmp_path):
    with running(create_player(KEY)) as (player, _):
        result, said = ask(player, "https://game.example/", tmp_path / "out")
    out = tmp_path / "out"
    assert result.done and said == ["Opening the game", "Done"]
    assert {f.relative_to(out).as_posix() for f in out.rglob("*") if f.is_file()} == {
        "index.html",
        "report.json",
        "screens/0.png",  # and not the detour, though it was shown for a while
        "replay/0000.jpg",
    }
    assert (out / "replay" / "0000.jpg").stat().st_size == 3_000_000
    page = (out / "index.html").read_text(encoding="utf-8")
    assert "A game" in page and "made over there" not in page and "javascript:" not in page and "https://game.example/" in page


def test_what_went_wrong_arrives_too(stand_in, tmp_path):
    with running(create_player(KEY)) as (player, _):
        missing, _ = ask(player, "https://missing.example/", tmp_path / "a")
        crash, _ = ask(player, "https://crash.example/", tmp_path / "b")
    assert not missing.done and "there is no server" in missing.why
    assert not crash.done and crash.why is None and "KeyError: 'details'" in crash.log


def test_nobody_gets_in_without_the_key(stand_in, tmp_path):
    with running(create_player(KEY)) as (player, _):
        for key in ("wrong", KEY[:-1]):
            with pytest.raises(httpx.HTTPStatusError, match="401"):
                ask(player, "https://game.example/", tmp_path / "out", key)
        assert httpx.post(f"{player}/games").status_code == 401
    assert stand_in == []


def test_a_page_that_hangs_up_stops_its_game_and_the_next_one_gets_its_turn(stand_in, tmp_path):
    with running(create_player(KEY)) as (player, _):

        async def hang_up():
            opened = asyncio.Event()
            work = asyncio.ensure_future(play_there(player, KEY, "https://slow.example/", tmp_path, 5, say=lambda _: opened.set()))
            await asyncio.wait_for(opened.wait(), 15)
            assert stand_in[0].returncode is None
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)

        asyncio.run(hang_up())
        began = time.monotonic()
        result, _ = ask(player, "https://game.example/", tmp_path / "out")
        assert result.done and time.monotonic() - began < 30 and stand_in[0].returncode is not None


def test_it_switches_itself_off_after_the_last_game(stand_in, tmp_path):
    app = create_player(KEY, idle_seconds=2)
    with running(app) as (player, thread):
        assert ask(player, "https://game.example/", tmp_path / "out")[0].done
        assert thread.is_alive()
        thread.join(8)
        assert not thread.is_alive()


# --- an answer that isn't a report


def message(**m) -> bytes:
    return json.dumps(m).encode() + b"\n"


END = message(end={"done": True, "why": None})


@pytest.mark.parametrize(
    "answer",
    [
        [message(file="../../evil.py", size=1), b"x", END],
        [message(file="index.html", size=1), b"x", END],
        [message(file="screens/../../x.png", size=1), b"x", END],
        [message(file="report.json", size=-1), END],
        [message(file="report.json", size=10**12), END],
        [message(file="report.json", size=5), b"{}"],  # cut short
        [b"x" * 2_000_000],
        [b"[1, 2]\n", b"nonsense\n"],
        [],
    ],
)
def test_a_player_that_was_taken_over_can_do_no_harm(answer, tmp_path):
    async def stream():
        for part in answer:
            yield part

    out = tmp_path / "runs" / "one"
    out.mkdir(parents=True)
    with pytest.raises((ValueError, ConnectionError)):
        asyncio.run(receive(stream(), out, lambda _: None))
    assert [f.name for f in tmp_path.rglob("*") if f.is_file()] == []


def test_a_report_without_an_end_is_cut_off(tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "MOST_IN_ALL", 10_000)

    async def stream():
        while True:
            yield message(say="x" * 900)

    said = []
    with pytest.raises(ValueError, match="more than a report"):
        asyncio.run(receive(stream(), tmp_path, said.append))
    assert all(len(line) <= 500 for line in said)


def test_done_without_a_report_is_not_done(tmp_path):
    async def stream():
        yield END

    assert not asyncio.run(receive(stream(), tmp_path, lambda _: None)).done
