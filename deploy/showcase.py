"""The project's page on GitHub Pages: python deploy/showcase.py FOLDER

It doesn't take games, because GitHub Pages runs no programs. It shows the report in FOLDER/reports/example, which
`python -m firstminute example --out FOLDER/reports/example` makes, and says how to use the bot.
"""

import shutil
import sys
from pathlib import Path

from jinja2 import ChoiceLoader, FileSystemLoader

import firstminute
from firstminute.report import ENV

HERE = Path(__file__).parent
SOURCE = "https://github.com/TodosievNikolay/first-minute"
REPORT = "reports/example/index.html"


def build(folder: Path) -> None:
    pages = Path(firstminute.__file__).parent / "pages"
    env = ENV.overlay(loader=ChoiceLoader([FileSystemLoader(HERE), FileSystemLoader(pages)]))
    html = env.get_template("showcase.html").render(
        root="",  # the page lies in a folder of its host, so its links have to be relative
        report=REPORT,
        source=SOURCE,
        workflow=(HERE / "first-minute.yml").read_text(encoding="utf-8").rstrip(),
        version=firstminute.__version__,
    )
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(html, encoding="utf-8")
    for name in ("style.css", "icon.svg", "report.png"):
        shutil.copy(pages / name, folder / name)


if __name__ == "__main__":
    target = Path(sys.argv[1])
    if not (target / REPORT).is_file():
        sys.exit(f"there is no report in {target / REPORT}")
    build(target)
