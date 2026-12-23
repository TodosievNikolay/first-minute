"""Turning what was measured into what a developer should look at first.

Nothing here is a guess about fun. Every finding names something that was seen and where to see it.
"""

import re
from dataclasses import dataclass

from firstminute.checks import Rule
from firstminute.play import Session
from firstminute.scout import MOVES, PAUSE_KEYS, Answer, State

FRAME = 1000 / 60
#: Slower than this between a press and the first visible change reads as lag.
SLOW_ANSWER = 100
#: Below this share of the screen, in percent, a late change may be a wheel turning on a kart that stands
#: still. The real answer comes once the player moves, and the scout didn't wait for that.
SURE = 0.1
FREEZE = 200
LONG_FREEZE = 500  # nobody misses this one
#: A first try of this many seconds isn't short for a game nobody has explained yet.
LONG_ENOUGH = 20
#: What a game's own code says when a request it sent was stopped.
UNSENT = re.compile(r"fetch|network|xhr|xmlhttp|websocket|load failed", re.IGNORECASE)

#: broken: a player loses the game or part of it. costly: some players leave here. look: worth a look.
ORDER = {"broken": 0, "costly": 1, "look": 2}


@dataclass
class Finding:
    weight: str
    title: str
    detail: str
    at: float | None = None  # second of the replay that shows it


@dataclass
class Group:
    """Inputs that do exactly the same thing: Left arrow and A, say."""

    names: list[str]
    codes: list[str]
    milliseconds: int
    peak: float
    sound: bool
    effect: str


def controls(state: State) -> list[Group]:
    """What the game answers to, with keys that have the same effect together."""
    groups: dict[tuple, Group] = {}
    for a in state.answers:
        if not a.seen or a.act.kind == "button":
            continue
        key = (a.first_frame, a.peak, a.end, a.sound, a.act.kind == "key")
        if key in groups:
            groups[key].names.append(str(a.act))
            groups[key].codes.append(a.act.code)
        else:
            groups[key] = Group([str(a.act)], [a.act.code], round(a.first_frame * FRAME), a.peak, a.sound, effect(a))
    return sorted(groups.values(), key=lambda g: (g.codes[0] not in MOVES, g.names[0]))


def effect(a: Answer) -> str:
    if a.back_to is not None:
        return "leaves the game"
    if a.pauses:
        return "the game stands still"
    if a.new_screen:
        return "most of the screen changes"
    if a.end < 0.02:
        return "a change that passes within a second"
    return "a change that stays"


def seconds(t: float) -> str:
    return f"{int(t // 60)}:{int(t % 60):02d}"


def screen_name(states: list[State], i: int) -> str:
    return "the first screen" if i == 0 else f"the screen after {states[i].path[-1]}"


