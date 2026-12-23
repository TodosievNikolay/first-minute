"""The page on the internet: limits, who sees what, how long things stay."""

import asyncio
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from firstminute import __version__, guard
from firstminute.site import DAY, Misconfigured, Site, Visitors, network
from firstminute.web import create_app

SITE = Site("Ada Example", "ada@example.com", "Some Hosting", "x-forwarded-for", per_visitor=3, per_day=8, line=5, keep_days=30)
SET = {"FIRSTMINUTE_OPERATOR": "Ada", "FIRSTMINUTE_CONTACT": "ada@example.com", "FIRSTMINUTE_ADDRESS_FROM": "Fly-Client-IP"}


# --- settings


def test_settings_come_from_the_environment():
    site = Site.from_environment({**SET, "FIRSTMINUTE_PER_VISITOR": "4", "FIRSTMINUTE_KEEP_GIGABYTES": "2.5"})
    assert (site.operator, site.address_from, site.per_visitor, site.keep_gigabytes) == (
        "Ada",
        "fly-client-ip",
        4,
        2.5,
    )


@pytest.mark.parametrize("name", SET)
def test_it_does_not_start_without_a_name_a_contact_or_a_way_to_tell_visitors_apart(name):
    with pytest.raises(Misconfigured, match=name):
        Site.from_environment({**SET, name: " "})


@pytest.mark.parametrize("value", ["many", "0", "-1", "1.5"])
def test_a_limit_has_to_be_a_number(value):
    with pytest.raises(Misconfigured, match="PER_VISITOR"):
        Site.from_environment({**SET, "FIRSTMINUTE_PER_VISITOR": value})


# --- counting visitors


def test_what_counts_as_one_visitor():
    assert network("81.2.69.160") != network("81.2.69.161")
    assert network("2a02:a31b:1:2::1") == network("2a02:a31b:1:2:ffff::9") != network("2a02:a31b:1:3::1")
    assert network("::ffff:81.2.69.160") == network("81.2.69.160")
    assert network(None) == network("") == network("nonsense") == "unknown"


def test_a_limit_lasts_a_day_and_survives_a_restart(tmp_path):
    now = [1_000_000.0]
    v = Visitors(tmp_path, 2, lambda: now[0])
    who = v.scrambled("81.2.69.160")
    v.count(who)
    now[0] += 3600
    v.count(who)
    again = Visitors(tmp_path, 2, lambda: now[0])
    assert again.scrambled("81.2.69.160") == who
    assert again.wait(who) == DAY - 3600 and again.wait(again.scrambled("81.2.69.161")) == 0 and again.today() == 2
    now[0] += DAY - 3600
    assert again.wait(who) == 0 and again.today() == 1


def test_addresses_are_not_written_down(tmp_path):
    v = Visitors(tmp_path, 2)
    v.count(v.scrambled("81.2.69.160"))
    assert "81.2.69" not in v.file.read_text(encoding="utf-8")
    assert v.scrambled("81.2.69.160") != Visitors(tmp_path / "..", 2).scrambled("81.2.69.160")  # another key, another form
    v.clock = lambda: time.time() + DAY + 1
    v.forget()
    assert json.loads(v.file.read_text(encoding="utf-8"))["asked"] == {}


# --- the page


@pytest.fixture
def online(tmp_path, monkeypatch):
    async def check(url):
        if "private" in url:
            raise guard.Unreachable("private is an address inside a private network")

    monkeypatch.setattr(guard, "check", check)
    app = create_app(tmp_path, worker=False, site=SITE)

    class Online:
        desk = app.state.desk
        runs = tmp_path

        def browser(self):
            return TestClient(app, base_url="https://firstminute.example")

    with TestClient(app, base_url="https://firstminute.example"):
        yield Online()


def send(browser, url="https://game.example/", address="81.2.69.160", **headers):
    return browser.post("/play", data={"url": url}, headers={"x-forwarded-for": address, **headers}, follow_redirects=False)


