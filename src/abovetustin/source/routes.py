"""Route lookup by callsign.

The routes are the standing data that Virtual Radar Server maintains
(vradarserver/standing-data, public domain), served by adsb.lol as one
JSON document per callsign in the shape tar1090's route API uses. Only
callsigns that look like airline flights (``SWA503``, ``SKW5351``) are
asked about; a registration flown as a callsign has no scheduled route.

Answers, including "no such route", are cached so a callsign that passes
twice in an afternoon costs one request. A lookup that fails for any
reason yields no route rather than an error: the post goes out without it.

Callsigns get reused, so a route is checked for plausibility against the
aircraft's position. It must lie within ``max_off_route_m`` (or 15 % of
the leg, for long legs that bend around weather and airways) of one leg
of the route. Sideways wander is one thing, but no flight is far behind
the airport it left or far past the one it is bound for, so the aircraft
may be at most ``max_past_end_m`` beyond either end of the leg. And an
aircraft below ``low_altitude_m`` is landing or departing, so one of the
route's airports must be within ``terminal_radius_m`` of it: an airliner
at 2,800 ft and 200 mi/h, 230 km from the nearest airport of its supposed
route and 130 km behind the departure end, is flying some other route
under a reused number. tar1090's route API does a position check
server-side; the mirror used here does not.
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

from abovetustin import __version__, geomath
from abovetustin.geomath import LatLonDeg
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
    #: A route whose nearest leg passes farther than this from the aircraft
    #: (or than 15 % of the leg's length, if more) is not the aircraft's route.
    max_off_route_m: float = 150_000.0
    #: Nor is one whose nearest leg the aircraft is farther than this behind
    #: the start of, or beyond the end of.
    max_past_end_m: float = 100_000.0
    #: Below this altitude an aircraft is landing or departing, so one of the
    #: route's airports must be within ``terminal_radius_m``. 10,000 ft.
    low_altitude_m: float = 3048.0
    terminal_radius_m: float = 100_000.0


#: Long legs wander: allow this fraction of the leg as well as the fixed limit.
OFF_ROUTE_FRACTION = 0.15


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

    def lookup(
        self,
        callsign: str | None,
        position: LatLonDeg | None = None,
        altitude_m: float | None = None,
    ) -> Route | None:
        """The route for ``callsign``, or None if it has none, cannot be found,
        does not pass anywhere near ``position``, has ``position`` well past one
        of its ends, or has no airport near enough for an aircraft as low as
        ``altitude_m`` to be using it."""
        if callsign is None:
            return None
        callsign = callsign.strip().upper()
        if not FLIGHT_CALLSIGN.match(callsign):
            return None
        route = self._cached_or_fetched(callsign)
        if route is None or position is None:
            return route
        off_m = route.off_route_m(position, self.config.max_past_end_m)
        if off_m > self.limit_m(route):
            log.info(
                "route %s for %s passes %.0f km from here; not this aircraft's route",
                route.codes,
                callsign,
                off_m / 1000,
            )
            return None
        past_m = route.past_end_m(position)
        if past_m > self.config.max_past_end_m:
            log.info(
                "route %s for %s: the aircraft is %.0f km beyond the ends of the leg; "
                "not this aircraft's route",
                route.codes,
                callsign,
                past_m / 1000,
            )
            return None
        if altitude_m is not None and altitude_m < self.config.low_altitude_m:
            nearest_m = route.nearest_airport_m(position)
            if nearest_m > self.config.terminal_radius_m:
                log.info(
                    "route %s for %s: at %.0f m the aircraft is landing or departing, "
                    "but the nearest of its airports is %.0f km away; not this aircraft's route",
                    route.codes,
                    callsign,
                    altitude_m,
                    nearest_m / 1000,
                )
                return None
        return route

    def limit_m(self, route: Route) -> float:
        """How far off the route an aircraft may be and still be on it."""
        legs = zip(route.airports, route.airports[1:], strict=False)
        longest = max((geomath.distance_m(a.position, b.position) for a, b in legs), default=0.0)
        return max(self.config.max_off_route_m, OFF_ROUTE_FRACTION * longest)

    def _cached_or_fetched(self, callsign: str) -> Route | None:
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
