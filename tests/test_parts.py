"""The parts that need no browser."""

import asyncio
import base64
import gzip
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from firstminute import __version__
from firstminute.action import main as tell
from firstminute.action import summary
from firstminute.browser import Server, changed, picture, replaced, spots
from firstminute.findings import find
from firstminute.folder import page_of, served, title_of
from firstminute.place import CannotOpen, on_itch
from firstminute.play import Moment, Player, Session
from firstminute.report import embed, write_report
from firstminute.scout import AWAY_WORDS, Act, Answer, State, next_steps, same, tiles, without
from firstminute.web import create_app, tidy_address

ROOT = Path(__file__).parent.parent


def shown(n=0):
    """A small black picture with a white bar at row n."""
    p = np.zeros((40, 40, 3), dtype=np.int16)
    p[n] = 255
    return p


def answer(kind, code="", end=0.0, picture=0, **more):
    return Answer(Act(kind, code), first_frame=1, peak=end, end=end, after=shown(picture), **more)


def state(*answers, path=()):
    return State(list(path), list(answers), [], 0.0, 0.0, waited=Act("wait") in path)


# --- a game in a folder


def test_a_folder_a_file_and_an_address_are_told_apart(tmp_path):
    (tmp_path / "index.html").write_text("<TITLE>\n Cat &amp; Mouse </TITLE>", encoding="utf-8")
    (tmp_path / "other.html").write_text("no title", encoding="utf-8")
    assert page_of(str(tmp_path)) == page_of(str(tmp_path / "index.html")) == (tmp_path / "index.html").resolve()
    assert page_of("https://example.com/index.html") is None
    assert title_of(tmp_path / "index.html") == "Cat & Mouse"
    assert title_of(tmp_path / "other.html") == "other"
    for nothing in ("example.com", str(tmp_path / "gone"), "file:///etc/passwd"):
        with pytest.raises(CannotOpen):
            page_of(nothing)


def test_packed_files_are_handed_out_the_way_itch_does_it(tmp_path):
    (tmp_path / "index.html").write_text("hello", encoding="utf-8")
    (tmp_path / "a.js.gz").write_bytes(gzip.compress(b"1"))
    (tmp_path / "b.unityweb").write_bytes(gzip.compress(b"1"))
    (tmp_path / "c.wasm.br").write_bytes(b"packed")
    (tmp_path / "d.js").write_text("1", encoding="utf-8")
    got = {}
    with served(tmp_path / "index.html") as address:
        for name in ("index.html", "a.js.gz", "b.unityweb", "c.wasm.br?v=2", "d.js", "gone.br"):
            answer = httpx.request("HEAD", address.replace("index.html", name), trust_env=False)
            got[name] = answer.status_code, answer.headers.get("content-encoding"), answer.headers["content-type"].split(";")[0]
    assert got == {
        "index.html": (200, None, "text/html"),
        "a.js.gz": (200, "gzip", "text/javascript"),
        "b.unityweb": (200, "gzip", "application/octet-stream"),
        "c.wasm.br?v=2": (200, "br", "application/wasm"),
        "d.js": (200, None, "text/javascript"),
        "gone.br": (404, None, "text/html"),
    }


# --- what GitHub shows


def checked(*weights):
    findings = [{"weight": w, "title": f"[{w}](x) <b>", "detail": "a_b\n# c", "at": None} for w in weights]
    return {"name": "Game | *one*", "url": "dist", "playable": True, "sure": True, "states": [{"path": ["Space", "waiting 4.5 s"]}]} | {
        "findings": findings,
        "session": {"playing_at": 6.2},
    }


def test_words_from_a_game_are_no_markup_on_the_page_of_a_run():
    text = summary(checked("broken"), "https://github.com/a/b")
    assert "## First Minute: Game \\| \\*one\\*" in text and "after 1 press and 6 seconds" in text
    assert "\\[broken\\]\\(x\\) \\<b\\>" in text and "a\\_b \\# c" in text
    assert "[Download the report](https://github.com/a/b)" in text
    assert "no trouble" in summary(checked(), "") and "Download" not in summary(checked(), "")


