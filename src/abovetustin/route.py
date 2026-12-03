"""Where a flight came from and where it is going."""

from dataclasses import dataclass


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
