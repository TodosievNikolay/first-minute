"""The last step of the GitHub Action (action.yml): tells what the bot found on the page GitHub shows for a run.

python -m firstminute.action REPORT-FOLDER [LINK-TO-THE-REPORT] [never|broken|costly]
"""

import json
import os
import re
import sys
from pathlib import Path

from firstminute.report import WEIGHTS, way_in

#: What makes the check fail, by what the workflow asks for.
FAILS = {"never": (), "broken": ("broken",), "costly": ("broken", "costly")}


def plain(text: str) -> str:
    """Words from a game, so that nothing in them is taken for Markdown or HTML."""
    return re.sub(r"([\\`*_{}\[\]()<>#+|~!&-])", r"\\\1", " ".join(text.split()))


def summary(data: dict, link: str) -> str:
    presses = len(way_in(data))
    if data["playable"]:
        after = f"{presses} press{'' if presses == 1 else 'es'} and {data['session']['playing_at']:.0f} seconds"
        first = f"A bot that had never seen this game {'was playing' if data['sure'] else 'got to a screen that answers'} after {after}."
    else:
        first = "A bot that had never seen this game didn't get to control anything in it."
    lines = [f"## First Minute: {plain(data['name'] or data['url'])}", "", first, ""]
    for f in data["findings"]:
        sign, meaning = WEIGHTS[f["weight"]]
        lines += [f"- {sign} **{meaning}: {plain(f['title'])}**  ", f"  {plain(f['detail'])}"]
    if not data["findings"]:
        lines.append("✓ It met no trouble it can recognise.")
    if link:
        lines += ["", f"[Download the report]({link}) with the replay, unpack it, and open `index.html`."]
    return "\n".join(lines) + "\n"


def main(folder: str, link: str = "", fail_on: str = "never") -> int:
    data = json.loads((Path(folder) / "report.json").read_text(encoding="utf-8"))
    counts = {weight: sum(f["weight"] == weight for f in data["findings"]) for weight in WEIGHTS}
    if page := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(page, "a", encoding="utf-8") as f:
            f.write(summary(data, link))
    if results := os.environ.get("GITHUB_OUTPUT"):
        with open(results, "a", encoding="utf-8") as f:
            f.writelines(f"{weight}={n}\n" for weight, n in counts.items())
    against = [f["title"] for f in data["findings"] if f["weight"] in FAILS[fail_on]]
    for title in against:
        print(f"{fail_on}: {title}")
    return 1 if against else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(*sys.argv[1:]))