@pytest.mark.parametrize(
    "found, never, broken, costly", [((), 0, 0, 0), (("look",), 0, 0, 0), (("costly",), 0, 0, 1), (("broken", "look"), 0, 1, 1)]
)
def test_the_check_fails_when_it_was_asked_to(tmp_path, monkeypatch, found, never, broken, costly):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    (tmp_path / "report.json").write_text(json.dumps(checked(*found)), encoding="utf-8")
    assert [tell(str(tmp_path), "", on) for on in ("never", "broken", "costly")] == [never, broken, costly]
    assert (tmp_path / "output").read_text(encoding="utf-8").startswith(f"broken={found.count('broken')}\ncostly={found.count('costly')}\n")
    assert (tmp_path / "summary.md").read_text(encoding="utf-8").count("## First Minute") == 3


def test_the_project_page_has_everything_it_points_to(tmp_path):
    report = tmp_path / "reports" / "example" / "index.html"
    report.parent.mkdir(parents=True)
    report.write_text("the report", encoding="utf-8")
    subprocess.run(
        [sys.executable, str(ROOT / "deploy" / "showcase.py"), str(tmp_path)], check=True, env={**os.environ, "PYTHONPATH": str(ROOT)}
    )
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    links = set(re.findall(r'(?:href|src)="([^"]+)"', page))
    assert all((tmp_path / link).is_file() for link in links if not link.startswith(("https://", "#")))
    assert {link[1:] for link in links if link.startswith("#")} <= set(re.findall(r'id="([^"]+)"', page))
    assert "reports/example/index.html" in links and "<script" not in page


def test_everybody_is_told_to_use_this_version():
    use = f"uses: TodosievNikolay/first-minute@v{__version__}"
    example = (ROOT / "deploy" / "first-minute.yml").read_text(encoding="utf-8")
    assert use in example and example in (ROOT / "README.md").read_text(encoding="utf-8")
    assert f'version = "{__version__}"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


# --- telling screens apart


def page_of_a_story(words_at: int) -> bytes:
    """A painted night, and a line of words that covers 0.75% of it."""
    p = np.zeros((360, 640, 3), dtype=np.uint8)
    p[:] = np.linspace(20, 120, 360, dtype=np.uint8)[:, None, None]
    p[words_at : words_at + 6, 180:468] = 240
    png = io.BytesIO()
    Image.fromarray(p).save(png, "PNG")
    return png.getvalue()


def test_two_pages_of_a_story_that_stands_still_are_two_screens():
    one, two = state(), state(path=[Act("click")])
    one.still, two.still = page_of_a_story(100), page_of_a_story(130)
    assert changed(picture(one.still), picture(two.still)) == pytest.approx(1.5, abs=0.05)
    assert not same(two, one)
    one.ambient = 0.6  # with something flying about, that much is different at any other moment
    assert same(two, one)
    one.ambient, two.still = 0.0, one.still
    assert same(two, one)


# --- choosing the next step


def test_a_button_that_says_play_comes_first():
    s = state(answer("key", "Enter", 90), answer("click", "", 90), answer("button", "Start game", 60))
    assert next_steps(s)[0] == Act("button", "Start game")


def test_a_button_that_led_here_does_not_invite_again():
    again = answer("button", "New run", 60)
    assert state(again, path=[Act("button", "Play")]).inviting == [again]
    assert state(again, path=[Act("button", "Play"), Act("button", "New run")]).inviting == []


def test_a_button_named_after_something_else_is_no_progress():
    new = {"end": 40.0, "picture": 1}
    here = state(
        answer("button", "Play", **new),
        answer("button", "LEVEL 3", **new),
        answer("button", "TROPHY ROOM", **new),
        answer("key", "Enter", **new),
    )
    assert {a.act.code: here.leads_on(a.act) for a in here.answers if a.new_screen} == {
        "Play": True,
        "LEVEL 3": True,
        "TROPHY ROOM": False,
        "Enter": True,
    }


def test_a_button_named_after_something_else_comes_after_patience():
    new = {"end": 40.0, "picture": 1}
    here = state(answer("button", "RABBIT HOLE", **new), answer("button", "Play", **new), answer("click", "", 0.4, 2))
    assert next_steps(here) == [Act("button", "Play"), Act("wait"), Act("button", "RABBIT HOLE"), Act("click")]


