"""Route lookup by callsign.

The routes are the standing data that Virtual Radar Server maintains
(vradarserver/standing-data, public domain), served by adsb.lol as one
JSON document per callsign in the shape tar1090's route API uses. Only
callsigns that look like airline flights (``SWA503``, ``SKW5351``) are
asked about; a registration flown as a callsign has no scheduled route.

Answers, including "no such route", are cached so a callsign that passes
twice in an afternoon costs one request. A lookup that fails for any
reason yields no route rather than an error: the post goes out without it.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from abovetustin import __version__
from abovetustin.route import Airport, Route

log = logging.getLogger(__name__)

DEFAULT_URL = "https://vrs-standing-data.adsb.lol/routes/{prefix}/{callsign}.json"
USER_AGENT = f"abovetustin/{__version__}"

#: An airline designator and a flight number, with an optional suffix.
FLIGHT_CALLSIGN = re.compile(r"^[A-Z]{2,3}\d{1,4}[A-Z]{0,2}$")


@dataclass(frozen=True, slots=True)
class RouteConfig:
    #: With ``{prefix}`` (the first two characters) and ``{callsign}`` placeholders.
    url: str = DEFAULT_URL
    timeout_s: float = 10.0
    #: How long an answer, or the lack of one, is remembered.
    cache_s: float = 6 * 3600.0


class RouteLookup:
    def __init__(
        self,
        config: RouteConfig,
        fetch: Callable[[str, float], dict[str, Any] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._fetch = fetch or fetch_json
        self._clock = clock
        self._cache: dict[str, tuple[float, Route | None]] = {}

    def lookup(self, callsign: str | None) -> Route | None:
        """The route for ``callsign``, or None if it has none or cannot be found."""
        if callsign is None:
            return None
        callsign = callsign.strip().upper()
        if not FLIGHT_CALLSIGN.match(callsign):
            return None

        now = self._clock()
        cached = self._cache.get(callsign)
        if cached is not None and now - cached[0] < self.config.cache_s:
            return cached[1]

        url = self.config.url.format(prefix=callsign[:2], callsign=callsign)
        try:
            document = self._fetch(url, self.config.timeout_s)
        except Exception as exc:
            log.warning("route lookup for %s failed: %s", callsign, exc)
            return None
        route = None if document is None else parse(document)
        self._cache[callsign] = (now, route)
        self._expire(now)
        return route

    def _expire(self, now_s: float) -> None:
        stale = [k for k, (at, _) in self._cache.items() if now_s - at >= self.config.cache_s]
        for key in stale:
            del self._cache[key]


def fetch_json(url: str, timeout_s: float) -> dict[str, Any] | None:
    """The JSON document at ``url``; None when the server has no such route."""
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout_s) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def parse(document: dict[str, Any]) -> Route | None:
    """A :class:`Route` from one route document, or None if it names no
    usable airports."""
    airports = []
    for entry in document.get("_airports") or []:
        try:
            airports.append(
                Airport(
                    icao=str(entry["icao"]),
                    iata=str(entry["iata"]) if entry.get("iata") else None,
                    name=str(entry.get("name") or entry["icao"]),
                    location=str(entry.get("location") or ""),
                    lat_deg=float(entry["lat"]),
                    lon_deg=float(entry["lon"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            return None
    if not airports:
        return None
    return Route(callsign=str(document.get("callsign") or ""), airports=tuple(airports))