def run_of(answer) -> str:
    assert answer.status_code == 303, answer.text
    return answer.headers["location"].removeprefix("/run/")


def finish(online, run, state="done"):
    online.desk.waiting.remove(run)
    online.desk.senders.pop(run, None)
    online.desk.save(run, {**online.desk.read(run), "state": state, "name": "My game", "broken": 1, "costly": 0})


def test_addresses_the_bot_cannot_open_are_refused_at_the_form(online):
    r = send(online.browser(), "https://private.example/")
    assert r.status_code == 422 and "private network" in r.text and online.desk.every() == []
    r = send(online.browser(), "https://me:secret@game.example/")
    assert r.status_code == 422 and "secret" not in r.text


def test_one_game_at_a_time_and_so_many_a_day(online):
    browser = online.browser()
    first = run_of(send(browser))
    r = send(browser, "https://other.example/")
    assert r.status_code == 429 and f"/run/{first}" in r.text
    r = send(online.browser(), "https://other.example/")  # somebody else in the same house
    assert r.status_code == 429 and first not in r.text and "game.example" not in r.text
    finish(online, first)
    for _ in range(2):
        finish(online, run_of(send(browser)))
    r = send(browser)
    assert r.status_code == 429 and "3 games in 24 hours" in r.text and "in 24 hours." in r.text
    assert send(browser, address="81.2.69.161").status_code == 303


def test_an_address_a_visitor_made_up_changes_nothing(online):
    run_of(send(online.browser(), address="5.5.5.5, 81.2.69.160"))
    assert send(online.browser(), address="6.6.6.6, 81.2.69.160").status_code == 429


def test_deleting_games_does_not_give_the_limit_back(online):
    browser = online.browser()
    for _ in range(3):
        assert browser.post(f"/run/{run_of(send(browser))}/delete", follow_redirects=False).status_code == 303
    assert online.desk.every() == [] and send(browser).status_code == 429


def test_the_line_and_the_day_have_an_end(online):
    waiting = [run_of(send(online.browser(), address=f"81.2.69.{n}")) for n in range(4)]  # the example waits too
    assert "waiting already" in send(online.browser(), address="81.2.70.1").text
    for run in waiting:
        finish(online, run)
    for n in range(4):
        finish(online, run_of(send(online.browser(), address=f"81.2.71.{n}")))
    r = send(online.browser(), address="81.2.72.1")
    assert r.status_code == 429 and "tomorrow" in r.text


def test_everybody_sees_and_deletes_only_their_own_games(online):
    mine, other = online.browser(), online.browser()
    run = run_of(send(mine, "https://game.example/secret-link"))
    finish(online, run)
    run_of(send(other, "https://second.example/", address="81.2.69.161"))
    assert "My game" in mine.get("/").text and "second.example" not in mine.get("/").text
    assert "My game" not in other.get("/").text and "My game" not in online.browser().get("/").text
    for stranger in (other, online.browser()):
        assert stranger.post(f"/run/{run}/delete").status_code == 404
    assert mine.post("/run/example/delete").status_code == 404
    assert mine.post(f"/run/{run}/delete", headers={"origin": "https://evil.example"}).status_code == 403
    assert (online.runs / run).exists()
    assert mine.post(f"/run/{run}/delete", follow_redirects=False).status_code == 303
    assert not (online.runs / run).exists() and mine.get(f"/run/{run}").status_code == 404


def test_the_cookie_is_out_of_reach_and_not_in_the_notes(online):
    browser = online.browser()
    r = send(browser)
    cookie = r.headers["set-cookie"].lower()
    assert all(word in cookie for word in ("httponly", "secure", "samesite=lax", f"max-age={30 * DAY}"))
    note = online.desk.file(run_of(r)).read_text(encoding="utf-8")
    assert browser.cookies["mine"] not in note and "81.2.69" not in note
    assert "owner" not in browser.get(r.headers["location"] + "/state").json()
    assert "set-cookie" not in online.browser().get("/").headers