def test_a_puzzle_the_bot_does_not_understand_is_not_called_broken():
    board = state(answer("button", "Catalyst", 0.5), path=[Act("button", "Play")])
    weights = {f.title: f.weight for f in find([state(), board], Session(seconds=9), [], [], {"ok": True})}
    assert weights["The bot didn't find out how to play"] == "look" and "broken" not in weights.values()
    dead = state(path=[Act("button", "Play")])
    assert "broken" in [f.weight for f in find([state(), dead], Session(seconds=9), [], [], {"ok": True})]


def test_nothing_to_do_once_two_directions_work():
    left, right = answer("key", "ArrowLeft", 1, 1, flow=6), answer("key", "ArrowRight", 1, 2, flow=6)
    assert next_steps(state(left, right, answer("click", "", 90))) == []


def test_a_camera_that_turns_with_the_player_is_still_the_game():
    s = state(answer("key", "KeyA", 80, 1, flow=7), answer("key", "KeyD", 80, 2, flow=7))
    assert s.grade == 2 and next_steps(s) == []


def test_press_any_key_is_not_the_game():
    s = state(answer("key", "ArrowLeft", 80), answer("key", "ArrowRight", 80))
    assert not s.playable and next_steps(s)


def test_a_menu_is_left_by_the_key_that_opens_another_screen():
    up, down = answer("key", "ArrowUp", 1, 1, flow=1), answer("key", "ArrowDown", 1, 2, flow=1)
    s = state(up, down, answer("key", "KeyX", 60), answer("key", "KeyP", 60), answer("key", "KeyE", 1))
    assert s.grade == 1 and next_steps(s) == [Act("key", "KeyX"), Act("wait"), Act("key", "KeyE")]


def test_a_game_with_one_button():
    jump = answer("key", "KeyX", 0.4, flow=6)
    s = state(jump, path=[Act("click"), Act("wait")])
    assert s.grade == 1  # nothing else moves: more likely a menu
    s.ambient = 0.5
    assert s.grade == 2


def test_a_world_that_rushes_past_needs_no_wait():
    fly = answer("key", "Space", 5.7, 1, flow=7, spread=0.17)
    s = state(fly, path=[Act("button", "Hold to fly")])
    assert s.grade == 0  # a title screen with something moving on it
    s.ambient = 20.0
    assert s.grade == 2
    click = state(answer("click", "", 5.7, 1, flow=7, spread=0.1), path=[Act("click")])
    click.ambient = 70.0
    assert click.grade == 0  # a console that is starting up
    fly.spread, fly.end = 0.97, 42.0
    assert s.grade == 0  # this key opens another screen


def test_a_clock_that_one_key_stops_is_a_game_of_timing():
    stop = answer("key", "Space", 13.5, 1, pauses=True, spread=0.48)
    s = state(stop, answer("key", "Escape", 20, 2, pauses=True), path=[Act("click")])
    s.ambient = 1.8
    assert s.clock == [stop] and s.playable and s.grade == 1  # never sure: an intro that is skipped looks alike
    s.answers.append(answer("key", "Enter", 0.23, 3))  # one digit, a frame late
    assert s.clock == [stop]
    for other in (
        answer("key", "Enter", 13.5, 1, pauses=True),
        answer("key", "ArrowLeft", 5, 3, flow=7),
        answer("key", "KeyA", 0.3, 3, flow=7),
    ):
        more = state(stop, other)
        more.ambient = 1.8
        assert not more.clock
    s.ambient = 0.0
    assert not s.clock


def test_a_click_after_which_everything_stands_still_may_be_the_way_in():
    click = Act("click", "", 0.4, 0.6)
    s = state(Answer(click, 1, 0.2, 3.2, pauses=True), path=[Act("wait")])
    s.ambient = 0.5
    assert not s.playable and next_steps(s) == [click]


def test_a_key_that_stops_everything_is_neither_a_way_in_nor_a_deed():
    s = state(answer("key", "Enter", 5, pauses=True), path=[Act("wait")])
    s.ambient = 0.5
    assert not s.playable and next_steps(s) == []


def test_a_change_in_many_places_is_another_screen_and_one_in_one_place_is_not():
    p = np.zeros((90, 160), dtype=bool)
    p[10:20, 20:30] = True
    assert tiles(p) == 1 / 144
    assert answer("key", "KeyX", 3, spread=0.4).new_screen and not answer("key", "KeyX", 3, spread=0.1).new_screen


