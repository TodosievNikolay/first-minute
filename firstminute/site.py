"""What changes when the page is on the internet: who runs it, how much one visitor may ask, how long reports live."""

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

DAY = 86_400
MIN_KEY = 32


class Misconfigured(Exception):
    """The page must not go online like this. The text says what is missing."""


@dataclass(frozen=True)
class Site:
    operator: str  # who runs the page, shown on it: the law wants a name next to the promises about data
    contact: str
    host: str = ""  # the company whose computers it runs on
    address_from: str = ""  # the header in which the hosting's own proxy puts the visitor's address
    per_visitor: int = 10  # games a day
    per_day: int = 100  # games a day from everybody, so that a bad day has a price that is known
    line: int = 20  # games that may wait
    keep_days: int = 30
    keep_gigabytes: float = 8
    player: str = ""  # the address of the computer that plays the games, if it isn't this one
    player_key: str = ""

    @classmethod
    def from_environment(cls, env: Mapping[str, str] = os.environ) -> "Site":
        def text(name: str) -> str:
            return env.get(f"FIRSTMINUTE_{name}", "").strip()

        missing = [f"FIRSTMINUTE_{n}" for n in ("OPERATOR", "CONTACT", "ADDRESS_FROM") if not text(n)]
        if missing:
            raise Misconfigured(f"set {', '.join(missing)}. DEPLOY.md says what they are for.")
        if text("PLAYER") and len(text("PLAYER_KEY")) < MIN_KEY:
            raise Misconfigured(f"set FIRSTMINUTE_PLAYER_KEY to at least {MIN_KEY} random characters, the same ones the player has.")
        numbers = {}
        for name in ("per_visitor", "per_day", "line", "keep_days", "keep_gigabytes"):
            if value := text(name.upper()):
                try:
                    numbers[name] = cls.__annotations__[name](value)
                except ValueError:
                    raise Misconfigured(f"FIRSTMINUTE_{name.upper()} has to be a number, not “{value}”.") from None
                if numbers[name] <= 0:
                    raise Misconfigured(f"FIRSTMINUTE_{name.upper()} has to be more than 0.")
        places = {"host": text("HOST"), "address_from": text("ADDRESS_FROM").lower()}
        return cls(text("OPERATOR"), text("CONTACT"), **places, player=text("PLAYER").rstrip("/"), player_key=text("PLAYER_KEY"), **numbers)


def network(address: str | None) -> str:
    """What counts as one visitor. One household has a whole /64 of IPv6 addresses to choose from.

    Without an address everybody counts as the same visitor. That is noticed at once, no limit at all isn't.
    """
    try:
        ip = ipaddress.ip_address((address or "").strip())
    except ValueError:
        return "unknown"
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) if ip.version == 6 else str(ip)


class Visitors:
    """Counts games per visitor for a day. Addresses are never written down, only a scrambled form of them."""

    def __init__(self, folder: Path, per_visitor: int, clock: Callable[[], float] = time.time):
        self.file, self.per_visitor, self.clock = folder / "visitors.json", per_visitor, clock
        try:
            kept = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            kept = {"key": secrets.token_hex(32), "asked": {}}
        self.key: str = kept["key"]
        self.asked: dict[str, list[float]] = kept["asked"]

    def scrambled(self, address: str | None) -> str:
        return hmac.new(self.key.encode(), network(address).encode(), hashlib.sha256).hexdigest()[:32]

    def forget(self) -> None:
        since = self.clock() - DAY
        self.asked = {who: recent for who, times in self.asked.items() if (recent := [t for t in times if t > since])}
        self._write()

    def wait(self, who: str) -> float:
        """Seconds until this visitor may send another game; 0 if now."""
        times = [t for t in self.asked.get(who, []) if t > self.clock() - DAY]
        return times[-self.per_visitor] + DAY - self.clock() if len(times) >= self.per_visitor else 0

    def today(self) -> int:
        """Games from everybody in the last 24 hours."""
        return sum(t > self.clock() - DAY for times in self.asked.values() for t in times)

    def count(self, who: str) -> None:
        self.asked.setdefault(who, []).append(self.clock())
        self.forget()

    def _write(self) -> None:
        temporary = self.file.with_suffix(".tmp")
        temporary.write_text(json.dumps({"key": self.key, "asked": self.asked}), encoding="utf-8")
        os.replace(temporary, self.file)
