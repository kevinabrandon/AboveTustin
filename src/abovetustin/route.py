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
    #: Unknown for some sources, which rules the airport out of the geometry
    #: below but not out of a post.
    lat_deg: float | None
    lon_deg: float | None

    @property
    def position(self) -> LatLonDeg | None:
        if self.lat_deg is None or self.lon_deg is None:
            return None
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
    routes have two; a flight with a stop has three or more. A flight in the
    air without a flight plan has only the airport it took off from on record:
    ``destination_unknown`` says so, and the route reads ``SBP-?``."""

    callsign: str
    airports: tuple[Airport, ...]
    #: Where it came from: "standing-data", "flightaware"; "" when unrecorded.
    source: str = ""
    #: True when the flight is bound for nowhere on record; ``airports`` then
    #: ends at the last airport that is known.
    destination_unknown: bool = False

    @property
    def origin(self) -> Airport:
        return self.airports[0]

    @property
    def destination(self) -> Airport | None:
        return None if self.destination_unknown else self.airports[-1]

    @property
    def codes(self) -> str:
        """Short form, for example ``SMF-SNA``; ``SBP-?`` when the flight's
        destination is not known."""
        codes = [a.code for a in self.airports]
        if self.destination_unknown:
            codes.append("?")
        return "-".join(codes)

    @property
    def legs(self) -> tuple[tuple[Airport, Airport], ...]:
        return tuple(zip(self.airports, self.airports[1:], strict=False))

    def off_route_m(self, point: LatLonDeg, slack_m: float) -> float:
        """How far ``point`` is from the nearest leg of the route, treating a
        leg as its great circle plus ``slack_m`` beyond each end, so an
        aircraft over the house on its way in or out still counts. A route
        that stays at one airport is a point, and the distance is to it. A
        route whose destination is unknown may be anywhere past its last known
        airport, so it is not measured beyond its known legs. Legs whose
        airports have no coordinates cannot be measured; a route with none
        that can is taken at its word, 0."""
        distances = [
            d
            for d in (_leg_distance_m(s, e, point, slack_m) for s, e in self.legs)
            if d is not None
        ]
        if distances:
            return min(distances)
        only = self.airports[0].position
        if self.legs or only is None or self.destination_unknown:
            return 0.0
        return geomath.distance_m(only, point)

    def past_end_m(self, point: LatLonDeg) -> float:
        """How far ``point`` lies behind the start or beyond the end of the
        nearest leg, measured along the leg; zero between them. A flight is
        never far behind the airport it left or far past the one it is bound
        for, however much it wanders sideways, so a point well past an end is
        on some other route. A route that stays at one airport has no ends."""
        measured = [
            (d, leg) for leg in self.legs if (d := _leg_distance_m(*leg, point, 0.0)) is not None
        ]
        if not measured:
            return 0.0
        start, end = min(measured, key=lambda item: item[0])[1]
        a, b = start.position, end.position
        if a is None or b is None or a == b:
            return 0.0
        along = geomath.along_track_m(a, b, point)
        length = geomath.distance_m(a, b)
        return max(-along, along - length, 0.0)

    def nearest_airport_m(self, point: LatLonDeg) -> float | None:
        """The distance from ``point`` to the closest of the route's airports
        whose position is known; None when none is."""
        distances = [geomath.distance_m(p, point) for a in self.airports if (p := a.position)]
        return min(distances) if distances else None

    def leg_at(self, point: LatLonDeg) -> Route:
        """The leg of a multi-stop route that passes nearest ``point``, as a
        two-airport route: what the aircraft is actually flying when it goes
        over. A one- or two-airport route is its own leg."""
        if len(self.airports) <= 2:
            return self
        measured = [
            (d, leg) for leg in self.legs if (d := _leg_distance_m(*leg, point, 0.0)) is not None
        ]
        if not measured:
            return self
        start, end = min(measured, key=lambda item: item[0])[1]
        return Route(self.callsign, (start, end), source=self.source)


def _leg_distance_m(start: Airport, end: Airport, point: LatLonDeg, slack_m: float) -> float | None:
    a, b = start.position, end.position
    if a is None or b is None:
        return None
    if a == b:
        return geomath.distance_m(a, point)
    along = geomath.along_track_m(a, b, point)
    length = geomath.distance_m(a, b)
    off = abs(geomath.cross_track_m(a, b, point))
    overshoot = max(-along - slack_m, along - length - slack_m, 0.0)
    return max(off, overshoot)
