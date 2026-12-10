from dataclasses import replace
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from abovetustin.aircraft import Aircraft
from abovetustin.post.links import SITES, Link, tracking_links
from abovetustin.tracker import Sighting

# 04:02 UTC on the 2nd is still the 1st in California: the trace date is the UTC one.
T0 = datetime(2026, 1, 2, 4, 2, 31, tzinfo=UTC)
CLOSEST = Aircraft(
    hex="A1B2C3",
    flight="SKW4530",
    registration=None,
    aircraft_type=None,
    lat_deg=33.75,
    lon_deg=-117.82,
    altitude_m=487.68,
    on_ground=False,
    ground_speed_m_per_s=59.14,
    track_deg=225.0,
    vertical_rate_m_per_s=None,
    squawk=None,
    rssi_db=None,
    seen_s=0.0,
    seen_pos_s=0.0,
    distance_m=321.87,
    bearing_deg=190.0,
    elevation_deg=59.7,
    observed_at=T0.astimezone(ZoneInfo("America/Los_Angeles")),
)
SIGHTING = Sighting(CLOSEST, T0, T0, 1)


def test_globe_sites_link_the_address_and_the_utc_day():
    assert tracking_links(SIGHTING, ("adsb.fi",)) == [
        Link("adsb.fi", "https://globe.adsb.fi/?icao=a1b2c3&showTrace=2026-01-02")
    ]
    assert [k.url.split("/?")[0] for k in tracking_links(SIGHTING, tuple(SITES))][:3] == [
        "https://globe.adsb.fi",
        "https://globe.adsb.lol",
        "https://globe.airplanes.live",
    ]


def test_callsign_sites_need_a_callsign():
    links = tracking_links(SIGHTING, ("flightaware", "flightradar24"))
    assert [(k.label, k.url) for k in links] == [
        ("FlightAware", "https://www.flightaware.com/live/flight/SKW4530"),
        ("Flightradar24", "https://www.flightradar24.com/SKW4530"),
    ]
    no_call = replace(SIGHTING, closest=replace(CLOSEST, flight=None))
    assert [k.label for k in tracking_links(no_call, ("flightaware", "adsb.fi"))] == ["adsb.fi"]


def test_order_is_the_configs_and_nothing_without_sites():
    labels = [k.label for k in tracking_links(SIGHTING, ("flightaware", "adsb.fi"))]
    assert labels == ["FlightAware", "adsb.fi"]
    assert tracking_links(SIGHTING, ()) == []


def test_anonymous_aircraft_get_no_links():
    anon = replace(SIGHTING, closest=replace(CLOSEST, hex="~a1b2c3", flight="SKW4530"))
    assert tracking_links(anon, tuple(SITES)) == []


def test_every_site_has_a_label_and_the_url_is_absolute():
    for name, (label, build) in SITES.items():
        assert label and name
        url = build(CLOSEST)
        assert url is not None and url.startswith("https://")
