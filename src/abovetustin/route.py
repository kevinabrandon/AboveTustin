"""Where a flight came from and where it is going."""

from __future__ import annotations

from dataclasses import dataclass

from abovetustin import geomath
from abovetustin.geomath import LatLonDeg


@dataclass(frozen=True, slots=True)
class Airport:
    icao: str
    #: Three-letter code travellers know, when the airport has one.
    iata: str | None
    name: str
    #: The city or town the airport serves.
    location: str
    lat_deg: float
    lon_deg: float

    @property
    def position(self) -> LatLonDeg:
        return (self.lat_deg, self.lon_deg)

    @property
    def code(self) -> str:
        """The IATA code, else the ICAO one."""
        return self.iata or self.icao

    def is_called(self, code: str) -> bool:
        """True if ``code`` is this airport's ICAO or IATA code, any case."""
        return code.upper() in (self.icao.upper(), (self.iata or "").upper())


@dataclass(frozen=True, slots=True)
class Route:
    """The airports a callsign is scheduled through, in flown order. Most
    routes have two; a flight with a stop has three or more."""

    callsign: str
    airports: tuple[Airport, ...]

    @property
    def origin(self) -> Airport:
        return self.airports[0]

    @property
    def destination(self) -> Airport:
        return self.airports[-1]

    @property
    def codes(self) -> str:
        """Short form, for example ``SMF-SNA``."""
        return "-".join(a.code for a in self.airports)

    @property
    def legs(self) -> tuple[tuple[Airport, Airport], ...]:
        return tuple(zip(self.airports, self.airports[1:], strict=False))

    def off_route_m(self, point: LatLonDeg, slack_m: float) -> float:
        """How far ``point`` is from the nearest leg of the route, treating a
        leg as its great circle plus ``slack_m`` beyond each end, so an
        aircraft over the house on its way in or out still counts. A route
        that stays at one airport is a point, and the distance is to it."""
        if not self.legs:
            return geomath.distance_m(self.airports[0].position, point)
        return min(_leg_distance_m(start, end, point, slack_m) for start, end in self.legs)

    def leg_at(self, point: LatLonDeg) -> Route:
        """The leg of a multi-stop route that passes nearest ``point``, as a
        two-airport route: what the aircraft is actually flying when it goes
        over. A one- or two-airport route is its own leg."""
        if len(self.airports) <= 2:
            return self
        start, end = min(self.legs, key=lambda leg: _leg_distance_m(*leg, point, 0.0))
        return Route(self.callsign, (start, end))


def _leg_distance_m(start: Airport, end: Airport, point: LatLonDeg, slack_m: float) -> float:
    if start.position == end.position:
        return geomath.distance_m(start.position, point)
    along = geomath.along_track_m(start.position, end.position, point)
    length = geomath.distance_m(start.position, end.position)
    off = abs(geomath.cross_track_m(start.position, end.position, point))
    overshoot = max(-along - slack_m, along - length - slack_m, 0.0)
    return max(off, overshoot)
