"""The free route sources: a route API and a schedule table, by callsign.

``adsb.im``, the route API tar1090 itself uses: it is fed by the people
running tar1090, so it knows regional callsigns the schedules miss and is
corrected when a number moves, and it is what the map in the post's image
shows, so the text and the picture agree. Its terms, stated in the error
it returns when they are broken: non-commercial use, plain ``http``,
callsigns batched rather than fired one at a time, and a User-Agent that
says how to reach the operator. ``RouteConfig.contact`` goes in the
User-Agent for that reason; at a few lookups an hour the bot is far below
the rate they ask to be batched. The position sent along, which the API
uses for its own plausibility check, is rounded to about a kilometre; an
answer the API itself marks implausible counts as no answer.

``standing-data``, the standing data that Virtual Radar Server maintains
(vradarserver/standing-data, public domain), served by adsb.lol as one
JSON document per callsign in the same shape.

Both answer only for callsigns that look like airline flights (``SWA503``,
``SKW5351``); a registration flown as a callsign has no scheduled route.
Answers, including "no such route", are cached so a callsign that passes
twice in an afternoon costs one request. A lookup that fails for any
reason yields no route rather than an error. Which sources are asked, and
in what order, is ``RouteConfig.order``; ``source.route_chain`` runs them.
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
from abovetustin.aircraft import Aircraft
from abovetustin.geomath import LatLonDeg
from abovetustin.route import Airport, Route

log = logging.getLogger(__name__)

#: tar1090's route API. Plain http: its terms ask for it.
DEFAULT_ROUTESET_URL = "http://adsb.im/api/0/routeset"
DEFAULT_URL = "https://vrs-standing-data.adsb.lol/routes/{prefix}/{callsign}.json"
#: Where the route API's operator can reach whoever runs this bot.
DEFAULT_CONTACT = "https://github.com/kevinabrandon/AboveTustin"
#: Source names, as ``Route.source`` carries them and ``[routes] order`` lists them.
ROUTE_API = "adsb.im"
STANDING_DATA = "standing-data"
FLIGHTAWARE = "flightaware"
KNOWN_SOURCES = (ROUTE_API, STANDING_DATA, FLIGHTAWARE)
#: The order when the config names none: free sources first, the paid one
#: for what they missed. Sources that are not configured are left out.
DEFAULT_ORDER = KNOWN_SOURCES

#: An airline designator and a flight number, with an optional suffix.
FLIGHT_CALLSIGN = re.compile(r"^[A-Z]{2,3}\d{1,4}[A-Z]{0,2}$")

#: ``(url, timeout_s, body)``: GET ``url``, or POST ``body`` as JSON to it when
#: given; the decoded JSON, or None when the server has no such route.
Fetch = Callable[[str, float, Any], Any]


def user_agent(contact: str) -> str:
    return f"abovetustin/{__version__} (+{contact})" if contact else f"abovetustin/{__version__}"


@dataclass(frozen=True, slots=True)
class RouteConfig:
    #: Source names, in the order they are asked; any of them, or none.
    order: tuple[str, ...] = (ROUTE_API, STANDING_DATA)
    #: The route API.
    routeset_url: str = DEFAULT_ROUTESET_URL
    #: The standing data, with ``{prefix}`` (the first two characters) and
    #: ``{callsign}`` placeholders.
    url: str = DEFAULT_URL
    #: Goes in the User-Agent, as the route API's terms require.
    contact: str = DEFAULT_CONTACT
    timeout_s: float = 10.0
    #: How long an answer, or the lack of one, is remembered.
    cache_s: float = 6 * 3600.0
    #: The geometry a route must agree with; see ``route_chain.Plausibility``.
    max_off_route_m: float = 150_000.0
    max_past_end_m: float = 100_000.0
    low_altitude_m: float = 3048.0
    terminal_radius_m: float = 100_000.0


class _CachedSource:
    paid = False
    """A source that looks airline callsigns up over HTTP and remembers the answers."""

    name = ""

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

    def route_for(self, aircraft: Aircraft) -> Route | None:
        callsign = (aircraft.flight or "").strip().upper()
        if not FLIGHT_CALLSIGN.match(callsign):
            return None
        return self.lookup(callsign, (aircraft.lat_deg, aircraft.lon_deg))

    def lookup(self, callsign: str, position: LatLonDeg | None = None) -> Route | None:
        """The route for ``callsign``, or None if the source has none or
        cannot be reached. The position is for the source's own checks."""
        now = self._clock()
        cached = self._cache.get(callsign)
        if cached is not None and now - cached[0] < self.config.cache_s:
            return cached[1]
        try:
            route = self._fetch_route(callsign, position)
        except Exception as exc:
            log.warning("%s lookup for %s failed: %s", self.name, callsign, exc)
            return None
        self._cache[callsign] = (now, route)
        self._expire(now)
        return route

    def _fetch_route(self, callsign: str, position: LatLonDeg | None) -> Route | None:
        raise NotImplementedError

    def _fetch_json(self, url: str, timeout_s: float, body: Any) -> Any:
        return fetch_json(url, timeout_s, body, user_agent(self.config.contact))

    def _expire(self, now_s: float) -> None:
        stale = [k for k, (at, _) in self._cache.items() if now_s - at >= self.config.cache_s]
        for key in stale:
            del self._cache[key]


class RouteApiSource(_CachedSource):
    """adsb.im's ``routeset``, one callsign per request."""

    name = ROUTE_API

    def _fetch_route(self, callsign: str, position: LatLonDeg | None) -> Route | None:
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
            return None
        return parse(document, ROUTE_API)


class StandingDataSource(_CachedSource):
    """Virtual Radar Server's standing data, one document per callsign."""

    name = STANDING_DATA

    def _fetch_route(self, callsign: str, position: LatLonDeg | None) -> Route | None:
        url = self.config.url.format(prefix=callsign[:2], callsign=callsign)
        document = self._fetch(url, self.config.timeout_s, None)
        return None if document is None else parse(document, STANDING_DATA)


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
