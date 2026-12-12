"""Compose the text of a post from a sighting.

Boundary module: this is where metres become the miles and feet the posts
have always used.

The base template uses ``${name}`` placeholders from :data:`VARIABLES`, the
same set v1 offered. Rules add hashtags, append a sentence, and can swap
in a different template, each gated by conditions on the sighting; see
:class:`Rule`. Rules are evaluated in order, all conditions of a rule must
hold, the first matching rule with a template wins, every matching rule's
``append`` text follows the body in rule order, and tags are appended
while the post stays within the poster's length limit. A rule marked ``skip`` posts
nothing for a matching sighting; see :func:`skipped_by`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, tzinfo
from string import Template

from abovetustin import geomath, units
from abovetustin.post.names import tidy_description, tidy_owner
from abovetustin.route import Airport, Route
from abovetustin.tracker import Sighting
from abovetustin.units import Magnitude

#: Placeholders a template may use, with what each one renders.
VARIABLES = {
    "id": "the sighting's id, time of closest approach and address: 20260101T200231Z_a1b2c3",
    "flight": "callsign, else registration, else the address",
    "icao": "the 24-bit address, upper case",
    "registration": "registration, if known",
    "type": "ICAO type designator, if known",
    "desc": "long type name, tidied: Boeing 737-800; the type designator when the name is unknown",
    "desc_raw": "long type name as readsb spells it: BOEING 737-800",
    "owner": "registered owner, tidied: Southwest Airlines, if known",
    "owner_raw": "owner as readsb spells it: SOUTHWEST AIRLINES CO",
    "airline": "the airline flying the callsign, if its designator is known",
    "operator": "the airline, else the owner: who is flying it",
    "year": "year of manufacture, if known",
    "category": "what the aircraft says it is: light, large, heavy, helicopter, glider, ...",
    "dist_mi": "closest-approach distance, statute miles",
    "dist_km": "closest-approach distance, kilometres",
    "dist_nm": "closest-approach distance, nautical miles",
    "alt_ft": "altitude at closest approach, feet",
    "alt_ft_comma": "altitude in feet with a thousands separator: 37,250; easier to read scrolling",
    "alt_m": "altitude at closest approach, metres",
    "alt_m_comma": "altitude in metres with a thousands separator",
    "el": "elevation above the horizon at closest approach, degrees",
    "az": "bearing from the receiver at closest approach, degrees",
    "heading": "compass point the aircraft was heading, e.g. SW",
    "track": "track at closest approach, degrees",
    "speed_mph": "ground speed, miles per hour",
    "speed_kmph": "ground speed, kilometres per hour",
    "speed_kts": "ground speed, knots",
    "vert_rate_ftpm": "vertical rate, feet per minute",
    "vert_rate_mpm": "vertical rate, metres per minute",
    "squawk": "squawk code",
    "rssi": "signal strength at closest approach, dB",
    "time": "local time at closest approach, HH:MM:SS",
    "date": "local date at closest approach, YYYY-MM-DD",
    "route": "the leg being flown, e.g. LAX-SFO; SBP-? when only the origin is known",
    "route_full": "every stop on the route, e.g. OMA-DEN-LAX-SFO, if known",
    "origin": "where this leg started, as an IATA code (else ICAO), if known",
    "origin_icao": "the origin's ICAO code, if known",
    "origin_city": "the city the origin airport serves, if known",
    "dest": "where this leg is going, as an IATA code (else ICAO), if known",
    "dest_icao": "the destination's ICAO code, if known",
    "dest_city": "the city the destination airport serves, if known",
    "route_source": "which source knew the route: adsb.im, standing-data or flightaware",
    "seen": "posted sightings of this aircraft, this one included; ? if anonymous",
    "seen_before": "earlier posted sightings of this aircraft, 0 the first time; ? if anonymous",
    "seen_ordinal": "the count as an ordinal: 1st, 2nd, 3rd, 11th, 22nd; ? if anonymous",
}

UNKNOWN = "?"

#: Where the aircraft photo goes among a post's images: nowhere, after the map or before it.
PHOTO_PLACEMENTS = ("none", "after", "before")

#: ADS-B emitter categories, in words.
CATEGORIES = {
    "A1": "light",
    "A2": "small",
    "A3": "large",
    "A4": "large",  # high-vortex large, the 757
    "A5": "heavy",
    "A6": "high-performance",
    "A7": "helicopter",
    "B1": "glider",
    "B2": "balloon",  # lighter than air
    "B3": "parachutist",
    "B4": "ultralight",
    "B6": "drone",
    "B7": "spacecraft",
    "C1": "emergency vehicle",
    "C2": "service vehicle",
    "C3": "obstruction",
}

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class TemplateError(ValueError):
    pass


def validate_template(text: str) -> None:
    """Raise :class:`TemplateError` if ``text`` uses an unknown placeholder
    or is malformed."""
    try:
        names = {m.group("named") or m.group("braced") for m in Template.pattern.finditer(text)}
    except Exception as exc:  # pragma: no cover - Template.pattern is permissive
        raise TemplateError(str(exc)) from exc
    names.discard(None)
    unknown = sorted(n for n in names if n not in VARIABLES)
    if unknown:
        raise TemplateError(f"unknown template variable(s): {', '.join(unknown)}")
    try:
        Template(text).substitute(dict.fromkeys(VARIABLES, ""))
    except ValueError as exc:
        raise TemplateError(f"malformed template: {exc}") from exc


@dataclass(frozen=True, slots=True)
class Rule:
    """A hashtag and/or replacement template, applied when every set
    condition holds, or with ``skip`` a reason not to post at all. Ranges
    are inclusive. Headings and hours may wrap: ``heading_min_deg=315,
    heading_max_deg=45`` is the northern quadrant."""

    tag: str | None = None
    template: str | None = None
    #: Text, with placeholders, added after the body (before the tags) when
    #: the rule holds: ``"${seen_ordinal} sighting."``.
    append: str | None = None
    skip: bool = False
    altitude_min_m: float | None = None
    altitude_max_m: float | None = None
    distance_min_m: float | None = None
    distance_max_m: float | None = None
    speed_min_m_per_s: float | None = None
    speed_max_m_per_s: float | None = None
    vertical_rate_min_m_per_s: float | None = None
    vertical_rate_max_m_per_s: float | None = None
    elevation_min_deg: float | None = None
    elevation_max_deg: float | None = None
    heading_min_deg: float | None = None
    heading_max_deg: float | None = None
    #: Local-time window, inclusive start, exclusive end; may cross midnight.
    hours: tuple[time, time] | None = None
    weekdays: frozenset[str] = frozenset()
    anonymous: bool | None = None
    on_ground: bool | None = None
    #: Needs readsb's aircraft database; see :attr:`Aircraft.military`.
    military: bool | None = None
    interesting: bool | None = None
    #: Whether readsb's database had a long type name, or a year, for the aircraft.
    desc_known: bool | None = None
    year_known: bool | None = None
    #: ICAO type designators (``EC35``, ``C172``), upper case; one must match.
    aircraft_types: frozenset[str] = frozenset()
    #: Emitter category codes (``A7``), upper case; one must match.
    categories: frozenset[str] = frozenset()
    #: Case-insensitive substrings; one must occur in the long type name, or
    #: in the airline or owner.
    desc_contains: tuple[str, ...] = ()
    operator_contains: tuple[str, ...] = ()
    year_min: int | None = None
    year_max: int | None = None
    #: Whether the callsign's route was found.
    route_known: bool | None = None
    #: Whether its destination is: a flight in the air without a plan has a
    #: route of ``SBP-?``, known where it left but not where it is going.
    destination_known: bool | None = None
    #: Source names (``flightaware``); the route must have come from one of them.
    route_sources: tuple[str, ...] = ()
    #: Airport codes, ICAO or IATA; the flight's origin (destination) must be one of them.
    origin: frozenset[str] = frozenset()
    destination: frozenset[str] = frozenset()
    #: How many posted sightings of this aircraft there are, this one
    #: included (``Sighting.seen``); an anonymous aircraft never matches.
    seen_min: int | None = None
    seen_max: int | None = None

    def matches(self, sighting: Sighting, local_time: datetime) -> bool:
        a = sighting.closest
        leg = leg_in_progress(sighting)
        checks = (
            _within(a.altitude_m, self.altitude_min_m, self.altitude_max_m),
            _within(a.distance_m, self.distance_min_m, self.distance_max_m),
            _within(a.ground_speed_m_per_s, self.speed_min_m_per_s, self.speed_max_m_per_s),
            _within(
                a.vertical_rate_m_per_s,
                self.vertical_rate_min_m_per_s,
                self.vertical_rate_max_m_per_s,
            ),
            _within(a.elevation_deg, self.elevation_min_deg, self.elevation_max_deg),
            _heading_within(a.track_deg, self.heading_min_deg, self.heading_max_deg),
            hours_within(local_time.time(), self.hours),
            not self.weekdays or WEEKDAYS[local_time.weekday()] in self.weekdays,
            self.anonymous is None or a.is_anonymous == self.anonymous,
            self.on_ground is None or a.on_ground == self.on_ground,
            self.military is None or a.military == self.military,
            self.interesting is None or a.interesting == self.interesting,
            self.desc_known is None or (a.description is not None) == self.desc_known,
            self.year_known is None or (a.year is not None) == self.year_known,
            not self.aircraft_types or (a.aircraft_type or "").upper() in self.aircraft_types,
            not self.categories or (a.category or "").upper() in self.categories,
            _contains_any(a.description, self.desc_contains),
            _contains_any(
                " | ".join(filter(None, (sighting.operator, a.owner))), self.operator_contains
            ),
            _within(a.year, self.year_min, self.year_max),
            self.route_known is None or (sighting.route is not None) == self.route_known,
            self.destination_known is None
            or (leg is not None and leg.destination is not None) == self.destination_known,
            not self.route_sources
            or (sighting.route is not None and sighting.route.source in self.route_sources),
            _airport_in(None if leg is None else leg.origin, self.origin),
            _airport_in(None if leg is None else leg.destination, self.destination),
            _within(sighting.seen, self.seen_min, self.seen_max),
        )
        return all(checks)


@dataclass(frozen=True, slots=True)
class PostConfig:
    template: str
    #: Appended to every post, after any rule tags, while there is room.
    hashtags: tuple[str, ...] = ()
    rules: tuple[Rule, ...] = ()
    #: Clock for ${time}, ${date} and the hours/weekdays conditions.
    tz: tzinfo | None = None
    #: Tracking sites linked on the last line of each post, in this order;
    #: the names are the keys of ``post.links.SITES``.
    links: tuple[str, ...] = ()
    #: One of PHOTO_PLACEMENTS: whether the aircraft photo is an image of the
    #: post and on which side of the map.
    photo: str = "none"


def variables(sighting: Sighting, tz: tzinfo | None = None) -> dict[str, str]:
    """Every template variable rendered as text, ``?`` where unknown."""
    a = sighting.closest
    q = units.Quantity
    local = a.observed_at.astimezone(tz)

    def conv(value_si: Magnitude | None, si_unit: str, target: str, fmt: str) -> str:
        if value_si is None:
            return UNKNOWN
        return format(q(value_si, si_unit).to(target).magnitude, fmt)

    def num(value: Magnitude | None, fmt: str) -> str:
        return UNKNOWN if value is None else format(value, fmt)

    route = sighting.route
    leg = leg_in_progress(sighting)
    origin = None if leg is None else leg.origin
    dest = None if leg is None else leg.destination

    return {
        "id": sighting.id,
        "flight": a.ident,
        "icao": a.hex.upper(),
        "registration": a.registration or UNKNOWN,
        "type": a.aircraft_type or UNKNOWN,
        "desc": tidy_description(a.description) or a.aircraft_type or UNKNOWN,
        "desc_raw": a.description or UNKNOWN,
        "owner": tidy_owner(a.owner) or UNKNOWN,
        "owner_raw": a.owner or UNKNOWN,
        "airline": sighting.operator or UNKNOWN,
        "operator": sighting.operator or tidy_owner(a.owner) or UNKNOWN,
        "year": UNKNOWN if a.year is None else str(a.year),
        "category": category_name(a.category),
        "dist_mi": conv(a.distance_m, "m", "mi", ".1f"),
        "dist_km": conv(a.distance_m, "m", "km", ".1f"),
        "dist_nm": conv(a.distance_m, "m", "nmi", ".1f"),
        "alt_ft": conv(a.altitude_m, "m", "ft", ".0f"),
        "alt_ft_comma": conv(a.altitude_m, "m", "ft", ",.0f"),
        "alt_m": conv(a.altitude_m, "m", "m", ".0f"),
        "alt_m_comma": conv(a.altitude_m, "m", "m", ",.0f"),
        "el": num(a.elevation_deg, ".1f"),
        "az": num(a.bearing_deg, ".0f"),
        "heading": geomath.compass_point(a.track_deg),
        "track": num(a.track_deg, ".0f"),
        "speed_mph": conv(a.ground_speed_m_per_s, "m/s", "mph", ".0f"),
        "speed_kmph": conv(a.ground_speed_m_per_s, "m/s", "km/h", ".0f"),
        "speed_kts": conv(a.ground_speed_m_per_s, "m/s", "knot", ".0f"),
        "vert_rate_ftpm": conv(a.vertical_rate_m_per_s, "m/s", "ft/min", "+.0f"),
        "vert_rate_mpm": conv(a.vertical_rate_m_per_s, "m/s", "m/min", "+.0f"),
        "squawk": a.squawk or UNKNOWN,
        "rssi": num(a.rssi_db, ".1f"),
        "time": local.strftime("%H:%M:%S"),
        "date": local.strftime("%Y-%m-%d"),
        "route": UNKNOWN if leg is None else leg.codes,
        "route_full": UNKNOWN if route is None else route.codes,
        "origin": UNKNOWN if origin is None else origin.code,
        "origin_icao": UNKNOWN if origin is None else origin.icao,
        "origin_city": UNKNOWN if origin is None or not origin.location else origin.location,
        "dest": UNKNOWN if dest is None else dest.code,
        "dest_icao": UNKNOWN if dest is None else dest.icao,
        "dest_city": UNKNOWN if dest is None or not dest.location else dest.location,
        "route_source": route.source if route is not None and route.source else UNKNOWN,
        "seen": UNKNOWN if sighting.seen is None else str(sighting.seen),
        "seen_before": UNKNOWN if sighting.seen is None else str(sighting.seen - 1),
        "seen_ordinal": UNKNOWN if sighting.seen is None else ordinal(sighting.seen),
    }


def ordinal(n: int) -> str:
    """``1st``, ``2nd``, ``3rd``, ``4th``, ``11th``, ``12th``, ``13th``, ``21st``, ``101st``."""
    if 10 <= n % 100 <= 13:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def skip_rules_need_route(config: PostConfig) -> str | None:
    """The first skip rule that looks at the route (``post.rules[3]`` say),
    or None when the skip decision can be made before the route is known."""
    for index, rule in enumerate(config.rules):
        if rule.skip and (
            rule.route_known is not None
            or rule.destination_known is not None
            or rule.route_sources
            or rule.origin
            or rule.destination
        ):
            return f"post.rules[{index}]"
    return None


def skipped_by(sighting: Sighting, config: PostConfig) -> str | None:
    """Why the sighting should not be posted: the name of the first skip
    rule it matches, ``post.rules[3]`` say, or None to post it."""
    local = sighting.closest.observed_at.astimezone(config.tz)
    for index, rule in enumerate(config.rules):
        if rule.skip and rule.matches(sighting, local):
            return f"post.rules[{index}]"
    return None


def leg_in_progress(sighting: Sighting) -> Route | None:
    """The leg of the route the aircraft was on at closest approach: a
    multi-stop route reduced to the two airports it was between."""
    if sighting.route is None:
        return None
    a = sighting.closest
    return sighting.route.leg_at((a.lat_deg, a.lon_deg))


def category_name(code: str | None) -> str:
    """The emitter category in a word, ``?`` for none or the unassigned codes."""
    return CATEGORIES.get((code or "").upper(), UNKNOWN)


def matched_rules(sighting: Sighting, config: PostConfig) -> list[Rule]:
    """The rules that hold for the sighting, in config order."""
    local = sighting.closest.observed_at.astimezone(config.tz)
    return [rule for rule in config.rules if rule.matches(sighting, local)]


def matched_tags(sighting: Sighting, config: PostConfig) -> list[str]:
    """The tags of the rules that hold, in config order."""
    return [rule.tag for rule in matched_rules(sighting, config) if rule.tag]


def compose(sighting: Sighting, config: PostConfig, max_length: int) -> str:
    """The post text: the (possibly rule-chosen) template filled in, then
    rule tags and the standing hashtags appended while they fit."""
    matched = matched_rules(sighting, config)
    template = next((r.template for r in matched if r.template), config.template)
    values = variables(sighting, config.tz)
    text = Template(template).substitute(values)
    for rule in matched:
        if rule.append:
            text += " " + Template(rule.append).substitute(values)
    for tag in [r.tag for r in matched if r.tag] + list(config.hashtags):
        if tag in text.split():
            continue
        if len(text) + 1 + len(tag) <= max_length:
            text += " " + tag
    return text


def _within(value: Magnitude | None, low: Magnitude | None, high: Magnitude | None) -> bool:
    if low is None and high is None:
        return True
    if value is None:
        return False
    return (low is None or value >= low) and (high is None or value <= high)


def _heading_within(value_deg: float | None, low_deg: float | None, high_deg: float | None) -> bool:
    if low_deg is None and high_deg is None:
        return True
    if value_deg is None:
        return False
    value_deg %= 360
    low_deg = 0.0 if low_deg is None else low_deg % 360
    high_deg = 360.0 if high_deg is None else high_deg % 360
    if low_deg <= high_deg:
        return low_deg <= value_deg <= high_deg
    return value_deg >= low_deg or value_deg <= high_deg  # wraps through north


def category_code(word: str) -> str | None:
    """``helicopter`` or ``a7`` to ``A7``; None for anything else."""
    word = word.strip()
    if word.upper() in CATEGORIES:
        return word.upper()
    for code, name in CATEGORIES.items():
        if name == word.lower():
            return code
    return None


def _contains_any(text: str | None, needles: tuple[str, ...]) -> bool:
    if not needles:
        return True
    if not text:
        return False
    haystack = text.lower()
    return any(needle.lower() in haystack for needle in needles)


def _airport_in(airport: Airport | None, codes: frozenset[str]) -> bool:
    if not codes:
        return True
    return airport is not None and any(airport.is_called(code) for code in codes)


def hours_within(value: time, window: tuple[time, time] | None) -> bool:
    """Whether ``value`` falls in the window: inclusive start, exclusive end,
    which may cross midnight. No window means always."""
    if window is None:
        return True
    start, end = window
    if start <= end:
        return start <= value < end
    return value >= start or value < end  # crosses midnight