@pytest.mark.parametrize(
    ("deed", "grade"),
    [
        (answer("key", "KeyX", 2, flow=5, spread=0.1), 2),  # a jump: one place, and it goes on
        (answer("key", "KeyX", 2, flow=5, spread=0.6), 0),  # changes all over the screen: another screen
        (answer("key", "KeyX", 2, flow=5, spread=0.2), 1),  # in several places: a page of a menu
        (answer("click", "", 0.3, flow=5, spread=0.1), 1),  # an icon next to the game lights up
        (answer("click", "", 3, flow=5, spread=0.1), 2),
    ],
)
def test_one_button_makes_a_game_when_it_acts_in_one_place(deed, grade):
    s = state(deed, path=[Act("click"), Act("wait")])
    s.ambient = 1
    assert s.grade == grade
    s.answers += [answer("key", "ArrowUp", 5, 1, flow=0), answer("key", "ArrowDown", 5, 2, flow=0)]
    assert s.grade < 2  # the same key next to a list that arrows step through: a character editor, say


def test_pausing_and_going_back_are_not_ways_in():
    s = state(answer("key", "Escape", 90), answer("key", "KeyP", 90), answer("click", "", 90, back_to=0))
    assert next_steps(s) == [Act("wait")]


def test_a_player_who_starts_at_the_edge():
    s = state(answer("key", "ArrowRight", 1, 2, flow=6), Answer(Act("key", "ArrowLeft")))
    assert s.at_a_wall
    s.answers[1] = answer("key", "ArrowLeft", 1, 1, flow=6)
    assert not s.at_a_wall and s.grade == 2


def test_changing_a_value_in_a_menu_is_not_steering():
    """In a list every key flashes, and "right" does what Enter does."""
    left, right = answer("key", "ArrowLeft", 1, 1, flow=5), answer("key", "ArrowRight", 1, 2, flow=5)
    assert state(left, right, answer("key", "Enter", 1, 2, flow=5)).grade == 1
    assert state(left, right, answer("key", "Enter", 1, 3, flow=5)).grade == 2


def test_when_a_screen_drops_out_of_the_way_in_the_others_are_renumbered():
    title, loading, menu = state(), state(path=[Act("click")]), state(path=[Act("click"), Act("wait")])
    esc, back, home = (answer("key", k, 90, back_to=n) for k, n in (("Escape", 2), ("KeyB", 1), ("KeyH", 0)))
    game = state(esc, back, home, path=[Act("click"), Act("wait"), Act("key", "Enter")])
    assert without([title, loading, menu, game], loading) == [title, menu, game]
    assert [a.back_to for a in (esc, back, home)] == [1, None, 0]


def test_patience_comes_before_small_reactions_and_only_once():
    s = state(answer("key", "KeyW", 1))
    assert next_steps(s) == [Act("wait"), Act("key", "KeyW")]
    s = state(answer("key", "KeyW", 1), path=[Act("wait")])
    assert next_steps(s) == [Act("key", "KeyW")]


def test_a_second_wait_when_a_later_screen_plays_by_itself():
    s = state(path=[Act("click"), Act("wait"), Act("key", "KeyZ")])
    assert Act("wait") not in next_steps(s)
    s.ambient = 6
    assert next_steps(s) == [Act("wait")]


def test_a_mouse_game_counts_only_after_a_countdown_could_have_ended():
    click = answer("click", "", 1)
    assert not state(click, path=[Act("click")]).playable
    assert state(click, path=[Act("click"), Act("wait")]).playable


def moment(kind, at, until=None, text=""):
    return Moment(at, kind, text, until)


def test_a_screen_the_bot_was_slow_to_leave_is_not_called_broken():
    s = state(*(answer("key", k, 1, n, flow=6) for n, k in enumerate(("KeyA", "KeyD", "ArrowLeft", "ArrowRight"))))
    waited = Session(seconds=30, playing_at=1, sounds=1, moments=[moment("stuck", 10, 18), moment("back", 18, text="a click at 50%, 80%")])
    found = find([s], waited, [], [], {"ok": True})
    assert [(f.weight, "a click at 50%, 80%" in f.detail) for f in found] == [("look", True)]
    never = find([s], Session(seconds=30, playing_at=1, sounds=1, moments=[moment("stuck", 10)]), [], [], {"ok": True})
    assert [(f.weight, f.title) for f in never] == [("costly", "Nothing happened for 20 seconds")]


