"""Whole examinations of small games that were written with known faults, in a real browser."""

import asyncio
import gzip
import json
import time
from pathlib import Path

import pytest

from firstminute import browser
from firstminute.__main__ import HOME, play
from firstminute.browser import ClockedPage, launch
from firstminute.examine import examine
from firstminute.place import CannotOpen
from tests.conftest import Quiet


def titles(data, weight=None):
    return [f["title"] for f in data["findings"] if weight in (None, f["weight"])]


def rule(data, start):
    return next(r for r in data["rules"] if r["rule"].startswith(start))


def answers(data):
    return {a["name"]: a for a in data["states"][-1]["answers"]}


# --- the way in


def test_it_presses_play_and_not_settings(known):
    data, _, _ = known
    assert data["playable"] and data["states"][-1]["path"] == ["“Play”"]


def test_it_finds_an_unusual_key_and_waits_out_a_countdown(countdown):
    assert countdown["playable"]
    assert countdown["states"][-1]["path"][0] == "Z"
    seen = {n for n, a in answers(countdown).items() if a["seen"]}
    assert {"W", "A", "S", "D"} <= seen and not {"Left arrow", "Right arrow", "Up arrow", "Down arrow"} & seen
    assert "The arrow keys don't move the player" in titles(countdown)


def test_it_finds_a_drawn_button_waits_for_the_level_and_leaves_the_menu(drawn):
    assert drawn["playable"]
    click, confirm = drawn["states"][-1]["path"]
    assert click.startswith("a click at") and abs(int(click.split("%, ")[1][:-1]) - 80) <= 3
    assert confirm == "X"
    assert {n for n, a in answers(drawn).items() if a["seen"]} == {"Left arrow", "Right arrow", "Up arrow", "Down arrow"}


def test_a_still_screen_after_a_moving_title_is_not_a_pause(moth):
    assert moth["playable"] and moth["sure"]
    path = moth["states"][-1]["path"]
    assert len(path) == 3 and all(step.startswith("a click at") for step in path)


def test_a_hidden_canvas_is_not_the_picture(drawn):
    assert all(s["canvas"]["visible"] == 1 for s in drawn["sizes"])


# --- what the game answers to


def test_the_controls_are_measured_to_the_frame(known):
    got = answers(known[0])
    for arrow in ("Left arrow", "Right arrow", "Up arrow", "Down arrow"):
        assert got[arrow]["first_frame"] == 1, arrow
    assert got["Space"]["first_frame"] == 12 and got["Space"]["sound"]
    # 200 x 120 pixels of 1280 x 720
    assert abs(got["Space"]["peak"] - 2.6) < 0.1 and got["Space"]["end"] == 0
    for silent in ("A", "D", "W", "S", "Shift", "Z", "E", "Enter", "Esc", "P"):
        assert not got[silent]["seen"], silent


def test_two_runs_without_input_are_identical(known, countdown):
    assert known[0]["states"][-1]["noise"] == 0 and countdown["states"][-1]["noise"] == 0


def test_a_slow_answer_is_reported_with_its_delay(known):
    slow = next(f for f in known[0]["findings"] if f["title"] == "Slow to answer")
    assert "Space: 200 ms" in slow["detail"] and "arrow" not in slow["detail"]


# --- faults


def test_a_key_that_ends_the_game_is_broken(known):
    assert "X throws the player out of the game" in titles(known[0], "broken")


def test_an_error_is_reported_once_with_its_text(known):
    errors = [f for f in known[0]["findings"] if f["title"] == "The game threw an error"]
    assert len(errors) == 1 and "planted error" in errors[0]["detail"] and errors[0]["at"] is not None


def test_dying_and_coming_back_is_seen(known):
    data = known[0]
    outs = [m for m in data["session"]["moments"] if m["kind"] == "out"]
    assert len(outs) >= 2 and all("Retry" in m["text"] for m in outs)
    lasted = outs[0]["at"] - data["session"]["playing_at"]
    assert 2.5 < lasted < 6  # five seconds from the press on Play, part of which is the way in
    assert outs[0]["until"] is not None


def test_a_game_in_a_folder_with_packed_files(tmp_path):
    game = (Path(__file__).parent / "games" / "countdown.html").read_text(encoding="utf-8")
    before, script = game.split("<script>")
    (tmp_path / "game").mkdir()
    (tmp_path / "game" / "index.html").write_text(before + '<script src="game.js.gz"></script>', encoding="utf-8")
    (tmp_path / "game" / "game.js.gz").write_bytes(gzip.compress(script.split("</script>")[0].encode()))
    data = asyncio.run(play(str(tmp_path / "game"), tmp_path / "report", 5, public=False))
    assert data["name"] == "Any key, a countdown, then WASD" and data["url"] == str(tmp_path / "game")
    assert data["playable"] and data["sure"] and not any(f["weight"] == "broken" for f in data["findings"])
    page = (tmp_path / "report" / "index.html").read_text(encoding="utf-8")
    assert f'href="{HOME}"' in page and "127.0.0.1" not in page.split('<script type="application/json"')[0]


def test_the_five_planted_faults_of_the_example_are_found(moth):
    assert moth["name"] == "Moth, a game with five planted faults" and moth["url"].startswith("https://github.com/")
    found = titles(moth)
    assert "3 presses before the first move" in found
    assert "WASD doesn't move the player" in found
    assert "1 file could not be loaded" in found
    assert "The game doesn't start when the browser blocks storage" in found
    assert any(t.startswith("The picture is cut off at") for t in found)


def test_a_game_without_faults_gets_no_broken_or_costly_findings(countdown):
    assert not titles(countdown, "broken") and not titles(countdown, "costly")


# --- portals


