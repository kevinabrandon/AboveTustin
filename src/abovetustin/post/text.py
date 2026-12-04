"""Human-readable one-liners for sightings.

Boundary module: this is where metres become the miles and feet people
expect to read. The full post templates arrive with the first social
poster; this is the fixed summary used by the log and the dry run.
"""

from __future__ import annotations

from datetime import tzinfo

from abovetustin import geomath, units
from abovetustin.tracker import Sighting


def summary(sighting: Sighting, tz: tzinfo | None = None, airframe: bool = False) -> str:
    """One line, for example::

        TEST001 (SMF-SNA): 0.2 mi away at 1,600 ft, 59.7° above the horizon,
        heading SW at 132 mph, 20:02:31

    The route joins the label when known. With ``airframe`` the label also
    names the registration and the 24-bit address (those that are known and
    not already the label), ``TEST001 (SMF-SNA), registration N12345, hex
    A1B2C3: ...``, so that whoever reads the post, a person or a page that
    shows the feed, can find the aircraft elsewhere, a photo of it for one.
    ``tz`` selects the clock the time is shown in; ``None`` means local time.
    """
    a = sighting.closest
    q = units.Quantity
    label = a.ident if sighting.route is None else f"{a.ident} ({sighting.route.codes})"
    if airframe:
        if a.registration and a.registration != a.ident:
            label += f", registration {a.registration}"
        if not a.hex.startswith("~") and a.hex.upper() != a.ident:
            label += f", hex {a.hex.upper()}"
    where = f"{label}: {q(a.distance_m, 'm').to('mi').magnitude:.1f} mi away"
    if a.on_ground:
        where += ", on the ground"
    elif a.altitude_m is not None:
        where += f" at {q(a.altitude_m, 'm').to('ft').magnitude:,.0f} ft"
    parts = [where]
    if a.elevation_deg is not None:
        parts.append(f"{a.elevation_deg:.1f}° above the horizon")
    if a.track_deg is not None:
        heading = f"heading {geomath.compass_point(a.track_deg)}"
        if a.ground_speed_m_per_s is not None:
            heading += f" at {q(a.ground_speed_m_per_s, 'm/s').to('mph').magnitude:.0f} mph"
        parts.append(heading)
    parts.append(a.observed_at.astimezone(tz).strftime("%H:%M:%S"))
    return ", ".join(parts)