def test_a_try_is_only_worth_a_word_when_it_was_short_or_hard_to_repeat():
    s = state(*(answer("key", k, 1, n, flow=6) for n, k in enumerate(("KeyA", "KeyD", "ArrowLeft", "ArrowRight"))))

    def said(at, until):
        out = Session(seconds=60, playing_at=1, sounds=1, moments=[moment("out", at, until, "the game stopped")])
        return [f.weight for f in find([s], out, [], [], {"ok": True})]

    assert (said(45, 46), said(4, 5), said(45, 55)) == ([], ["look"], ["costly"])


def test_nothing_is_said_about_a_try_when_it_may_have_been_a_menu():
    up, down = answer("key", "ArrowUp", 1, 1, flow=1), answer("key", "ArrowDown", 1, 2, flow=1)
    s = state(up, down, answer("key", "KeyW", 1, 1), answer("key", "KeyS", 1, 2), path=[Act("click"), Act("key", "KeyX")])
    out = Session(seconds=30, playing_at=1, sounds=1, moments=[moment("out", 3, 5, "the game went back")])
    assert find([s], out, [], [], {"ok": True}) == []


def test_a_form_in_front_of_the_game_is_named_and_not_called_broken():
    s = state()
    s.fields = ["Your nickname"]
    found = find([s], Session(seconds=9), [], [], {"ok": True})
    assert [f.weight for f in found if "type something" in f.title] == ["costly"] and "Your nickname" in found[0].detail
    assert not [f for f in found if f.weight == "broken"]


def test_a_menu_is_not_blamed_for_going_back_or_fading_slowly():
    back = answer("button", "Back", 60)
    back.back_to, back.first_frame = 0, 30
    s = state(back, answer("key", "ArrowLeft", 5, 1), answer("key", "ArrowRight", 5, 2), path=[Act("button", "Play")])
    s.answers[1].first_frame = 30
    assert s.grade == 1
    assert not [f for f in find([state(), s], Session(seconds=9), [], [], {"ok": True}) if "throws" in f.title or "Slow" in f.title]


@pytest.mark.parametrize(
    "text", ["Play online", "Multiplayer", "Join room", "Play with friends", "Sign in", "Settings", "8 SETUP", "Large text Off"]
)
def test_buttons_the_bot_leaves_alone(text):
    assert AWAY_WORDS.search(text)


@pytest.mark.parametrize("text", ["Play", "NEW RUN", "Go on", "Level 1", "Start offline", "Hold to fly"])
def test_buttons_the_bot_may_press(text):
    assert not AWAY_WORDS.search(text)


# --- measuring


def test_changed_counts_visible_differences_only():
    a = np.zeros((10, 10, 3), dtype=np.int16)
    b = a.copy()
    b[0, 0] = 24  # too faint
    b[1, :5, 2] = 25  # one channel is enough
    assert changed(a, b) == 5.0


def test_a_menu_on_black_that_becomes_a_level_on_black_is_replaced():
    assert replaced(shown(1), shown(9)) == 1 and replaced(shown(1), shown(1)) == 0
    both = shown(1)
    both[9] = 255
    assert replaced(shown(1), both) == 0.5 and replaced(np.zeros((9, 9, 3), np.int16), np.zeros((9, 9, 3), np.int16)) == 0


def test_a_drawn_button_is_found_before_the_title():
    p = np.zeros((360, 640, 3), dtype=np.int16)
    p[60:120:9, 200:440:9] = 255  # a title
    p[260:290, 250:252] = p[260:290, 388:390] = p[260:262, 250:390] = p[288:290, 250:390] = 200  # a box
    x, y, w, h = spots(p)[0]
    assert abs(x - 0.5) < 0.02 and abs(y - 275 / 360) < 0.03 and w < 0.3 and h < 0.15


# --- finding the game on the page around it