def test_storage_blocked_by_the_browser_is_noticed(known, countdown):
    assert not known[0]["storage"]["ok"] and "denied" in known[0]["storage"]["errors"][0]
    assert "The game doesn't start when the browser blocks storage" in titles(known[0])
    assert countdown["storage"]["ok"]


def test_portal_rules(known, countdown):
    data = known[0]
    assert rule(data, "No outgoing links")["verdict"] == "fail" and "elsewhere.example" in rule(data, "No outgoing links")["found"]
    assert rule(data, "Playing must not scroll")["verdict"] == "fail" and "Space" not in rule(data, "Playing must not scroll")["found"]
    assert rule(data, "Text at least 11 px")["found"] == "“Tiny print” is 9 px"
    assert rule(data, "Scales to")["verdict"] == "fail"
    assert rule(data, "A maximum of 1 click")["verdict"] == "pass"
    assert {r["rule"] for r in countdown["rules"] if r["verdict"] == "fail"} == set()


def test_a_canvas_that_does_not_scale_is_cut_off_at_small_sizes(known, countdown):
    small = next(s for s in known[0]["sizes"] if s["width"] == 640)
    assert abs(small["canvas"]["visible"] - 0.25) < 0.01
    assert all(s["canvas"]["visible"] == 1 for s in countdown["sizes"])


# --- being a good visitor


def test_the_game_is_downloaded_a_few_times_not_once_per_run(known):
    assert known[0]["starts"] > 20
    assert Quiet.seen["/known.html"] <= 2  # one for the scout, one for the timed first visit


def test_big_files_are_not_downloaded_again_for_every_start(drawn):
    # The scout's first look comes before the click that loads it, so allow the runs of one round.
    assert drawn["starts"] > 60 and Quiet.seen["/big.bin"] <= 3


def test_the_bot_sends_nothing_not_even_while_playing(known):
    data, out, _ = known
    assert "POST" not in Quiet.seen
    assert len(data["session"]["held"]) >= 2  # a request and a beacon
    assert not any("score" in f["detail"] for f in data["findings"])  # and doesn't blame the game for it
    assert "tried to send something" in (out / "index.html").read_text(encoding="utf-8")


# --- the report


def test_the_report_stands_on_its_own(known):
    data, out, steps = known
    html = (out / "index.html").read_text(encoding="utf-8")
    assert "planted error" in html and "X throws the player out of the game" in html
    assert json.loads((out / "report.json").read_text(encoding="utf-8"))["url"] == data["url"]
    assert len(list((out / "replay").glob("*.jpg"))) == len(data["session"]["pictures"]) > 20
    assert len(list((out / "screens").glob("*.png"))) == len(data["states"])
    assert len(list((out / "sizes").glob("*.png"))) == len(data["sizes"])
    assert steps[0] == "Opening the game" and steps[-1] == "Done"


def test_the_report_opened_from_a_folder_runs_its_own_script_and_no_other(known):
    async def look():
        async with launch() as browser:
            page = await browser.new_page()
            await page.goto((known[1] / "index.html").as_uri())
            await page.evaluate("""() => {
              document.body.append(Object.assign(document.createElement('script'), { textContent: 'window.hacked = 1' }));
              document.body.insertAdjacentHTML('beforeend', '<img src="x" onerror="window.hacked = 2">');
            }""")
            await page.click("#play")
            await page.wait_for_timeout(700)
            return await page.evaluate("""() => [
              document.querySelectorAll('#lanes .track').length,
              document.querySelector('#frame').naturalWidth,
              window.hacked ?? null,
            ]""")

    lanes, width, hacked = asyncio.run(look())
    assert lanes >= 3 and width > 0 and hacked is None


def test_a_game_that_draws_too_slowly_without_a_graphics_card_is_given_up(games, tmp_path, monkeypatch):
    monkeypatch.setenv("FIRSTMINUTE_NO_GRAPHICS_CARD", "1")
    monkeypatch.setattr("firstminute.examine.NO_NEWS", 3)
    began = time.monotonic()
    with pytest.raises(CannotOpen, match="graphics card"):
        asyncio.run(examine(f"{games}/heavy.html", tmp_path, say=lambda _: None))
    assert time.monotonic() - began < 30


COUNT = """for (const T of [WebGLRenderingContext]) {
  const draw = T.prototype.drawArrays;
  T.prototype.drawArrays = function (...a) { window.really = (window.really ?? 0) + 1; return draw.apply(this, a); };
}
"""


def test_leaving_unseen_frames_undrawn_changes_no_picture(games, monkeypatch):
    async def look(tab, game):
        page = await ClockedPage.open(tab, f"{games}/{game}", width=320, height=180, before="" if browser.no_graphics_card() else COUNT)
        shots = []
        for frames in (120, 1, 2, 3, 30, 90):
            await page.step(frames)
            shots.append(await page.shot())
        really = await page.page.evaluate("window.really")
        await page.close()
        return shots, really

    async def both(game):
        async with launch() as tab:
            monkeypatch.delenv("FIRSTMINUTE_NO_GRAPHICS_CARD", raising=False)
            every = await look(tab, game)
            monkeypatch.setenv("FIRSTMINUTE_NO_GRAPHICS_CARD", "1")
            return every, await look(tab, game)

    monkeypatch.setattr(browser, "UNSEEN", COUNT + browser.UNSEEN)
    (shots, drawn), (same, fewer) = asyncio.run(both("webgl.html"))
    assert shots == same and len(set(shots)) == len(shots)
    assert drawn == 247 and fewer < 60
    # A game that draws only when something has changed is drawn every time.
    (shots, drawn), (same, fewer) = asyncio.run(both("webgl.html?change"))
    assert shots == same and drawn == fewer == 12