def test_a_game_being_played_stays_and_a_waiting_one_leaves_the_line(online):
    browser = online.browser()
    run = run_of(send(browser))
    online.desk.waiting.remove(run)
    online.desk.playing = run
    assert browser.post(f"/run/{run}/delete").status_code == 409 and online.desk.read(run)
    online.desk.playing = None
    online.desk.waiting.append(run)
    browser.post(f"/run/{run}/delete")
    assert run not in online.desk.waiting


@pytest.mark.parametrize("part", ["run.json", "log.txt", "../visitors.json", "%2e%2e/visitors.json", "replay", "screens/../run.json", ""])
def test_the_notes_of_a_run_are_not_for_visitors(online, part):
    run = run_of(send(online.browser()))
    folder = online.runs / run
    (folder / "log.txt").write_text("details")
    (folder / "report.json").write_text("{}")
    assert online.browser().get(f"/runs/{run}/{part}").status_code == 404
    assert online.browser().get("/runs/visitors.json").status_code == 404
    assert online.browser().get(f"/runs/{run}/report.json").status_code == 200


def test_the_rules_say_what_the_program_does(online):
    text = online.browser().get("/rules").text
    assert "Ada Example" in text and "mailto:ada@example.com" in text and "Some Hosting" in text
    assert "at most 3 in 24 hours" in text and text.count("30 days") == 2 and "24 hours" in text
    assert "/rules" in online.browser().get("/").text


def test_headers_and_the_size_of_a_form(online):
    r = online.browser().get("/")
    assert "script-src 'self';" in r.headers["content-security-policy"] and "max-age" in r.headers["strict-transport-security"]
    assert "x-robots-tag" not in r.headers
    assert online.browser().get("/run/nope").headers["x-robots-tag"] == "noindex"
    assert send(online.browser(), "https://x.example/" + "a" * 20_000).status_code == 413
    assert online.browser().post("/play", content=iter([b"url=x"])).status_code == 413  # no size given


def test_a_page_has_no_script_of_its_own(online):
    run = run_of(send(online.browser()))
    for path in ("/", "/rules", f"/run/{run}"):
        assert not re.search(r"<script(?! src=)|\son\w+=", online.browser().get(path).text)


def test_health(online):
    assert online.browser().get("/health").json() == {"ok": True, "version": __version__, "waiting": 1}


# --- keeping house


def test_after_a_restart_the_line_goes_on_but_not_for_ever(tmp_path):
    first = create_app(tmp_path, worker=False, site=SITE).state.desk
    a, b, c = (first.take(f"https://{name}.example/") for name in "abc")
    for n, run in enumerate((a, b, c)):
        first.save(run, {**first.read(run), "asked": n})
    first.save(a, {**first.read(a), "state": "playing", "tries": 1})
    first.save(b, {**first.read(b), "state": "playing", "tries": 2})
    second = create_app(tmp_path, worker=False, site=SITE).state.desk
    second.pick_up()
    assert second.waiting == [a, c]
    assert second.read(b)["state"] == "failed"


def test_old_reports_go_and_then_the_oldest_when_there_are_too_many(tmp_path):
    site = Site("a", "b", per_visitor=1, keep_days=30, keep_gigabytes=0.00001)  # 10 kB
    desk = create_app(tmp_path, worker=False, site=site).state.desk
    desk.make_example()
    runs = [desk.take("https://x.example/") for _ in range(5)]
    for days, run in zip((31, 3, 2, 1, 40), runs, strict=True):
        desk.save(run, {**desk.read(run), "state": "done", "asked": time.time() - days * DAY})
        (desk.runs / run / "replay").mkdir()
        (desk.runs / run / "replay" / "0000.jpg").write_bytes(bytes(4000))
    desk.save(runs[4], {**desk.read(runs[4]), "state": "waiting"})
    desk.tidy()
    left = {f.name for f in desk.runs.iterdir() if f.is_dir()}
    assert left == {"example", runs[2], runs[3], runs[4]}  # 31 days old; no room for the third; one still waits


