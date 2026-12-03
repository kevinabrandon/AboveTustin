import json
import os
from urllib.error import HTTPError

import pytest

from abovetustin.route import Airport, Route
from abovetustin.source import routes
from abovetustin.source.routes import RouteConfig, RouteLookup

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

    def __call__(self, url, timeout_s):
        self.calls.append(url)
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


SWA503_URL = "https://vrs-standing-data.adsb.lol/routes/SW/SWA503.json"


class TestLookup:
    def test_fills_in_the_url_and_parses(self):
        fetch = FakeFetch({SWA503_URL: DOCUMENT})
        lookup = RouteLookup(RouteConfig(), fetch)
        route = lookup.lookup("SWA503 ")
        assert route is not None and route.codes == "SMF-SNA"
        assert fetch.calls == [SWA503_URL]

    def test_answers_are_cached_until_they_expire(self):
        clock = [0.0]
        fetch = FakeFetch({SWA503_URL: DOCUMENT})
        lookup = RouteLookup(RouteConfig(cache_s=100.0), fetch, clock=lambda: clock[0])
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
        lookup = RouteLookup(RouteConfig(), fetch)
        assert lookup.lookup("SWA9999") is None
        assert lookup.lookup("SWA9999") is None
        assert fetch.calls == [url]

    @pytest.mark.parametrize("callsign", [None, "", "N805FA", "TEST", "1234", "SWA503X9"])
    def test_only_flight_numbers_are_looked_up(self, callsign):
        fetch = FakeFetch({})
        assert RouteLookup(RouteConfig(), fetch).lookup(callsign) is None
        assert fetch.calls == []

    @pytest.mark.parametrize("callsign", ["SWA503", "SKW5351", "EJA462", "BA2", "AAL1234A"])
    def test_flight_callsigns(self, callsign):
        assert routes.FLIGHT_CALLSIGN.match(callsign)

    def test_failure_is_logged_not_raised_and_not_cached(self, caplog):
        fetch = FakeFetch({SWA503_URL: OSError("boom")})
        lookup = RouteLookup(RouteConfig(), fetch)
        with caplog.at_level("WARNING"):
            assert lookup.lookup("SWA503") is None
            assert lookup.lookup("SWA503") is None
        assert len(fetch.calls) == 2
        assert "route lookup for SWA503 failed: boom" in caplog.text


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


@pytest.mark.skipif(
    not os.environ.get("ABOVETUSTIN_LIVE_ROUTES"),
    reason="set ABOVETUSTIN_LIVE_ROUTES=1 to hit adsb.lol",
)
def test_live_lookup():
    route = RouteLookup(RouteConfig()).lookup("SWA503")
    assert route is not None and len(route.airports) >= 2