def find(
    states: list[State], session: Session, rules: list[Rule], sizes: list[dict], storage: dict, *, sized: bool = False
) -> list[Finding]:
    found: list[Finding] = []
    game = states[-1]

    def add(weight, title, detail, at=None):
        found.append(Finding(weight, title, detail, at))

    # --- did it survive?
    for m in session.moments:
        if m.kind == "crash":
            add("broken", "The browser tab crashed", "The page with the game died while the bot was playing.", m.at)
    errors: dict[str, list[float]] = {}
    for at, text in session.errors:
        if session.held and UNSENT.search(text):
            continue  # the bot's own doing
        errors.setdefault(text, []).append(at)
    for text, times in list(errors.items())[:5]:
        add("broken", "The game threw an error", f"{text}{f' ({len(times)} times)' if len(times) > 1 else ''}", times[0])
    lost = [d for d in session.downloads if d["failed"] or (d["status"] or 0) >= 400]
    if lost:
        names = ", ".join(d["url"].split("?")[0].rsplit("/", 1)[-1] or d["url"] for d in lost[:4])
        # A game may have a spare for a missing sound, or not use the file at all.
        add(
            "costly" if game.playable else "broken",
            f"{len(lost)} file{'s' * (len(lost) > 1)} could not be loaded",
            names + (". The game went on without. Does a player miss anything?" if game.playable else ""),
            lost[0]["at"],
        )
    if not storage["ok"]:
        add(
            "costly",
            "The game doesn't start when the browser blocks storage",
            f"Inside a portal's frame some browsers refuse localStorage. {(storage['errors'] or [''])[0]}".strip(),
        )

    # --- could a stranger get in?
    fields = list(dict.fromkeys(f for s in states for f in s.fields))
    if fields:
        names = ", ".join(f"“{f}”" for f in fields[:3])
        add(
            "look" if game.playable else "costly",
            "The game asks a new player to type something",
            f"{names}. {'The bot got in without it.' if game.playable else 'The bot fills in no forms, so it stopped there.'}",
        )
    reacts = [a for a in game.answers if a.seen and a.back_to is None]
    if not game.playable and len(states) > 1 and reacts:
        add(
            "look",
            "The bot didn't find out how to play",
            f"It got {len(states) - 1} screens in, and there {len(reacts)} of the things it tried "
            "did something, but none of them looked like playing. A puzzle that has to be read or dragged looks like this, too.",
            session.playing_at,
        )
    elif not game.playable:
        add(
            "look" if fields else "broken",
            "The bot never got control of anything",
            f"It got {len(states) - 1} screens in and pressed every usual key there. If a person can play this, "
            "the way in may need reading or dragging, which the bot can't do yet.",
            session.playing_at,
        )
    presses = [a for a in game.path if a.kind != "wait"]
    sure = game.grade == 2  # without that, "the first move" may have been a move in a menu
    if len(presses) > 1 and sure:
        add("costly", f"{len(presses)} presses before the first move", " → ".join(str(a) for a in presses), session.ready_at)

    # --- does anything a player presses hurt them?
    for a in game.answers:
        if a.back_to is None:
            continue
        if not sure:
            break  # in a menu, going back is what some buttons are for
        if a.act.code in PAUSE_KEYS:
            add(
                "look",
                f"{a.act} leaves the game for {screen_name(states, a.back_to)}",
                "Players press it to pause. Check that it doesn't cost them the run.",
            )
        else:
            name = str(a.act)
            add(
                "broken",
                f"{name[0].upper()}{name[1:]} throws the player out of the game",
                f"Pressed during play, it leads straight back to {screen_name(states, a.back_to)}. The run is gone.",
            )

    # --- were there dead ends?
    stops = [m for m in session.moments if m.kind == "stuck"] if game.playable else []
    left = [m for m in stops if m.until and m.until - m.at > 5]
    if left and sure:
        longest = max(left, key=lambda m: m.until - m.at)
        worked = next((b.text for b in session.moments if b.kind == "back" and b.at >= longest.until - 0.1), "something else")
        add(
            "look",
            f"A screen stood still for {longest.until - longest.at:.0f} seconds" + (f", {len(left)} times in all" if len(left) > 1 else ""),
            f"It was waiting for {worked}, and the bot tried other things first. Is it obvious to a person?",
            longest.at,
        )
    for m in stops:
        if not m.until and session.seconds - m.at > 5:
            add(
                "costly" if sure else "look",
                f"Nothing happened for {session.seconds - m.at:.0f} seconds",
                "The bot tried the usual keys, the middle of the screen and everything that looks like a button. It never got out.",
                m.at,
            )
    outs = [m for m in session.moments if m.kind == "out"] if sure else []
    if outs:
        first = outs[0]
        lasted = first.at - (session.playing_at or 0)
        back = [m.until - m.at for m in outs if m.until]
        detail = f"{first.text[0].upper()}{first.text[1:]}."
        if back:
            detail += f" Getting back into play took {max(back):.0f} s."
        slow = back and max(back) > 5
        if slow or not back or lasted < LONG_ENOUGH:  # otherwise a normal game over
            add(
                "costly" if slow or not back else "look",
                f"A first try lasted {lasted:.0f} seconds" + (f", {len(outs)} in the whole minute" if len(outs) > 1 else ""),
                detail,
                first.at,
            )

    # --- does it answer?
    if game.playable and sure:
        slow_ones = [g for g in controls(game) if g.milliseconds > SLOW_ANSWER and g.peak >= SURE]
        if any(a.act.kind == "key" and a.seen for a in game.answers):
            slow_ones = [g for g in slow_ones if g.names != ["a click in the middle"]]  # the game may not be meant for it
        if slow_ones:
            add(
                "costly",
                "Slow to answer",
                "; ".join(f"{' / '.join(g.names)}: {g.milliseconds} ms" for g in slow_ones) + " until something changes on the screen.",
            )
        arrows = [a for a in game.movers if "Arrow" in a.act.code]
        letters = [a for a in game.movers if "Arrow" not in a.act.code]
        if len(arrows) >= 2 and not letters:
            add("look", "WASD doesn't move the player", "Only the arrow keys do. Many players rest their hand on WASD.")
        elif len(letters) >= 2 and not arrows:
            add("look", "The arrow keys don't move the player", "Only WASD does. Casual players try the arrows first.")
    if not session.sounds:
        add("look", "No sound started", "Not one sound in the whole session. Fine if that's the plan.")

    # --- does it fit?
    cut = [s for s in sizes if s["canvas"] and s["canvas"]["visible"] < 0.98]
    if cut:
        worst = min(cut, key=lambda s: s["canvas"]["visible"])
        # A developer who picked one size for the page only meets the others when the game moves to a portal.
        add(
            "look" if sized else "costly",
            f"The picture is cut off at {len(cut)} of {len(sizes)} portal sizes",
            f"At {worst['width']}×{worst['height']} a player sees {worst['canvas']['visible']:.0%} of the game.",
        )

    # --- did it run well?
    # Without a graphics card the slow pictures are this computer's doing, so nothing is said about them.
    judged = session.playing_at and not session.drawn_by_processor
    played = [f for f in session.frames if judged and f[0] >= session.playing_at]
    freezes = [f for f in played if f[1] >= FREEZE]
    worst = max(freezes, key=lambda f: f[1], default=(0, 0))
    if worst[1] >= LONG_FREEZE or len(freezes) >= 3:  # one short hitch may come from this computer
        times = "Once" if len(freezes) == 1 else f"{len(freezes)} times"
        add(
            "costly",
            f"The picture froze for {worst[1] / 1000:.1f} s",
            f"{times} it stood still for longer than {FREEZE} ms while playing.",
            worst[0],
        )
    elif played and sum(f[1] > 34 for f in played) / len(played) > 0.05:
        share = sum(f[1] > 34 for f in played) / len(played)
        add("costly", "It stutters", f"{share:.0%} of frames took longer than 1/30 s on {session.graphics or 'this machine'}.")

    failed = [r for r in rules if r.verdict == "fail"]
    if failed:
        add(
            "look",
            f"{len(failed)} portal rule{'s' * (len(failed) > 1)} not met",
            "; ".join(f"{r.portal}: {r.rule[0].lower()}{r.rule[1:]}" for r in failed[:4]),
        )
    return sorted(found, key=lambda f: ORDER[f.weight])
