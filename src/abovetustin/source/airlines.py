"""Airline names from callsign prefixes.

``SWA933`` is a Southwest flight whatever bank holds title to the
airframe. The names come from Virtual Radar Server's standing data
(vradarserver/standing-data, public domain), one CSV of about six
thousand airlines keyed by ICAO designator. The file is kept locally and
refreshed when older than ``refresh_s``; a refresh that fails leaves the
old copy in use, and no copy at all means no names.
"""

from __future__ import annotations

import csv
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request, urlopen

from abovetustin import __version__

log = logging.getLogger(__name__)

DEFAULT_URL = (
    "https://raw.githubusercontent.com/vradarserver/standing-data/main/"
    "airlines/schema-01/airlines.csv"
)
DEFAULT_PATH = Path("~/.local/share/abovetustin/airlines.csv")
USER_AGENT = f"abovetustin/{__version__}"

_DESIGNATOR = re.compile(r"^([A-Z]{3})\d")


@dataclass(frozen=True, slots=True)
class AirlineConfig:
    url: str = DEFAULT_URL
    path: Path = DEFAULT_PATH
    timeout_s: float = 30.0
    #: Download again when the local copy is older than this.
    refresh_s: float = 30 * 86400.0


class AirlineDirectory:
    """ICAO designator (the first three letters of an airline callsign) to name."""

    def __init__(self, names: dict[str, str]) -> None:
        self._names = names

    def __len__(self) -> int:
        return len(self._names)

    def name(self, callsign: str | None) -> str | None:
        """The airline flying ``callsign``, if its designator is known."""
        if callsign is None:
            return None
        m = _DESIGNATOR.match(callsign.strip().upper())
        return self._names.get(m.group(1)) if m else None

    @classmethod
    def load(
        cls,
        config: AirlineConfig,
        fetch: Callable[[str, float], bytes] | None = None,
        now: Callable[[], float] = time.time,
    ) -> AirlineDirectory:
        """The local copy, refreshed from ``config.url`` when missing or stale."""
        path = config.path.expanduser()
        fetch = fetch or fetch_bytes
        stale = not path.exists() or now() - path.stat().st_mtime > config.refresh_s
        if stale:
            try:
                data = fetch(config.url, config.timeout_s)
                directory = cls(parse(data.decode("utf-8-sig")))
                if not directory:
                    raise ValueError("no airlines in the downloaded file")
            except Exception as exc:
                log.warning("airline list download from %s failed: %s", config.url, exc)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                log.info("airline list: %d airlines, saved to %s", len(directory), path)
                return directory
        if not path.exists():
            log.warning("no airline list at %s; posts will name owners, not airlines", path)
            return cls({})
        return cls(parse(path.read_text(encoding="utf-8-sig")))


def parse(text: str) -> dict[str, str]:
    """Designator to name from the standing-data CSV (columns Code, Name, ICAO, IATA, ...)."""
    names: dict[str, str] = {}
    for row in csv.DictReader(text.splitlines()):
        icao = (row.get("ICAO") or "").strip().upper()
        name = (row.get("Name") or "").strip()
        if len(icao) == 3 and icao.isalpha() and name:
            names.setdefault(icao, name)
    return names


def fetch_bytes(url: str, timeout_s: float) -> bytes:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=timeout_s) as response:
        return response.read()
