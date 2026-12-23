# First Minute

**See your browser game through a stranger's first minute.**

Paste a link. A bot that has never seen the game finds its own way in, works out the controls, plays, and
shows you where it got lost: a replay you can scrub, the way in screen by screen, every input with the
delay before something changes, and what the big web portals would say.

It needs no code, no SDK and no access to your project. The address is enough. An itch.io page works too:
the game is played at the size its page gives it. A game that isn't online yet can be a folder.

**[Look at a finished report](https://todosievnikolay.github.io/first-minute/reports/example/index.html)** ·
[the project's page](https://todosievnikolay.github.io/first-minute/)

![The top of a report: a replay of the bot playing Moth, and next to it what it found](firstminute/pages/report.png)

*The report for [Moth](firstminute/example/moth.html), a small game with five faults planted in it.*

## What it notices

- **The way in:** how many presses and seconds lie between the link and the first move.
- **Controls:** which of 16 keys, the mouse and the buttons do something, how many milliseconds pass before
  the screen changes, and whether there's a sound.
- **Traps:** keys and clicks that throw the player back to the title, dead ends, screens that stand still.
- **Faults:** errors, files that don't load, freezes, a crashed tab, a game that dies without `localStorage`.
- **Portals:** 12 checks taken from the published requirements of Poki and CrazyGames.

It can't tell whether your game is fun, and it doesn't pretend to.

## In your project, after every push

Save this in your game's repository as `.github/workflows/first-minute.yml`, and GitHub has the bot play each new version.
For public repositories GitHub's standard computers cost nothing.

```yaml
name: first minute
on: [push]

jobs:
  play:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v7
      # If your game has to be built, build it here.
      - uses: TodosievNikolay/first-minute@v0.3.0
        with:
          game: .              # the folder with index.html, or an address
          fail-on: broken      # or: costly, never
```

What the bot found stands on the page of the run, with a link to the report. `fail-on` decides what turns the check red:

- `broken`: an error, a crash, a key that throws the player out, or a game the bot can't get into
- `costly`: all that, and whatever costs players, such as a missing file
- `never`: nothing, the check only tells

All settings and results are in [action.yml](action.yml).

A game takes three to ten minutes there. GitHub's computers have no graphics card, so big 3D scenes are too much for them:
the bot gives up after two and a half minutes without progress and says why.

## Run it

Needs Python 3.11+ and an installed Chrome or Edge. Windows:

```powershell
git clone https://github.com/TodosievNikolay/first-minute
cd first-minute
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m firstminute serve          # then open http://127.0.0.1:8700
```

On Linux and macOS it's `python3 -m venv .venv` and `.venv/bin/python`. It was written and tried on Windows.

To see it work without a game of your own, press “Let it play an example game” on that page. Without the page:

```powershell
.\.venv\Scripts\python.exe -m firstminute example          # or the address of a game, or its folder
```

A game takes one to five minutes, long menus and heavy 3D the longest. Games are played one at a time, because two at
once would slow each other down. Reports are plain folders in `runs/`: open `index.html`, or read
`report.json`. A folder can be zipped and sent; the report needs no server.

## How it works

1. **Scout** (`scout.py`). The game is started many times from the same random seed, on a clock the scout
   controls (`clock.js`, from [Twelve Frames](https://github.com/TodosievNikolay/twelve-frames)). One run
   does nothing, each of the others does one thing. Whatever differs was caused by that one thing, so
   drifting clouds don't count. The most inviting step that leads somewhere new is taken, and it all
   starts again from there, until something moves for as long as a key is held. Buttons drawn on a canvas
   are found on the picture: anything that looks like a word or a box is clicked once. Dead ends are left
   again, and steps that turn out not to matter are taken out of the way in.
2. **Play** (`play.py`). A first visit with an empty cache, in real time. The bot uses only what the game was
   seen to answer to, notices when it's out of the game, and gets back the way a player would.
3. **Check** (`checks.py`). The same path at five portal sizes, and once with storage blocked.
4. **Report** (`findings.py`, `report.py`). Every finding names what was seen and, if there is one, the second
   of the replay that shows it.

When the bot isn't sure it reached the game and not just a menu, the report says so and makes no claims
about the way in or about how long a try lasted.

**Being a good visitor.** The game's files are kept after the first download, so dozens of starts cost its
server about two visits. The bot presses things without knowing what they do, so its browser may load files
and nothing else: no scores, no statistics, no player names, no multiplayer connections. The report says what
the game wanted to send. Buttons that lead to other people (online, friends, rooms) or to accounts are left alone.

**Tried on strangers' games.** In December 2026 it played 14 games from itch.io, and its reports were compared
with what the authors say and with what can be seen in the replays. It got into 12 of them, from a golf course to a flight
simulator of 94 MB. In a puzzle it reached the board and said it didn't find out how to play. One game asks for a
name first, and the bot fills in no forms.

## On the internet

`serve` opens any address this computer can, so it listens to this computer only. `serve --public` is for strangers:

- The bot gets out through a proxy that connects to public addresses and nothing else (`guard.py`). Redirects, frames,
  sockets, WebRTC and names that change their answer are covered, and each is tried in a real browser by the tests.
- Chrome's sandbox has to be on, and a game may take 10 minutes and 600 MB at most.
- Visitors have a limit per day, see only their own games, and can delete them. Reports go after 30 days. No accounts, no
  statistics, one cookie.
- The browsers can run on a second machine (`player.py`) that switches itself off between games and knows nothing about
  visitors.

Nobody runs such a page for the public yet: it needs a computer that costs money. [DEPLOY.md](DEPLOY.md) puts it on Fly.io
step by step, says what it costs, and what hasn't been tried yet.

## What it can't do yet

- Read. A game whose way in has to be read, dragged or typed stops the bot, and the report says so.
- Tell a menu from a board game. Both answer once per press; the report calls that "not sure". The same goes for
  games of timing, where all a player does is stop a clock.
- Judge difficulty. The bot presses things; it doesn't aim or plan.
- Heavy 3D on a computer without a graphics card, which is what most servers are. It gives up and says so.
- Touch screens, gamepads, games that need a login, and online play: nothing the game sends gets out.
- Repeat runs exactly in games that compute in a Web Worker or talk to a live server. The `noise` number in
  `report.json` shows how much two identical runs differed.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_parts.py tests/test_site.py tests/test_player.py   # no browser, half a minute
.\.venv\Scripts\python.exe -m pytest tests/test_guard.py     # attempts to reach private addresses from a real browser
.\.venv\Scripts\python.exe -m pytest tests/test_examine.py   # whole games in a real browser, a few minutes
```

The games in `tests/games` and `firstminute/example` were written with known faults: a key that answers after exactly 12 frames, a
button that only exists as pixels, one error, a level that ends after five seconds. The tests check that the bot finds
those, with the right numbers, and that a game without faults gets no complaints.

The portal rules were read on 2026-12-22 and change without notice; every rule in a report links to its source.

[MIT](LICENSE)
