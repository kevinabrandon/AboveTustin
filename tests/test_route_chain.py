from dataclasses import replace
from datetime import UTC, datetime

import pytest

from abovetustin.aircraft import Aircraft
from abovetustin.route import Airport, Route
from abovetustin.source.route_chain import Plausibility, RouteChain

T0 = datetime(2026, 12, 4, 19, 46, tzinfo=UTC)
# Southern California's airports, and a receiver in Tustin.
TUSTIN = (33.7458, -117.8261)


def airport(icao: str, lat_deg: float | None, lon_deg: float | None) -> Airport:
    return Airport(icao, icao[1:], icao, "", lat_deg, lon_deg)


AP_LAX = airport("KLAX", 33.9425, -118.408)
AP_SNA = airport("KSNA", 33.6757, -117.868)
AP_SFO = airport("KSFO", 37.6189, -122.375)
AP_SMF = airport("KSMF", 38.6954, -121.591)
AP_SAN = airport("KSAN", 32.7336, -117.19)
AP_SEA = airport("KSEA", 47.449, -122.309)
AP_ATL = airport("KATL", 33.6367, -84.4281)
AP_ORD = airport("KORD", 41.9786, -87.9048)
#: FlightAware names airports without placing them.
AP_FUL_UNPLACED = airport("KFUL", None, None)
AP_SFO_UNPLACED = airport("KSFO", None, None)


def plane(
    callsign: str | None = "SWA503",
    position: tuple[float, float] = TUSTIN,
    altitude_m: float | None = 3000.0,
    registration: str | None = "N8325D",
    hex: str = "a1b2c3",
) -> Aircraft:
    return Aircraft(
        hex=hex,
        flight=callsign,
        registration=registration,
        aircraft_type="B737",
        lat_deg=position[0],
        lon_deg=position[1],
        altitude_m=altitude_m,
        on_ground=False,
        ground_speed_m_per_s=120.0,
        track_deg=180.0,
        vertical_rate_m_per_s=0.0,
        squawk="2200",
        rssi_db=-8.1,
        seen_s=0.1,
        seen_pos_s=0.2,
        distance_m=5000.0,
        bearing_deg=90.0,
        elevation_deg=30.0,
        observed_at=T0,
    )


class Source:
    """A route source scripted by callsign."""

    def __init__(self, name, answers, paid=False):
        self.name = name
        self.paid = paid
        self.answers = dict(answers)
        self.asked = []

    def route_for(self, aircraft):
        self.asked.append(aircraft.flight)
        return self.answers.get(aircraft.flight)


def route(name, *airports, source=""):
    return Route(name, airports, source=source)


class TestPlausibility:
    def reason(self, position, altitude_m, *airports):
        return Plausibility().rejects(Route("X", airports), position, altitude_m)

    def test_on_the_leg(self):
        assert self.reason(TUSTIN, 3000.0, AP_SMF, AP_SNA) is None  # inbound, just short of SNA
        assert self.reason(TUSTIN, 10_000.0, AP_SAN, AP_SFO) is None  # overflying at cruise

    def test_a_destination_unknown_is_believed_wherever_it_is(self):
        # Low and far from the airport it left, but bound for nowhere on record,
        # so it may well be landing somewhere else.
        half = Route("N1", (AP_SEA,), source="flightaware", destination_unknown=True)
        assert Plausibility().rejects(half, TUSTIN, 800.0) is None
        assert Plausibility().rejects(half, TUSTIN, 10_000.0) is None
        # Without the flag the same single airport is a point the aircraft must be near.
        assert Plausibility().rejects(Route("N1", (AP_SEA,)), TUSTIN, 800.0) is not None

    def test_far_off_the_line(self):
        assert "km from here" in self.reason(TUSTIN, 10_000.0, AP_ATL, AP_ORD)

    def test_limit_grows_with_the_leg(self):
        limit = Plausibility(max_off_route_m=150_000.0).limit_m
        assert limit(Route("X", (AP_SNA, AP_SFO))) == 150_000.0
        assert limit(Route("X", (AP_ATL, AP_ORD))) == 150_000.0
        assert limit(Route("X", (AP_LAX, AP_SEA))) == pytest.approx(0.15 * 1_537_000, rel=0.02)
        assert limit(Route("X", (AP_SNA, AP_SNA))) == 150_000.0
        assert limit(Route("X", (AP_FUL_UNPLACED, AP_SFO_UNPLACED))) == 150_000.0

    def test_a_reused_number_behind_the_departure_end(self):
        # The real case: an A320 called UAL1962 on approach to a regional airport,
        # while the standing data still had UAL1962 as a 3,700 km leg out of a hub
        # 230 km away. It was 190 km off that leg, within the 15 % such a leg is
        # allowed, but 130 km behind the departure end. Along the equator: leg 0° to
        # 33° east, aircraft 1.7° north and 1.2° west of the start.
        leg = (airport("AAAA", 0.0, 0.0), airport("BBBB", 0.0, 33.0))
        assert "133 km beyond the ends" in self.reason((1.7, -1.2), 10_000.0, *leg)
        assert self.reason((1.7, 16.0), 10_000.0, *leg) is None  # mid-leg, 189 km off is fine
        assert self.reason((0.5, -0.8), 10_000.0, *leg) is None  # 89 km behind: departing

    def test_too_low_to_be_this_far_from_its_airports(self):
        # SAN-SFO passes over Tustin, 127 km from SAN: fine at cruise, not at 2,800 ft.
        assert self.reason(TUSTIN, 10_668.0, AP_SAN, AP_SFO) is None
        assert self.reason(TUSTIN, None, AP_SAN, AP_SFO) is None  # altitude unknown: no check
        reason = self.reason(TUSTIN, 853.0, AP_SAN, AP_SFO)
        assert "landing or departing" in reason and "127 km away" in reason
        # 2,800 ft over Tustin on a route that uses SNA, 9 km away, is just landing.
        assert self.reason(TUSTIN, 853.0, AP_SNA, AP_SFO) is None

    def test_unplaced_airports_are_believed(self):
        assert self.reason(TUSTIN, 853.0, AP_FUL_UNPLACED, AP_SFO_UNPLACED) is None
        # One placed airport is enough for the terminal check, though.
        assert self.reason(TUSTIN, 853.0, AP_FUL_UNPLACED, AP_SNA) is None
        assert "landing or departing" in self.reason(TUSTIN, 853.0, AP_FUL_UNPLACED, AP_SAN)


