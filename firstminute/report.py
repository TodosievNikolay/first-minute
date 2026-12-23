"""The report page. Everything it shows comes from report.json next to it."""

import json
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

ENV = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "pages"),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)
ENV.filters["clock"] = lambda t: f"{int(t // 60)}:{int(t % 60):02d}"
ENV.filters["mb"] = lambda n: f"{n / 1_000_000:.1f} MB" if n >= 100_000 else f"{n / 1000:.0f} KB"
ENV.filters["file"] = lambda url: urlsplit(url).path.rsplit("/", 1)[-1] or urlsplit(url).netloc
ENV.filters["host"] = lambda url: urlsplit(url).netloc
WEIGHTS = {"broken": ("✕", "Broken"), "costly": ("▲", "Costs players"), "look": ("○", "Worth a look")}
VERDICTS = {"pass": ("✓", "Meets it"), "fail": ("✕", "Doesn't"), "look": ("○", "Check by hand")}


def embed(data) -> Markup:
    """JSON that is safe inside a <script> element, whatever the game put in its texts."""
    return Markup(json.dumps(data).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def write_report(data: dict, path: Path) -> None:
    where = urlsplit(data["url"])
    name = data.get("name") or (where.netloc + where.path).removesuffix("index.html").rstrip("/")
    s = data["session"]
    presses = [a for state in data["states"][-1:] for a in state["path"] if not a.startswith("waiting")]
    html = ENV.get_template("report.html").render(
        **{**data, "name": name},
        weights=WEIGHTS,
        verdicts=VERDICTS,
        presses=presses,
        total=sum(d["bytes"] for d in s["downloads"]),
        replay=embed(s),
    )
    path.write_text(html, encoding="utf-8")
