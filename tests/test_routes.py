import json
import os
from urllib.error import HTTPError

import pytest

from abovetustin.route import Airport, Route
from abovetustin.source import routes
from abovetustin.source.routes import RouteConfig, RouteLookup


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
AP_SEA = airport("KSEA", 47.449, -122.309)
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


class TestLookup:
    def test_fills_in_the_url_and_parses(self):
        fetch = FakeFetch({SWA503_URL: DOCUMENT})
        lookup = RouteLookup(RouteConfig(routeset_url=""), fetch)
        route = lookup.lookup("SWA503 ")
        assert route is not None and route.codes == "SMF-SNA"
        assert fetch.calls == [SWA503_URL]

    def test_answers_are_cached_until_they_expire(self):
        clock = [0.0]
        fetch = FakeFetch({SWA503_URL: DOCUMENT})
        config = RouteConfig(routeset_url="", cache_s=100.0)
        lookup = RouteLookup(config, fetch, clock=lambda: clock[0])
        lookup.lookup("SWA503")
        clock[0] = 99.0
        lookup.lookup("SWA503")
        assert len(fetch.calls) == 1
        clock[0] = 100.0
        lookup.lookup("SWA503")
        assert len(fetch.calls) == 2

    def test_unknown_callsign_is_cached_too(self):
        url = "https://vrs-standing-data.adsb.lol/routes/SW/SWA9999.json"
        fetch = FakeFetch({url: None})
        lookup = RouteLookup(RouteConfig(routeset_url=""), fetch)
        assert lookup.lookup("SWA9999") is None
        assert lookup.lookup("SWA9999") is None
        assert fetch.calls == [url]

    @pytest.mark.parametrize("callsign", [None, "", "N805FA", "TEST", "1234", "SWA503X9"])
    def test_only_flight_numbers_are_looked_up(self, callsign):
        fetch = FakeFetch({})
        assert RouteLookup(RouteConfig(routeset_url=""), fetch).lookup(callsign) is None
        assert fetch.calls == []

    @pytest.mark.parametrize("callsign", ["SWA503", "SKW5351", "EJA462", "BA2", "AAL1234A"])
    def test_flight_callsigns(self, callsign):
        assert routes.FLIGHT_CALLSIGN.match(callsign)

    def test_failure_is_logged_not_raised_and_not_cached(self, caplog):
        fetch = FakeFetch({SWA503_URL: OSError("boom")})
        lookup = RouteLookup(RouteConfig(routeset_url=""), fetch)
        with caplog.at_level("WARNING"):
            assert lookup.lookup("SWA503") is None
            assert lookup.lookup("SWA503") is None
        assert len(fetch.calls) == 2
        assert "route lookup for SWA503 failed: boom" in caplog.text


ROUTESET_URL = "http://adsb.im/api/0/routeset"


class TestRouteApi:
    def test_asked_first_with_the_rounded_position(self):
        fetch = FakeFetch({ROUTESET_URL: [DOCUMENT]})
        lookup = RouteLookup(RouteConfig(), fetch)
        route = lookup.lookup("SWA503", TUSTIN)
        assert route is not None and route.codes == "SMF-SNA"
        assert route.source == "adsb.im"
        assert fetch.calls == [ROUTESET_URL]
        assert fetch.bodies == [{"planes": [{"callsign": "SWA503", "lat": 33.75, "lng": -117.83}]}]

    def test_without_a_position_sends_the_callsign_alone(self):
        fetch = FakeFetch({ROUTESET_URL: [DOCUMENT]})
        assert RouteLookup(RouteConfig(), fetch).lookup("SWA503") is not None
        assert fetch.bodies == [{"planes": [{"callsign": "SWA503"}]}]

    @pytest.mark.parametrize("answer", [[], [None], [{}], {"detail": "nope"}, None])
    def test_nothing_from_the_api_falls_back_to_the_standing_data(self, answer):
        fetch = FakeFetch({ROUTESET_URL: answer, SWA503_URL: DOCUMENT})
        route = RouteLookup(RouteConfig(), fetch).lookup("SWA503", TUSTIN)
        assert route is not None and route.codes == "SMF-SNA"
        assert route.source == "standing-data"
        assert fetch.calls == [ROUTESET_URL, SWA503_URL]

    def test_api_failure_is_logged_and_falls_back(self, caplog):
        fetch = FakeFetch({ROUTESET_URL: OSError("down"), SWA503_URL: DOCUMENT})
        with caplog.at_level("WARNING"):
            route = RouteLookup(RouteConfig(), fetch).lookup("SWA503", TUSTIN)
        assert route is not None and route.codes == "SMF-SNA"
        assert "route API lookup for SWA503 failed: down" in caplog.text

    def test_the_apis_own_doubt_is_final(self, caplog):
        doubted = dict(DOCUMENT, plausible=False)
        fetch = FakeFetch({ROUTESET_URL: [doubted], SWA503_URL: DOCUMENT})
        lookup = RouteLookup(RouteConfig(), fetch)
        with caplog.at_level("INFO"):
            assert lookup.lookup("SWA503", TUSTIN) is None
        assert "route SMF-SNA for SWA503: the route API itself doubts it" in caplog.text
        assert fetch.calls == [ROUTESET_URL]  # no second opinion from the standing data
        assert lookup.lookup("SWA503", TUSTIN) is None
        assert len(fetch.calls) == 1  # and the answer is remembered

    def test_user_agent_names_the_contact(self):
        assert routes.user_agent("https://example.org/me") == (
            f"abovetustin/{routes.__version__} (+https://example.org/me)"
        )
        assert routes.user_agent("") == f"abovetustin/{routes.__version__}"


