"""One aircraft as seen from the receiver at one instant."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class Aircraft:
    """A single aircraft sample, in SI units, relative to the receiver.

    Everything a data source cannot supply is ``None``; the tracker and the
    post templates decide what to do about gaps.
    """

    #: 24-bit address as six lower-case hex digits. A leading ``~`` marks a
    #: synthetic address assigned by MLAT or TIS-B, which identifies nothing.
    hex: str
    flight: str | None
    registration: str | None
    aircraft_type: str | None
    lat_deg: float
    lon_deg: float
    altitude_m: float | None
    on_ground: bool
    ground_speed_m_per_s: float | None
    track_deg: float | None
    vertical_rate_m_per_s: float | None
    squawk: str | None
    rssi_db: float | None
    #: Seconds since the last message, and since the last position.
    seen_s: float
    seen_pos_s: float
    #: Relative to the receiver.
    distance_m: float
    bearing_deg: float
    elevation_deg: float | None
    observed_at: datetime
    #: readsb's database flags for the address (bit 0 military, 1 interesting,
    #: 2 PIA, 3 LADD). readsb leaves the field out when it is zero and when it
    #: runs without an aircraft database, so None means "no flags set" at best.
    db_flags: int | None = None
    #: From readsb's aircraft database, when it has them: the long type name
    #: ("AIRBUS HELICOPTERS EC-135/635"), the registered owner or operator,
    #: and the year of manufacture.
    description: str | None = None
    owner: str | None = None
    year: int | None = None
    #: ADS-B emitter category the aircraft broadcasts, ``A0`` to ``D7``:
    #: A1 light, A3 large, A5 heavy, A7 rotorcraft, B1 glider and so on.
    category: str | None = None

    @property
    def is_anonymous(self) -> bool:
        return self.hex.startswith("~")

    @property
    def interesting(self) -> bool:
        """Flagged as interesting in readsb's aircraft database."""
        return self.db_flags is not None and bool(self.db_flags & 2)

    @property
    def military(self) -> bool:
        """Listed as military in readsb's aircraft database. False when there
        is no database, so a condition on it cannot match until there is; the
        registration and type fields, which the same database supplies, tell
        the two apart."""
        return self.db_flags is not None and bool(self.db_flags & 1)

    @property
    def ident(self) -> str:
        """Best human label: callsign, else registration, else the address."""
        return self.flight or self.registration or self.hex.upper()