ITCH = """<title>Tom &amp; Jerry by Night by Someone</title>
<div class="game_frame game_pending{more}" style="" data-width="450" data-height="800"><div class="iframe_placeholder"
data-iframe="&lt;iframe src=&quot;https://html-classic.itch.zone/html/1/index.html?v=2&amp;amp;a=b&quot; id=&quot;game_drop&quot;&gt;">"""


def test_an_itch_page_leads_to_the_game_at_its_own_size():
    p = on_itch("https://a.itch.io/b", ITCH.replace("{more}", ""))
    assert (p.url, p.width, p.height, p.name) == (
        "https://html-classic.itch.zone/html/1/index.html?v=2&a=b",
        450,
        800,
        "Tom & Jerry by Night",
    )
    assert p.sized and p.page == "https://a.itch.io/b"
    full = on_itch("https://a.itch.io/b", ITCH.replace("{more}", " start_maximized"))
    assert (full.width, full.height, full.sized) == (1280, 720, False)


def test_an_itch_page_that_is_still_being_unpacked():
    page = '<div class="embed_wrapper"><span class="loading_block">Loading game for the first time...</span></div>'
    with pytest.raises(CannotOpen, match="try again"):
        on_itch("https://a.itch.io/b", page)


def test_an_itch_page_with_only_downloads():
    with pytest.raises(CannotOpen, match="runs in the browser"):
        on_itch("https://a.itch.io/b", "<title>A game by Someone</title>")


# --- the web page


@pytest.mark.parametrize(
    ("typed", "address"),
    [
        ("example.com/game", "https://example.com/game"),
        ("  https://example.com/game/?a=1 ", "https://example.com/game/?a=1"),
        ("localhost:5173", "http://localhost:5173"),
        ("127.0.0.1:80/x", "http://127.0.0.1:80/x"),
        ("", None),
        ("my cool game", None),
        ("file:///C:/secret.txt", None),
        ("javascript:alert(1)", None),
        ("https://", None),
        ("https://example.com:notaport/", None),
        ("https://example.com/" + "a" * 2000, None),
    ],
)
def test_addresses(typed, address):
    assert tidy_address(typed) == address


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, worker=False), base_url="http://127.0.0.1:8700") as c:
        yield c