def test_on_your_own_computer_nothing_is_ever_deleted(tmp_path):
    desk = create_app(tmp_path, worker=False).state.desk
    run = desk.take("https://x.example/")
    desk.save(run, {**desk.read(run), "state": "done", "asked": 0})
    desk.tidy()
    assert desk.read(run)


def test_a_player_elsewhere_needs_a_real_key():
    with pytest.raises(Misconfigured, match="PLAYER_KEY"):
        Site.from_environment({**SET, "FIRSTMINUTE_PLAYER": "http://player/", "FIRSTMINUTE_PLAYER_KEY": "short"})
    site = Site.from_environment({**SET, "FIRSTMINUTE_PLAYER": "http://player/", "FIRSTMINUTE_PLAYER_KEY": "k" * 32})
    assert (site.player, site.player_key) == ("http://player", "k" * 32)


# --- how a game is played


class Process:
    """Stands for the bot."""

    def __init__(self, lines: list[str], code: int):
        self.lines, self.returncode = lines, code
        self.stdout = self

    async def __aiter__(self):
        for line in self.lines:
            yield line.encode() + b"\n"

    async def wait(self):
        return self.returncode


def played(desk, monkeypatch, lines, code) -> tuple[dict, list[str]]:
    seen = []

    async def start(*command, **_):
        seen.extend(command)
        return Process(lines, code)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    run = desk.take("https://x.example/")
    asyncio.run(desk.play(run))
    return desk.read(run), seen


def test_strangers_games_go_through_the_guard_and_your_own_do_not(tmp_path, monkeypatch):
    online = create_app(tmp_path / "a", worker=False, site=SITE).state.desk
    assert "--public" in played(online, monkeypatch, [], 1)[1]
    at_home = create_app(tmp_path / "b", worker=False).state.desk
    assert "--public" not in played(at_home, monkeypatch, [], 1)[1]


def test_a_stranger_gets_no_details_of_a_crash(tmp_path, monkeypatch, capfd):
    crash = ["Opening the game", "Traceback (most recent call last):", '  File "/srv/secret/path.py"', "KeyError: 'x'"]
    online = create_app(tmp_path / "a", worker=False, site=SITE).state.desk
    info, _ = played(online, monkeypatch, crash, 1)
    assert info["state"] == "failed" and "fault of First Minute" in info["why"]
    assert "secret/path" in capfd.readouterr().err  # whoever runs the page finds it in the log
    info, _ = played(online, monkeypatch, ["Cannot open https://x.example/: it loads more than 600 MB"], 2)
    assert "600 MB" in info["why"]


# --- at home


def test_another_name_for_this_computer_is_refused_at_home(tmp_path):
    app = create_app(tmp_path, worker=False)
    assert TestClient(app, base_url="http://rebound.example:8700").get("/").status_code == 400
    home = TestClient(app, base_url="http://localhost:8700")
    assert home.get("/").status_code == 200 and home.get("/rules").status_code == 404


def test_the_example_is_made_once_per_version(tmp_path):
    app = create_app(tmp_path, worker=False)
    home, desk = TestClient(app, base_url="http://localhost:8700"), app.state.desk
    assert "/example" in home.get("/").text
    for _ in range(2):
        assert home.post("/example", follow_redirects=False).headers["location"] == "/run/example"
    assert desk.waiting == ["example"]
    desk.save("example", {**desk.read("example"), "state": "done", "broken": 0, "costly": 4})
    assert "/runs/example/index.html" in home.get("/").text and "Played before" not in home.get("/").text
    desk.save("example", {**desk.read("example"), "version": "0"})
    assert desk.example() is None
