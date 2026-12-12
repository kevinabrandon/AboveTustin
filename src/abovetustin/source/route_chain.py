"""Where a flight's route comes from: sources asked in turn.

Each source answers from what it has, a crowd-fed route API, a schedule
table, a paid flight-plan API, and the first believable answer wins. The
chain is an ordered list of source names in the config, any of them or
none, so a paid source can sit behind the free ones and pay only for what
they missed, or in front of them if its owner trusts it more. The source
that answered travels with the route (``Route.source``), for the post to
mention and the rules to match on. When the paid sources all sit behind the
free ones, the chain can be asked in two steps: the free sources for every
sighting, and the paid ones only for a sighting that is going to be posted,
so a sighting the skip rules drop costs nothing.

A route that places its airports is checked against where the aircraft
actually was before it is believed, because callsigns get reused and the
tables lag. It must lie within ``max_off_route_m`` (or 15 % of the leg, for
long legs that bend around weather and airways) of one leg of the route.
Sideways wander is one thing, but no flight is far behind the airport it
left or far past the one it is bound for, so the aircraft may be at most
``max_past_end_m`` beyond either end of the leg. And an aircraft below
``low_altitude_m`` is landing or departing, so one of the route's airports
must be within ``terminal_radius_m`` of it: an airliner at 2,800 ft and
200 mi/h, 230 km from the nearest airport of its supposed route and 130 km
behind the departure end, is flying some other route under a reused
number. A rejected answer is not the end: the next source gets its turn.
A source that names airports without placing them (FlightAware) is taken
at its word, since its answer is already specific to this aircraft and
this time. So is a route with no destination on record (a flight in the
air without a plan): where it is landing is anyone's guess, so the
low-altitude check cannot apply.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from abovetustin import geomath
from abovetustin.aircraft import Aircraft
from abovetustin.geomath import LatLonDeg
from abovetustin.route import Route

log = logging.getLogger(__name__)

#: Long legs wander: allow this fraction of the leg as well as the fixed limit.
OFF_ROUTE_FRACTION = 0.15


class RouteSource(Protocol):
    """One place routes come from."""

    #: Short, stable, and what ``Route.source`` carries: ``adsb.im``, ``flightaware``.
    name: str
    #: Whether each call is billed; a paid source can be left for the sightings that will post.
    paid: bool

    def route_for(self, aircraft: Aircraft) -> Route | None:
        """The route this aircraft is flying, or None if the source has none.
        Failures are logged and answered with None, never raised."""
        ...


@dataclass(frozen=True, slots=True)
class Plausibility:
    """The geometry that a route must agree with to be believed."""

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

    def rejects(self, route: Route, position: LatLonDeg, altitude_m: float | None) -> str | None:
        """Why an aircraft at ``position`` and ``altitude_m`` cannot be flying
        ``route``, or None if it can. Legs with unplaced airports are not
        measured, and a route with none that can be is believed."""
        off_m = route.off_route_m(position, self.max_past_end_m)
        if off_m > self.limit_m(route):
            return f"passes {off_m / 1000:.0f} km from here"
        past_m = route.past_end_m(position)
        if past_m > self.max_past_end_m:
            return f"the aircraft is {past_m / 1000:.0f} km beyond the ends of the leg"
        if (
            altitude_m is not None
            and altitude_m < self.low_altitude_m
            and not route.destination_unknown  # it may be landing anywhere
        ):
            nearest_m = route.nearest_airport_m(position)
            if nearest_m is not None and nearest_m > self.terminal_radius_m:
                return (
                    f"at {altitude_m:.0f} m the aircraft is landing or departing, but the "
                    f"nearest of its airports is {nearest_m / 1000:.0f} km away"
                )
        return None

    def limit_m(self, route: Route) -> float:
        """How far off the route an aircraft may be and still be on it."""
        legs = [
            geomath.distance_m(a, b)
            for s, e in route.legs
            if (a := s.position) is not None and (b := e.position) is not None
        ]
        return max(self.max_off_route_m, OFF_ROUTE_FRACTION * max(legs, default=0.0))


class RouteChain:
    """Sources asked in order; the first believable route wins."""

    def __init__(self, sources: Sequence[RouteSource], plausibility: Plausibility) -> None:
        self.sources = tuple(sources)
        self.plausibility = plausibility

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(source.name for source in self.sources)

    @property
    def paid_names(self) -> tuple[str, ...]:
        return tuple(source.name for source in self.sources if _paid(source))

    @property
    def paid_last(self) -> bool:
        """Whether there is a paid source and every paid source comes after
        every free one, so the paid ones can be asked in a second step
        without changing which answer wins."""
        flags = [_paid(source) for source in self.sources]
        return any(flags) and flags == sorted(flags)

    def route_for(self, aircraft: Aircraft, *, paid: bool = True) -> Route | None:
        """The first believable route from the sources in order; with
        ``paid=False`` the paid sources are left out."""
        return self._route_from([s for s in self.sources if paid or not _paid(s)], aircraft)

    def paid_route_for(self, aircraft: Aircraft) -> Route | None:
        """The second step: only the paid sources, for a sighting the free
        ones could not place."""
        return self._route_from([s for s in self.sources if _paid(s)], aircraft)

    def _route_from(self, sources: Sequence[RouteSource], aircraft: Aircraft) -> Route | None:
        if aircraft.is_anonymous:
            return None
        position = (aircraft.lat_deg, aircraft.lon_deg)
        for source in sources:
            route = source.route_for(aircraft)
            if route is None:
                continue
            reason = self.plausibility.rejects(route, position, aircraft.altitude_m)
            if reason is not None:
                log.info(
                    "route %s for %s from %s: %s; not this aircraft's route",
                    route.codes,
                    aircraft.ident,
                    source.name,
                    reason,
                )
                continue
            log.info("route %s for %s from %s", route.codes, aircraft.ident, source.name)
            return route
        return None


def _paid(source: RouteSource) -> bool:
    return bool(getattr(source, "paid", False))
