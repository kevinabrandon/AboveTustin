import json
import os
from datetime import UTC, datetime
from urllib.error import HTTPError

import pytest

from abovetustin.aircraft import Aircraft
from abovetustin.route import Airport, Route
from abovetustin.source import routes
from abovetustin.source.routes import RouteApiSource, RouteConfig, StandingDataSource

T0 = datetime(2026, 12, 4, 19, 46, tzinfo=UTC)


def airport(icao: str, lat_deg: float, lon_deg: float) -> Airport:
    return Airport(icao, icao[1:], icao, "", lat_deg, lon_deg)


# Southern California's airports, and a receiver in Tustin.
TUSTIN = (33.7458, -117.8261)
AP_LAX = airport("KLAX", 33.9425, -118.408)
AP_SNA = airport("KSNA", 33.6757, -117.868)
AP_SFO = airport("KSFO", 37.6189, -122.375)
AP_SMF = airport("KSMF", 38.6954, -121.591)
AP_SAN = airport("KSAN", 32.7336, -117.19)
AP_PHX = airport("KPHX", 33.4343, -112.012)
AP_LAS = airport("KLAS", 36.08, -115.152)
AP_ATL = airport("KATL", 33.6367, -84.4281)
AP_ORD = airport("KORD", 41.9786, -87.9048)

SMF = {
    "name": "Sacramento International Airport",
    "icao": "KSMF",
    "iata": "SMF",
    "location": "Sacramento",
    "countryiso2": "US",
    "lat": 38.6954,
    "lon": -121.591003,
    "alt_feet": 27.0,
    "alt_meters": 8.23,
}
SNA = {
    "name": "John Wayne Airport-Orange County Airport",
    "icao": "KSNA",
    "iata": "SNA",
    "location": "Santa Ana",
    "countryiso2": "US",
    "lat": 33.675701,
    "lon": -117.868004,
    "alt_feet": 56.0,
    "alt_meters": 17.07,
}
# The shape adsb.lol serves, which is also what tar1090's route API returns.
DOCUMENT = {
    "callsign": "SWA503",
    "number": "503",
    "airline_code": "SWA",
    "airport_codes": "KSMF-KSNA",
    "_airport_codes_iata": "SMF-SNA",
    "_airports": [SMF, SNA],
    "plausible": True,
}