def test_a_link_becomes_a_run_that_waits_its_turn(client):
    first = client.post("/play", data={"url": "example.com/a"}, follow_redirects=False)
    second = client.post("/play", data={"url": "example.com/b"}, follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"] != second.headers["location"]
    s = client.get(second.headers["location"] + "/state").json()
    assert (s["state"], s["url"], s["ahead"]) == ("waiting", "https://example.com/b", 1)
    assert "https://example.com/b" in client.get("/").text


def test_a_bad_address_is_explained_and_kept_in_the_field(client):
    r = client.post("/play", data={"url": 'my "cool" <game>'})
    assert r.status_code == 422 and "a web address" in r.text
    assert "<game>" not in r.text and "&lt;game&gt;" in r.text


def test_another_site_cannot_send_the_bot_somewhere(client):
    r = client.post("/play", data={"url": "http://192.168.0.1/"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert (
        client.post("/play", data={"url": "a.example"}, headers={"origin": "http://127.0.0.1:8700"}, follow_redirects=False).status_code
        == 303
    )


@pytest.mark.parametrize("run", ["nope", "../../secret", "0" * 12, "%2e%2e"])
def test_unknown_runs(client, run):
    assert client.get(f"/run/{run}").status_code == 404 and client.get(f"/run/{run}/state").status_code == 404


def test_runs_cut_short_by_a_restart_say_so(tmp_path):
    with TestClient(create_app(tmp_path, worker=False), base_url="http://127.0.0.1:8700") as c:
        where = c.post("/play", data={"url": "example.com"}, follow_redirects=False).headers["location"]
    with TestClient(create_app(tmp_path, worker=False), base_url="http://127.0.0.1:8700") as c:
        assert "stopped before this finished" in c.get(where).text


# --- the report


def test_text_from_a_game_cannot_break_out_of_the_report(tmp_path):
    evil = "</script><script>alert(1)</script>"
    assert "</script>" not in embed({"text": evil}) and json.loads(embed({"text": evil})) == {"text": evil}
    data = {
        "version": "0",
        "url": "http://x.example/index.html",
        "name": None,
        "width": 1280,
        "height": 720,
        "made": "",
        "took": 1,
        "starts": 1,
        "graphics": None,
        "playable": True,
        "sure": True,
        "states": [{"path": [evil], "answers": [], "buttons": []}],
        "controls": [],
        "rules": [],
        "rules_read_on": "",
        "sizes": [],
        "findings": [{"weight": "broken", "title": "The game threw an error", "detail": evil, "at": 1.0}],
        "session": {
            "seconds": 2,
            "ready_at": 0.5,
            "playing_at": 1,
            "moments": [{"at": 1, "kind": "input", "text": evil, "until": 2}],
            "pictures": [],
            "frames": [],
            "errors": [[1, evil]],
            "downloads": [],
            "sounds": 0,
        },
    }
    write_report(data, tmp_path / "index.html")
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "alert(1)" in html and evil not in html and "<script>alert" not in html
    # The page allows one script, by its hash, and it is the one it has.
    (script,) = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    allowed = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"""<meta http-equiv="Content-Security-Policy" content="script-src 'sha256-{allowed}'">""" in html


def test_one_short_hitch_is_not_a_freeze_and_a_long_one_is():
    game = state(answer("key", "ArrowLeft", 5, 1, flow=7), answer("key", "ArrowRight", 5, 2, flow=7))

    def froze(*frames):
        session = Session(seconds=9, playing_at=1.0, frames=[(2.0 + n, ms) for n, ms in enumerate(frames)])
        return [f.title for f in find([state(), game], session, [], [], {"ok": True}) if "froze" in f.title]

    assert not froze(16, 210, 16)
    assert froze(16, 700) and froze(210, 220, 230)


def test_a_game_is_not_blamed_for_a_computer_without_a_graphics_card():
    game = state(answer("key", "ArrowLeft", 5, 1, flow=7), answer("key", "ArrowRight", 5, 2, flow=7))

    def told(graphics, ms):
        session = Session(seconds=9, playing_at=1.0, frames=[(2.0 + n, ms) for n in range(6)], graphics=graphics)
        return [f.title for f in find([state(), game], session, [], [], {"ok": True}) if "froze" in f.title or "stutters" in f.title]

    assert told("ANGLE (NVIDIA)", 40) and told("ANGLE (NVIDIA)", 900)
    server = "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)"
    assert not told(server, 40) and not told(server, 900)


def test_a_loading_screen_that_stands_still_is_not_the_title(monkeypatch):
    title = np.zeros((360, 640, 3), dtype=np.uint8)
    title[40:120, 80:560] = 200
    title[180:340, 200:440] = (40, 160, 90)
    another = title.copy()  # the same title with another car on it
    another[180:340, 200:440] = (200, 60, 60)
    loading = np.zeros_like(title)
    loading[300:304, 160:360] = (30, 90, 200)
    png = io.BytesIO()
    Image.fromarray(title).save(png, "PNG")

    def first_seen(then):
        s = state()
        s.still, s.ambient = png.getvalue(), 70.0
        player = Player(None, "", [s])
        clock = [0.0]

        async def sleep(seconds):
            clock[0] += seconds

        monkeypatch.setattr(asyncio, "sleep", sleep)
        player.now = lambda: clock[0]
        player.out.pictures = [None]
        player._see = lambda: (loading if clock[0] < 13 else then() if callable(then) else then).astype(np.int16)
        return asyncio.run(player._until_it_shows(0, 40))

    assert first_seen(title) == pytest.approx(13, abs=0.3)
    assert first_seen(another) == pytest.approx(13, abs=0.3)
    noise = np.random.default_rng(1)
    assert first_seen(lambda: noise.integers(0, 255, title.shape)) == pytest.approx(13, abs=0.3)  # a camera flying about
    assert first_seen(255 - title) > 39  # one cut to something else that stands still


def test_many_pages_may_ask_for_files_at_once():
    server = Server(("127.0.0.1", 0), None)  # hasn't got round to answering anybody yet
    waiting = []
    try:
        for _ in range(60):
            waiting.append(socket.create_connection(server.server_address, timeout=2))
    finally:
        for s in waiting:
            s.close()
        server.server_close()
    assert len(waiting) == 60