class TestPlausibility:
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

    def test_airports_without_coordinates(self):
        unknown = Airport("KFUL", "FUL", "Fullerton Municipal", "", None, None)
        # A route the geometry cannot judge is taken at its word.
        assert Route("X", (unknown, AP_LAX)).off_route_m(TUSTIN, 0.0) == 0.0
        assert Route("X", (unknown,)).off_route_m(TUSTIN, 0.0) == 0.0
        # Only the measurable legs of a multi-stop route take part.
        three = Route("X", (unknown, AP_LAX, AP_SFO))
        assert three.off_route_m(TUSTIN, 150_000.0) / 1000 < 30  # the LAX-SFO leg
        assert three.leg_at(TUSTIN).codes == "LAX-SFO"
        assert Route("X", (unknown, unknown, unknown)).leg_at(TUSTIN).codes == "FUL-FUL-FUL"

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

    def test_lookup_rejects_an_implausible_route(self, caplog):
        doc = {
            "callsign": "UAL1577",
            "_airports": [
                {"icao": a.icao, "iata": a.iata, "name": a.name, "lat": a.lat_deg, "lon": a.lon_deg}
                for a in (AP_ATL, AP_ORD)
            ],
        }
        url = "https://vrs-standing-data.adsb.lol/routes/UA/UAL1577.json"
        lookup = RouteLookup(RouteConfig(routeset_url=""), FakeFetch({url: doc}))
        with caplog.at_level("INFO"):
            assert lookup.lookup("UAL1577", TUSTIN) is None
        assert "not this aircraft's route" in caplog.text
        assert lookup.lookup("UAL1577") is not None  # no position, no check
        assert lookup.lookup("UAL1577", (41.0, -87.0)) is not None  # over Illinois

    def test_limit_grows_with_the_leg(self):
        lookup = RouteLookup(RouteConfig(max_off_route_m=150_000.0), FakeFetch({}))
        assert lookup.limit_m(Route("X", (AP_SNA, AP_SFO))) == 150_000.0
        assert lookup.limit_m(Route("X", (AP_ATL, AP_ORD))) == 150_000.0
        assert lookup.limit_m(Route("X", (AP_LAX, AP_SEA))) == pytest.approx(
            0.15 * 1_537_000, rel=0.02
        )
        assert lookup.limit_m(Route("X", (AP_SNA, AP_SNA))) == 150_000.0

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

    def test_lookup_rejects_a_reused_number_behind_the_departure_end(self, caplog):
        # The real case: an A320 called UAL1962 on approach to a regional airport,
        # while the standing data still had UAL1962 as a 3,700 km leg out of a hub
        # 230 km away. It was 190 km off that leg, within the 15 % such a leg is
        # allowed, but 130 km behind the departure end. Along the equator: leg 0° to
        # 33° east, aircraft 1.7° north and 1.2° west of the start.
        doc = {
            "callsign": "UAL1962",
            "_airports": [
                {"icao": "AAAA", "iata": "AAA", "name": "", "lat": 0.0, "lon": 0.0},
                {"icao": "BBBB", "iata": "BBB", "name": "", "lat": 0.0, "lon": 33.0},
            ],
        }
        url = "https://vrs-standing-data.adsb.lol/routes/UA/UAL1962.json"
        lookup = RouteLookup(RouteConfig(routeset_url=""), FakeFetch({url: doc}))
        with caplog.at_level("INFO"):
            assert lookup.lookup("UAL1962", (1.7, -1.2)) is None
        assert "is 133 km beyond the ends of the leg" in caplog.text
        assert lookup.lookup("UAL1962", (1.7, 16.0)) is not None  # mid-leg, 189 km off is fine
        assert lookup.lookup("UAL1962", (0.5, -0.8)) is not None  # 89 km behind: departing

    def test_lookup_rejects_a_route_the_aircraft_is_too_low_for(self, caplog):
        doc = {
            "callsign": "SKW3456",
            "_airports": [
                {"icao": a.icao, "iata": a.iata, "name": a.name, "lat": a.lat_deg, "lon": a.lon_deg}
                for a in (AP_SAN, AP_SFO)
            ],
        }
        url = "https://vrs-standing-data.adsb.lol/routes/SK/SKW3456.json"
        lookup = RouteLookup(RouteConfig(routeset_url=""), FakeFetch({url: doc}))
        # SAN-SFO passes over Tustin, 127 km from SAN: fine at cruise, not at 2,800 ft.
        assert lookup.lookup("SKW3456", TUSTIN, 10_668.0) is not None
        assert lookup.lookup("SKW3456", TUSTIN) is not None  # altitude unknown: no check
        with caplog.at_level("INFO"):
            assert lookup.lookup("SKW3456", TUSTIN, 853.0) is None
        assert "landing or departing" in caplog.text and "127 km away" in caplog.text
        # 2,800 ft over Tustin on a route that uses SNA, 9 km away, is just landing.
        doc["_airports"][0] = SNA
        lookup = RouteLookup(RouteConfig(routeset_url=""), FakeFetch({url: doc}))
        assert lookup.lookup("SKW3456", TUSTIN, 853.0) is not None

    def test_nearest_airport(self):
        route = Route("X", (AP_SAN, AP_SNA, AP_SFO))
        assert route.nearest_airport_m(TUSTIN) == pytest.approx(9_000, abs=1_500)
        assert Route("X", (AP_SAN,)).nearest_airport_m(TUSTIN) == pytest.approx(127_000, rel=0.03)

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
    route = RouteLookup(RouteConfig()).lookup("SWA503")
    assert route is not None and len(route.airports) >= 2