def plane(callsign: str | None, position: tuple[float, float] = TUSTIN) -> Aircraft:
    return Aircraft(
        hex="a1b2c3",
        flight=callsign,
        registration="N8325D",
        aircraft_type="B737",
        lat_deg=position[0],
        lon_deg=position[1],
        altitude_m=3000.0,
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


class TestParse:
    def test_two_airports(self):
        route = routes.parse(DOCUMENT)
        assert route == Route(
            "SWA503",
            (
                Airport("KSMF", "SMF", SMF["name"], "Sacramento", 38.6954, -121.591003),
                Airport("KSNA", "SNA", SNA["name"], "Santa Ana", 33.675701, -117.868004),
            ),
            source="standing-data",
        )
        assert route.origin.code == "SMF" and route.destination.code == "SNA"
        assert route.codes == "SMF-SNA"
        assert routes.parse(DOCUMENT, "adsb.im").source == "adsb.im"

    def test_airport_without_iata_falls_back_to_icao(self):
        field = dict(SNA, iata="", icao="L52")
        route = routes.parse({"callsign": "X", "_airports": [SMF, field]})
        assert route is not None
        assert route.destination.iata is None and route.destination.code == "L52"
        assert route.codes == "SMF-L52"

    @pytest.mark.parametrize("document", [{}, {"_airports": []}, {"_airports": None}])
    def test_no_airports_is_no_route(self, document):
        assert routes.parse(document) is None

    def test_malformed_airport_is_no_route(self):
        assert routes.parse({"_airports": [{"icao": "KSMF"}]}) is None


class TestAirport:
    def test_is_called_either_code_any_case(self):
        sna = routes.parse(DOCUMENT).destination
        assert sna.is_called("SNA") and sna.is_called("ksna") and not sna.is_called("LAX")


class FakeFetch:
    def __init__(self, answers):
        self.answers = dict(answers)
        self.calls = []
        self.bodies = []

    def __call__(self, url, timeout_s, body=None):
        self.calls.append(url)
        self.bodies.append(body)
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


SWA503_URL = "https://vrs-standing-data.adsb.lol/routes/SW/SWA503.json"
ROUTESET_URL = "http://adsb.im/api/0/routeset"


class TestStandingData:
    def test_fills_in_the_url_and_parses(self):
        fetch = FakeFetch({SWA503_URL: DOCUMENT})
        route = StandingDataSource(RouteConfig(), fetch).route_for(plane("SWA503 "))
        assert route is not None and route.codes == "SMF-SNA"
        assert route.source == "standing-data" == StandingDataSource.name
        assert fetch.calls == [SWA503_URL] and fetch.bodies == [None]

    def test_answers_are_cached_until_they_expire(self):
        clock = [0.0]
        fetch = FakeFetch({SWA503_URL: DOCUMENT})
        source = StandingDataSource(RouteConfig(cache_s=100.0), fetch, clock=lambda: clock[0])
        source.route_for(plane("SWA503"))
        clock[0] = 99.0
        source.route_for(plane("SWA503"))
        assert len(fetch.calls) == 1
        clock[0] = 100.0
        source.route_for(plane("SWA503"))
        assert len(fetch.calls) == 2

    def test_unknown_callsign_is_cached_too(self):
        url = "https://vrs-standing-data.adsb.lol/routes/SW/SWA9999.json"
        fetch = FakeFetch({url: None})
        source = StandingDataSource(RouteConfig(), fetch)
        assert source.route_for(plane("SWA9999")) is None
        assert source.route_for(plane("SWA9999")) is None
        assert fetch.calls == [url]

    @pytest.mark.parametrize("callsign", [None, "", "N805FA", "TEST", "1234", "SWA503X9"])
    def test_only_flight_numbers_are_looked_up(self, callsign):
        fetch = FakeFetch({})
        assert StandingDataSource(RouteConfig(), fetch).route_for(plane(callsign)) is None
        assert fetch.calls == []

    @pytest.mark.parametrize("callsign", ["SWA503", "SKW5351", "EJA462", "BA2", "AAL1234A"])
    def test_flight_callsigns(self, callsign):
        assert routes.FLIGHT_CALLSIGN.match(callsign)

    def test_failure_is_logged_not_raised_and_not_cached(self, caplog):
        fetch = FakeFetch({SWA503_URL: OSError("boom")})
        source = StandingDataSource(RouteConfig(), fetch)
        with caplog.at_level("WARNING"):
            assert source.route_for(plane("SWA503")) is None
            assert source.route_for(plane("SWA503")) is None
        assert len(fetch.calls) == 2
        assert "standing-data lookup for SWA503 failed: boom" in caplog.text


class TestRouteApi:
    def test_posts_the_callsign_with_the_rounded_position(self):
        fetch = FakeFetch({ROUTESET_URL: [DOCUMENT]})
        route = RouteApiSource(RouteConfig(), fetch).route_for(plane("SWA503"))
        assert route is not None and route.codes == "SMF-SNA"
        assert route.source == "adsb.im" == RouteApiSource.name
        assert fetch.calls == [ROUTESET_URL]
        assert fetch.bodies == [{"planes": [{"callsign": "SWA503", "lat": 33.75, "lng": -117.83}]}]

    def test_without_a_position_sends_the_callsign_alone(self):
        fetch = FakeFetch({ROUTESET_URL: [DOCUMENT]})
        assert RouteApiSource(RouteConfig(), fetch).lookup("SWA503") is not None
        assert fetch.bodies == [{"planes": [{"callsign": "SWA503"}]}]

    @pytest.mark.parametrize("answer", [[], [None], [{}], {"detail": "nope"}, None])
    def test_nothing_from_the_api_is_no_route(self, answer):
        fetch = FakeFetch({ROUTESET_URL: answer})
        assert RouteApiSource(RouteConfig(), fetch).route_for(plane("SWA503")) is None

    def test_failure_is_logged_not_raised(self, caplog):
        fetch = FakeFetch({ROUTESET_URL: OSError("down")})
        with caplog.at_level("WARNING"):
            assert RouteApiSource(RouteConfig(), fetch).route_for(plane("SWA503")) is None
        assert "adsb.im lookup for SWA503 failed: down" in caplog.text

    def test_the_apis_own_doubt_is_no_route_and_is_remembered(self, caplog):
        fetch = FakeFetch({ROUTESET_URL: [dict(DOCUMENT, plausible=False)]})
        source = RouteApiSource(RouteConfig(), fetch)
        with caplog.at_level("INFO"):
            assert source.route_for(plane("SWA503")) is None
        assert "route SMF-SNA for SWA503: the route API itself doubts it" in caplog.text
        assert source.route_for(plane("SWA503")) is None
        assert len(fetch.calls) == 1

    def test_user_agent_names_the_contact(self):
        assert routes.user_agent("https://example.org/me") == (
            f"abovetustin/{routes.__version__} (+https://example.org/me)"
        )
        assert routes.user_agent("") == f"abovetustin/{routes.__version__}"


class TestGeometry:
    def off_km(self, *airports):
        return Route("X", airports).off_route_m(TUSTIN, 150_000.0) / 1000

    def test_on_the_leg(self):
        assert self.off_km(AP_SMF, AP_SNA) < 10  # inbound over Tustin, just short of SNA
        assert self.off_km(AP_SAN, AP_SFO) < 30  # overflying

    def test_near_an_end_counts_as_on_the_leg(self):
        assert self.off_km(AP_SNA, AP_SFO) < 10  # Tustin is 9 km from SNA, slightly behind it
        assert self.off_km(AP_SNA, AP_SNA) < 10  # a local flight is a point

    def test_far_off_the_line(self):
        assert 200 < self.off_km(AP_PHX, AP_SFO) < 250  # flies up the Central Valley
        assert 300 < self.off_km(AP_LAS, AP_SFO) < 350
        assert self.off_km(AP_ATL, AP_ORD) > 2000

    def test_past_the_end_is_measured_as_overshoot(self):
        # Along the equator: a leg from 0° to 10° east, an aircraft at 12° east.
        route = Route("X", (airport("AAAA", 0.0, 0.0), airport("BBBB", 0.0, 10.0)))
        assert route.off_route_m((0.0, 12.0), 300_000.0) < 1  # within the slack
        assert route.off_route_m((0.0, 12.0), 0.0) == pytest.approx(222_390, rel=1e-3)
        assert route.off_route_m((0.0, -2.0), 0.0) == pytest.approx(222_390, rel=1e-3)

    def test_multi_leg_takes_the_nearest(self):
        assert self.off_km(AP_ATL, AP_ORD, AP_SNA) < 10

    def test_leg_at_picks_the_leg_being_flown(self):
        route = Route("UAL1195", (AP_ATL, AP_ORD, AP_LAX, AP_SFO))
        leg = route.leg_at((36.0, -121.3))  # the Big Sur coast, between LAX and SFO
        assert leg.codes == "LAX-SFO" and leg.callsign == "UAL1195"
        # Tustin is 50 km short of LAX on the inbound leg, so that leg is nearer.
        assert route.leg_at(TUSTIN).codes == "ORD-LAX"
        assert route.leg_at((41.0, -87.0)).codes == "ATL-ORD"  # over Illinois
        assert route.leg_at((36.0, -100.0)).codes == "ORD-LAX"  # over Oklahoma
        two = Route("X", (AP_SMF, AP_SNA))
        assert two.leg_at(TUSTIN) is two
        one = Route("X", (AP_SNA,))
        assert one.leg_at(TUSTIN) is one

    def test_past_end(self):
        # Along the equator: a leg from 0° to 10° east, 1° being 111 km.
        route = Route("X", (airport("AAAA", 0.0, 0.0), airport("BBBB", 0.0, 10.0)))
        assert route.past_end_m((0.0, 5.0)) == 0.0
        assert route.past_end_m((2.0, 5.0)) == 0.0  # sideways is not past the end
        assert route.past_end_m((0.0, 12.0)) == pytest.approx(222_390, rel=1e-3)
        assert route.past_end_m((1.0, -2.0)) == pytest.approx(222_390, rel=1e-2)
        # A multi-stop route measures against the leg it is nearest to.
        assert Route("X", (AP_ATL, AP_ORD, AP_SNA)).past_end_m(TUSTIN) < 10_000
        assert Route("X", (AP_SNA,)).past_end_m(TUSTIN) == 0.0
        assert Route("X", (AP_SNA, AP_SNA)).past_end_m(TUSTIN) == 0.0

    def test_nearest_airport(self):
        route = Route("X", (AP_SAN, AP_SNA, AP_SFO))
        assert route.nearest_airport_m(TUSTIN) == pytest.approx(9_000, abs=1_500)
        assert Route("X", (AP_SAN,)).nearest_airport_m(TUSTIN) == pytest.approx(127_000, rel=0.03)

    def test_destination_unknown(self):
        # A flight in the air with no plan: FlightAware knows where it left.
        half = Route("N81BV", (AP_SNA,), source="flightaware", destination_unknown=True)
        assert half.codes == "SNA-?"
        assert half.origin is AP_SNA and half.destination is None
        assert half.legs == ()
        # It may be anywhere past the airport it left, so it is not measured.
        assert half.off_route_m((40.0, -100.0), 150_000.0) == 0.0
        assert half.past_end_m((40.0, -100.0)) == 0.0
        assert half.leg_at(TUSTIN) is half
        # A multi-stop route still reduces to the leg between two known airports.
        more = Route("X", (AP_ATL, AP_ORD, AP_LAX), destination_unknown=True)
        assert more.codes == "ATL-ORD-LAX-?"
        assert more.leg_at(TUSTIN).codes == "ORD-LAX"
        assert Route("X", (AP_SMF, AP_SNA)).destination is AP_SNA

    def test_airports_without_coordinates_are_not_measured(self):
        # FlightAware names airports without placing them.
        unplaced = Airport("KFUL", "FUL", "Fullerton", "", None, None)
        route = Route("X", (unplaced, Airport("KSFO", "SFO", "", "", None, None)))
        assert route.past_end_m(TUSTIN) == 0.0
        assert route.nearest_airport_m(TUSTIN) is None
        mixed = Route("X", (unplaced, AP_SNA))
        assert mixed.past_end_m(TUSTIN) == 0.0
        assert mixed.nearest_airport_m(TUSTIN) == pytest.approx(9_000, abs=1_500)


class TestFetchJson:
    def test_404_is_none(self, monkeypatch):
        def urlopen(request, timeout):
            raise HTTPError(request.full_url, 404, "Not Found", None, None)

        monkeypatch.setattr(routes, "urlopen", urlopen)
        assert routes.fetch_json(SWA503_URL, 1.0) is None

    def test_other_errors_raise(self, monkeypatch):
        def urlopen(request, timeout):
            raise HTTPError(request.full_url, 503, "Unavailable", None, None)

        monkeypatch.setattr(routes, "urlopen", urlopen)
        with pytest.raises(HTTPError):
            routes.fetch_json(SWA503_URL, 1.0)

    def test_sends_a_user_agent_and_decodes(self, monkeypatch):
        import io

        seen = {}

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def urlopen(request, timeout):
            seen["ua"] = request.get_header("User-agent")
            seen["timeout"] = timeout
            return Response(json.dumps(DOCUMENT).encode())

        monkeypatch.setattr(routes, "urlopen", urlopen)
        assert routes.fetch_json(SWA503_URL, 2.5) == DOCUMENT
        assert seen["ua"].startswith("abovetustin/") and seen["timeout"] == 2.5

    def test_posts_a_body_as_json_with_the_contact(self, monkeypatch):
        import io

        seen = {}

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def urlopen(request, timeout):
            seen["method"] = request.get_method()
            seen["type"] = request.get_header("Content-type")
            seen["ua"] = request.get_header("User-agent")
            seen["body"] = json.loads(request.data)
            return Response(json.dumps([DOCUMENT]).encode())

        monkeypatch.setattr(routes, "urlopen", urlopen)
        body = {"planes": [{"callsign": "SWA503"}]}
        answer = routes.fetch_json(ROUTESET_URL, 2.5, body, routes.user_agent("https://x.y/z"))
        assert answer == [DOCUMENT]
        assert seen["method"] == "POST" and seen["body"] == body
        assert seen["type"] == "application/json; charset=utf-8"
        assert seen["ua"].endswith("(+https://x.y/z)")


@pytest.mark.skipif(
    not os.environ.get("ABOVETUSTIN_LIVE_ROUTES"),
    reason="set ABOVETUSTIN_LIVE_ROUTES=1 to hit adsb.im and adsb.lol",
)
def test_live_lookup():
    for source in (RouteApiSource(RouteConfig()), StandingDataSource(RouteConfig())):
        route = source.lookup("SWA503")
        assert route is not None and len(route.airports) >= 2
