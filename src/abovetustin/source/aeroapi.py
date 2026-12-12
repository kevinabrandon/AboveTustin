"""Routes from FlightAware's AeroAPI, for flights the free sources miss.

The standing data knows scheduled airline routes and nothing else; a
business jet or a Cessna flying under its registration never gets one.
FlightAware has the filed flight plan for anything that filed one, so
this asks ``GET /flights/{ident}`` for the flight that was airborne when
the aircraft went over and takes its origin and destination. A flight
without a plan (FlightAware's "position-only") is still on record from
the airport it took off at, so it gets half a route, ``SBP-?``, until it
lands and the destination is filled in.

Each lookup costs money (a fraction of a cent per result set on the
Personal tier, with a monthly credit for ADS-B feeders), so lookups are
cached, capped per day, and only made when nothing else answered. A
rejected key stops lookups for the rest of the day rather than paying
to be refused again.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from abovetustin import __version__
from abovetustin.aircraft import Aircraft
from abovetustin.route import Airport, Route

log = logging.getLogger(__name__)

DEFAULT_URL = "https://aeroapi.flightaware.com/aeroapi"
SOURCE = "flightaware"
USER_AGENT = f"abovetustin/{__version__}"

#: An airline designator and a flight number, as in ``source.routes``.
FLIGHT_CALLSIGN = re.compile(r"^[A-Z]{2,3}\d{1,4}[A-Z]{0,2}$")
#: readsb can report an aircraft a little before FlightAware logs it off the
#: runway, and keeps it a little after it lands.
_TIMING_SLACK = timedelta(minutes=15)


@dataclass(frozen=True, slots=True)
class AeroApiConfig:
    api_key: str
    url: str = DEFAULT_URL
    timeout_s: float = 10.0
    cache_s: float = 6 * 3600.0
    #: Lookups per UTC day; a budget guard, since each one is billed.
    daily_limit: int = 100


class AeroApiError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status


class AeroApi:
    name = SOURCE
    #: Every lookup is billed, so the chain may leave it for sightings that will post.
    paid = True

    def __init__(
        self,
        config: AeroApiConfig,
        fetch: Callable[[str, str, float], dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._fetch = fetch or fetch_json
        self._clock = clock
        self._cache: dict[str, tuple[float, Route | None]] = {}
        self._day: str | None = None
        self._calls_today = 0
        self._stopped_today = False

    def route_for(self, aircraft: Aircraft) -> Route | None:
        """The ``route_chain.RouteSource`` face of :meth:`lookup`."""
        return self.lookup(aircraft.flight, aircraft.registration, aircraft.observed_at)

    def lookup(
        self, callsign: str | None, registration: str | None, observed_at: datetime
    ) -> Route | None:
        """Origin and destination of the flight ``callsign`` (else
        ``registration``) was flying at ``observed_at``, or None."""
        ident = (callsign or registration or "").strip().upper()
        if not ident or ident.startswith("~"):
            return None
        now = self._clock()
        cached = self._cache.get(ident)
        if cached is not None and now - cached[0] < self.config.cache_s:
            return cached[1]
        if not self._may_call(now):
            return None

        ident_type = "designator" if FLIGHT_CALLSIGN.match(ident) else "registration"
        query = urlencode({"ident_type": ident_type, "max_pages": 1})
        url = f"{self.config.url}/flights/{ident}?{query}"
        try:
            document = self._fetch(url, self.config.api_key, self.config.timeout_s)
        except AeroApiError as exc:
            if exc.status in (401, 403):
                log.error("AeroAPI rejected the key (%s); no more lookups today", exc)
                self._stopped_today = True
            else:
                log.warning("AeroAPI lookup for %s failed: %s", ident, exc)
            return None
        except Exception as exc:
            log.warning("AeroAPI lookup for %s failed: %s", ident, exc)
            return None
        route = pick_route(document, observed_at)
        log.info(
            "AeroAPI lookup %d of %d today for %s: %s (%d flights returned)",
            self._calls_today,
            self.config.daily_limit,
            ident,
            "no route" if route is None else route.codes,
            len(document.get("flights") or []),
        )
        self._cache[ident] = (now, route)
        self._expire(now)
        return route

    def usage(self) -> dict[str, Any]:
        """This key's usage this month, from the free ``/account/usage`` call."""
        start = datetime.fromtimestamp(self._clock(), tz=UTC).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        url = f"{self.config.url}/account/usage?{urlencode({'start': start.date().isoformat()})}"
        return self._fetch(url, self.config.api_key, self.config.timeout_s)

    def _may_call(self, now_s: float) -> bool:
        day = datetime.fromtimestamp(now_s, tz=UTC).date().isoformat()
        if day != self._day:
            self._day, self._calls_today, self._stopped_today = day, 0, False
        if self._stopped_today:
            return False
        if self._calls_today >= self.config.daily_limit:
            log.warning(
                "AeroAPI daily limit of %d lookups reached; no more until tomorrow (UTC)",
                self.config.daily_limit,
            )
            self._stopped_today = True
            return False
        self._calls_today += 1
        return True

    def _expire(self, now_s: float) -> None:
        for key in [k for k, (at, _) in self._cache.items() if now_s - at >= self.config.cache_s]:
            del self._cache[key]


def pick_route(document: dict[str, Any], observed_at: datetime) -> Route | None:
    """The origin and destination of whichever returned flight was in the air
    at ``observed_at``. A flight whose destination is not known yet (one
    without a flight plan, still in the air) gives a route with only its
    origin; flights with no proper airport code for the origin are passed
    over."""
    best: tuple[datetime, dict[str, Any]] | None = None
    for flight in document.get("flights") or []:
        if flight.get("cancelled"):
            continue
        off = _time(flight.get("actual_off")) or _time(flight.get("estimated_off"))
        if off is None or off > observed_at + _TIMING_SLACK:
            continue
        on = _time(flight.get("actual_on")) or _time(flight.get("estimated_on"))
        if on is not None and on < observed_at - _TIMING_SLACK:
            continue
        if best is None or off > best[0]:
            best = (off, flight)
    if best is None:
        return None
    flight = best[1]
    origin = _airport(flight.get("origin"))
    destination = _airport(flight.get("destination"))
    if origin is None:
        return None
    ident = str(flight.get("ident") or "")
    if destination is None:
        return Route(ident, (origin,), source=SOURCE, destination_unknown=True)
    return Route(ident, (origin, destination), source=SOURCE)


def _airport(data: Any) -> Airport | None:
    if not isinstance(data, dict):
        return None
    icao = data.get("code_icao") or data.get("code")
    if not icao or not str(icao).isalnum():
        return None  # position-only flights carry a coordinate string here
    return Airport(
        icao=str(icao),
        iata=str(data["code_iata"]) if data.get("code_iata") else None,
        name=str(data.get("name") or icao),
        location=str(data.get("city") or ""),
        lat_deg=None,
        lon_deg=None,
    )


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_json(url: str, api_key: str, timeout_s: float) -> dict[str, Any]:
    request = Request(
        url, headers={"x-apikey": api_key, "Accept": "application/json", "User-Agent": USER_AGENT}
    )
    try:
        with urlopen(request, timeout=timeout_s) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            detail = json.load(exc).get("detail") or exc.reason
        except Exception:
            detail = str(exc.reason)
        raise AeroApiError(exc.code, str(detail)) from None
