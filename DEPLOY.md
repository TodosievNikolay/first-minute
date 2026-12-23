# Putting First Minute online

`serve` on your own computer opens any address and shows everybody everything, so it only listens to that
computer. `serve --public` is the page for strangers. This guide puts it on [Fly.io](https://fly.io) as two
machines:

| | What it does | Size | Runs |
|---|---|---|---|
| **page** (`fly.toml`) | the web page, the line of waiting games, the reports | 1 shared CPU, 512 MB | always |
| **player** (`fly.player.toml`) | plays one game at a time in Chrome | 4 CPUs, 8 GB | only during games, and a minute after |

They are apart for two reasons. The machine with the browsers is the expensive one, and nothing but a game may
start it. And it opens strangers' games: if one ever breaks out of Chrome, it finds no reports, no visitors and no
passwords there.

## What it costs

Worked out from Fly's prices in December 2026 (Frankfurt is about 15% above the listed price; check
[fly.io/pricing](https://fly.io/pricing) before you start):

- the page: about $5 a month, whether anybody comes or not (machine $4.30, 5 GB disk $0.75)
- the player: about $0.21 an hour. A game takes three to ten minutes there, so 1 to 4 cents
- the most it can come to: `FIRSTMINUTE_PER_DAY` games a day. With 100 that is about $4 on a day when every one
  of them takes the full ten minutes.

The player needs a `performance` machine, which Fly's free plan doesn't include. Data that visitors download is extra
($0.02 a GB; a report is 6 to 26 MB).

**If it must cost nothing:** in December 2026 no free host without a card had room for a program that runs four browsers.
What works for nothing is the GitHub Action, where every project has its games played on its own free minutes, and a page
on GitHub Pages with a finished report. The README describes the first, `.github/workflows/page.yml` makes the second.

## Which games it can take

The player has no graphics card, so Chrome computes every picture on the processor. The bot helps by not drawing the frames
it doesn't look at (`unseen.js`). That is enough for 2D and for simple 3D. A big 3D scene with shadows takes a third of
a second a frame, and the bot needs thousands of them. The player gives such a game up after two and a half minutes without
progress, and the visitor reads why. On a computer with a graphics card those games work: `serve` at home plays them.

Reports made there say nothing about freezes and stutter, because those would be the player's and not the game's.

## Before you start

- An account at Fly.io with a card, and [flyctl](https://fly.io/docs/flyctl/install/).
- A name and an e-mail address that may be public. The page shows them, because people whose data it keeps have a right
  to know who has it. It doesn't start without them.

## Step by step

Run everything in the folder of the project. If a name is taken, choose another and write it into the file.

**1. Make the two apps.** The disk for the reports comes by itself with the first `fly deploy`.

```powershell
fly auth login
fly apps create first-minute
fly apps create first-minute-player
```

**2. Fill in `fly.toml`:** the two lines with `FIRSTMINUTE_OPERATOR` and `FIRSTMINUTE_CONTACT`, and the names if you
changed them (`app`, and `FIRSTMINUTE_PLAYER` with the player's name).

**3. Give both the same key.** The player only takes games from somebody who has it. This makes one and
hands it over without showing it:

```powershell
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); $key = [BitConverter]::ToString($b) -replace '-'; fly secrets set "FIRSTMINUTE_PLAYER_KEY=$key" --app first-minute --stage; fly secrets set "FIRSTMINUTE_PLAYER_KEY=$key" --app first-minute-player --stage; Remove-Variable key, b
```

**4. Start them, the player first.**

```powershell
fly deploy --config fly.player.toml --flycast --ha=false
fly deploy --ha=false
```

`--flycast` gives the player an address inside your own network only. `--ha=false` makes one machine of each: two pages
would each have half of the reports.

**5. Look whether it is as it should be.**

```powershell
fly ips list --app first-minute-player
fly status --app first-minute-player
fly logs --app first-minute
```

- The player's list must have a `private` address and **no public one**. Remove a public one with `fly ips release`.
- Open the page. After a few minutes it links to the report of the example game: then page and player have found each
  other and Chrome starts.
  If the link doesn't come, `fly logs` of both apps say why; `fly apps restart first-minute` tries again.
- Send `http://localhost/` and `http://169.254.169.254/`. Both have to be refused at the form.
- Send a game of yours, open the page in a private window, and see that the game isn't listed there.
- Two minutes after the last game `fly status` has to call the player `stopped`. If it doesn't, you pay for it all day.

## Settings

All of them are in `fly.toml`.

| Name | | Meaning |
|---|---|---|
| `FIRSTMINUTE_OPERATOR`, `FIRSTMINUTE_CONTACT` | needed | who runs the page and how to reach them |
| `FIRSTMINUTE_ADDRESS_FROM` | needed | the header with the visitor's address: `fly-client-ip`, or `x-forwarded-for` behind one proxy of your own |
| `FIRSTMINUTE_PLAYER`, `FIRSTMINUTE_PLAYER_KEY` | | where the player is. Without them the page plays the games itself |
| `FIRSTMINUTE_HOST` | | the hosting company, for the privacy text |
| `FIRSTMINUTE_PER_VISITOR` | 10 | games in 24 hours from one address |
| `FIRSTMINUTE_PER_DAY` | 100 | games in 24 hours from everybody |
| `FIRSTMINUTE_LINE` | 20 | games that may wait |
| `FIRSTMINUTE_KEEP_DAYS` | 30 | days until a report is deleted |
| `FIRSTMINUTE_KEEP_GIGABYTES` | 8 | above this the oldest reports go earlier |

If visitors can't be told apart, because the header is wrong, they all count as one. Then the page says after ten games
that the limit is reached: that is the sign to look at `FIRSTMINUTE_ADDRESS_FROM`.

To take a report down, delete its folder: `fly ssh console --app first-minute -C "rm -r /data/<the id from its address>"`.

## What keeps strangers' games in their place

- **A guarded way out** (`guard.py`). Everything the browser loads goes through a proxy that looks names up itself and
  connects to nothing but public addresses. Redirects, pictures, frames, sockets, WebRTC and names that change
  their answer are covered; `tests/test_guard.py` tries each of them in a real browser, once without the guard to know that
  the attempt works.
- **Chrome's own sandbox** is on. With `--public` the bot refuses to start a browser without it.
- **Limits:** one game at a time, 10 minutes and 600 MB each, and no more than two and a half minutes without progress.
- **The page trusts the player with nothing.** It accepts pictures and numbers of a limited size under fixed names, and
  makes the report's page from them itself. The one script in a report is named by its hash, so texts from a game can't run.

## What was tried, and what wasn't

Tried: the tests of the guard, on Windows and Linux; games from itch.io through the guard, on Windows; and after every
push GitHub builds both images, starts them next to each other and has the example played in them.

Not tried yet: the two `fly` files against Fly itself.

## The privacy text

`/rules` says what the program does with data, and takes its numbers from the settings. It was written from
the code and isn't legal advice. If you change what is kept, change `pages/rules.html` with it. Before you advertise the
page, have somebody who knows the law of your country read it, and accept Fly's data processing agreement.