class TestRouteChain:
    def test_asks_in_order_and_the_first_answer_wins(self):
        smf_sna = route("SWA503", AP_SMF, AP_SNA, source="adsb.im")
        first = Source("adsb.im", {"SWA503": smf_sna})
        second = Source("standing-data", {"SWA503": route("SWA503", AP_SAN, AP_SFO)})
        chain = RouteChain([first, second], Plausibility())
        assert chain.route_for(plane("SWA503")) is smf_sna
        assert (first.asked, second.asked) == (["SWA503"], [])
        assert chain.names == ("adsb.im", "standing-data")

    def test_falls_through_when_a_source_has_nothing(self):
        first = Source("adsb.im", {})
        second = Source("standing-data", {"SWA503": route("SWA503", AP_SMF, AP_SNA)})
        chain = RouteChain([first, second], Plausibility())
        assert chain.route_for(plane("SWA503")).codes == "SMF-SNA"
        assert first.asked == second.asked == ["SWA503"]

    def test_a_rejected_answer_gives_the_next_source_its_turn(self, caplog):
        # The stale hub route is rejected on geometry; FlightAware, which places
        # no airports, is believed for the flight it actually found.
        stale = Source("standing-data", {"UAL1962": route("UAL1962", AP_ATL, AP_ORD)})
        paid = Source(
            "flightaware",
            {"UAL1962": route("UAL1962", AP_SFO_UNPLACED, AP_FUL_UNPLACED, source="flightaware")},
        )
        chain = RouteChain([stale, paid], Plausibility())
        with caplog.at_level("INFO"):
            found = chain.route_for(plane("UAL1962", altitude_m=853.0))
        assert found is not None and found.source == "flightaware"
        assert "route ATL-ORD for UAL1962 from standing-data: passes" in caplog.text
        assert "not this aircraft's route" in caplog.text
        assert "route SFO-FUL for UAL1962 from flightaware" in caplog.text

    def test_nothing_anywhere_is_none(self):
        chain = RouteChain([Source("a", {}), Source("b", {})], Plausibility())
        assert chain.route_for(plane("SWA503")) is None

    def test_an_empty_chain_asks_nobody(self):
        assert RouteChain([], Plausibility()).route_for(plane("SWA503")) is None

    def test_anonymous_aircraft_are_not_looked_up(self):
        source = Source("a", {"SWA503": route("SWA503", AP_SMF, AP_SNA)})
        chain = RouteChain([source], Plausibility())
        assert chain.route_for(replace(plane("SWA503"), hex="~f00001")) is None
        assert source.asked == []

    def test_sources_see_the_whole_aircraft(self):
        # A registration-flying aircraft is for the sources to accept or decline.
        seen = []

        class Recorder:
            name = "r"

            def route_for(self, aircraft):
                seen.append((aircraft.flight, aircraft.registration, aircraft.observed_at))
                return None

        RouteChain([Recorder()], Plausibility()).route_for(plane("N222RD", registration="N222RD"))
        assert seen == [("N222RD", "N222RD", T0)]


class TestPaidSources:
    def test_paid_sources_can_be_left_out_and_asked_on_their_own(self):
        free = Source("adsb.im", {})
        paid = Source("flightaware", {"SWA503": route("SWA503", AP_SFO, AP_LAX)}, paid=True)
        chain = RouteChain([free, paid], Plausibility())
        assert chain.paid_names == ("flightaware",)
        assert chain.route_for(plane("SWA503"), paid=False) is None
        assert free.asked == ["SWA503"] and paid.asked == []
        found = chain.paid_route_for(plane("SWA503"))
        assert found is not None and found.codes == "SFO-LAX"
        assert free.asked == ["SWA503"] and paid.asked == ["SWA503"]

    def test_paid_last_needs_a_paid_source_behind_every_free_one(self):
        free, other = Source("adsb.im", {}), Source("standing-data", {})
        paid = Source("flightaware", {}, paid=True)
        assert RouteChain([free, other, paid], Plausibility()).paid_last
        assert RouteChain([paid], Plausibility()).paid_last
        assert not RouteChain([free, other], Plausibility()).paid_last
        assert not RouteChain([paid, free], Plausibility()).paid_last
        assert not RouteChain([free, paid, other], Plausibility()).paid_last

    def test_a_source_without_the_flag_is_free(self):
        class Bare:
            name = "b"

            def route_for(self, aircraft):
                return None

        assert RouteChain([Bare()], Plausibility()).paid_names == ()
