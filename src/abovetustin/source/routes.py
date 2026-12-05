"""Route lookup by callsign.

Two sources, asked in turn. First the route API tar1090 itself uses,
adsb.im's ``routeset``: it is fed by the people running tar1090, so it
knows regional callsigns the schedules miss and is corrected when a
number moves, and it is what the map in the post's image shows, so the
text and the picture agree. Its terms, stated in the error it returns
when they are broken: non-commercial use, plain ``http``, callsigns
batched rather than fired one at a time, and a User-Agent that says how
to reach the operator. ``RouteConfig.contact`` goes in the User-Agent for
that reason; at a few lookups an hour the bot is far below the rate they
ask to be batched. The position sent along, which the API uses for its
own plausibility check, is rounded to about a kilometre.

When adsb.im has nothing, the standing data that Virtual Radar Server
maintains (vradarserver/standing-data, public domain), served by adsb.lol
as one JSON document per callsign in the same shape. Only callsigns that
look like airline flights (``SWA503``, ``SKW5351``) are asked about; a
registration flown as a callsign has no scheduled route.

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

#: tar1090's route API. Plain http: its terms ask for it.
DEFAULT_ROUTESET_URL = "http://adsb.im/api/0/routeset"
DEFAULT_URL = "https://vrs-standing-data.adsb.lol/routes/{prefix}/{callsign}.json"
#: Where the route API's operator can reach whoever runs this bot.
DEFAULT_CONTACT = "https://github.com/kevinabrandon/AboveTustin"
#: ``Route.source`` values.
ROUTE_API = "adsb.im"
STANDING_DATA = "standing-data"

#: An airline designator and a flight number, with an optional suffix.
FLIGHT_CALLSIGN = re.compile(r"^[A-Z]{2,3}\d{1,4}[A-Z]{0,2}$")

#: ``(url, timeout_s, body)``: GET ``url``, or POST ``body`` as JSON to it when
#: given; the decoded JSON, or None when the server has no such route.
Fetch = Callable[[str, float, Any], Any]

#: The route API's answer when it knows the route but says it is not this flight's.
DOUBTED = object()


def user_agent(contact: str) -> str:
    return f"abovetustin/{__version__} (+{contact})" if contact else f"abovetustin/{__version__}"


@dataclass(frozen=True, slots=True)
class RouteConfig:
    #: The route API, asked first; empty to skip it.
    routeset_url: str = DEFAULT_ROUTESET_URL
    #: The standing data, with ``{prefix}`` (the first two characters) and
    #: ``{callsign}`` placeholders; asked when the route API has nothing.
    url: str = DEFAULT_URL
    #: Goes in the User-Agent, as the route API's terms require.
    contact: str = DEFAULT_CONTACT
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
        fetch: Fetch | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._fetch: Fetch = fetch or self._fetch_json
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
        route = self._cached_or_fetched(callsign, position)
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
            if nearest_m is not None and nearest_m > self.config.terminal_radius_m:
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

    def _cached_or_fetched(self, callsign: str, position: LatLonDeg | None) -> Route | None:
        now = self._clock()
        cached = self._cache.get(callsign)
        if cached is not None and now - cached[0] < self.config.cache_s:
            return cached[1]

        document: Any = None
        source = ROUTE_API
        try:
            document = self._from_route_api(callsign, position)
        except Exception as exc:
            log.warning("route API lookup for %s failed: %s", callsign, exc)
        if document is DOUBTED:
            document = None  # the API knows the route and says it is not this flight's
        elif document is None:
            source = STANDING_DATA
            url = self.config.url.format(prefix=callsign[:2], callsign=callsign)
            try:
                document = self._fetch(url, self.config.timeout_s, None)
            except Exception as exc:
                log.warning("route lookup for %s failed: %s", callsign, exc)
                return None
        route = None if document is None else parse(document, source)
        self._cache[callsign] = (now, route)
        self._expire(now)
        return route

    def _from_route_api(self, callsign: str, position: LatLonDeg | None) -> Any:
        """The route API's document for ``callsign``; None when it has none,
        or :data:`DOUBTED` when its own position check says the route is not
        this flight's, which no second source needs to second-guess."""
        if not self.config.routeset_url:
            return None
        plane: dict[str, Any] = {"callsign": callsign}
        if position is not None:
            plane["lat"], plane["lng"] = round(position[0], 2), round(position[1], 2)
        answer = self._fetch(self.config.routeset_url, self.config.timeout_s, {"planes": [plane]})
        if not isinstance(answer, list) or not answer or not isinstance(answer[0], dict):
            return None
        document = answer[0]
        if not document.get("_airports"):
            return None
        if document.get("plausible") is False:
            log.info(
                "route %s for %s: the route API itself doubts it; not this aircraft's route",
                document.get("_airport_codes_iata") or document.get("airport_codes"),
                callsign,
            )
            return DOUBTED
        return document

    def _fetch_json(self, url: str, timeout_s: float, body: Any) -> Any:
        return fetch_json(url, timeout_s, body, user_agent(self.config.contact))

    def _expire(self, now_s: float) -> None:
        stale = [k for k, (at, _) in self._cache.items() if now_s - at >= self.config.cache_s]
        for key in stale:
            del self._cache[key]


def fetch_json(
    url: str, timeout_s: float, body: Any = None, user_agent: str = user_agent("")
) -> Any:
    """The JSON at ``url``, GET, or POST with ``body`` as JSON when given;
    None when the server has no such route."""
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(body).encode()
    request = Request(url, data=data, headers=headers)
    try:
        with urlopen(request, timeout=timeout_s) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def parse(document: dict[str, Any], source: str = STANDING_DATA) -> Route | None:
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
    return Route(
        callsign=str(document.get("callsign") or ""),
        airports=tuple(airports),
        source=source,
    )
