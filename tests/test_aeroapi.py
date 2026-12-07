import json
from datetime import UTC, datetime, timedelta

import pytest

from abovetustin.route import Airport
from abovetustin.source import aeroapi
from abovetustin.source.aeroapi import AeroApi, AeroApiConfig, AeroApiError

T = datetime(2026, 12, 3, 16, 30, tzinfo=UTC)


def flight(ident, off, on=None, origin="KFUL", dest="KLAX", **extra):
    def airport(icao):
        return {
            "code": icao,
            "code_icao": icao,
            "code_iata": icao[1:],
            "name": icao + " airport",
            "city": "Some City",
        }

    f = {
        "ident": ident,
        "fa_flight_id": ident + "-1",
        "actual_off": None if off is None else (T + timedelta(minutes=off)).isoformat(),
        "actual_on": None if on is None else (T + timedelta(minutes=on)).isoformat(),
        "origin": airport(origin),
        "destination": airport(dest),
        "position_only": False,
        "cancelled": False,
        "type": "General_Aviation",
    }
    f.update(extra)
    return f


class TestPickRoute:
    def test_the_airborne_flight_wins(self):
        doc = {
            "flights": [
                flight("N222RD", off=+120),  # tomorrow's, not left yet
                flight("N222RD", off=-40, dest="KSFO"),  # in the air now
                flight("N222RD", off=-300, on=-200, dest="KSAN"),  # this morning's, landed
            ]
        }
        route = aeroapi.pick_route(doc, T)
        assert route is not None
        assert route.codes == "FUL-SFO" and route.source == "flightaware"
        assert route.origin == Airport("KFUL", "FUL", "KFUL airport", "Some City", None, None)

    def test_slack_around_takeoff_and_landing(self):
        assert aeroapi.pick_route({"flights": [flight("X", off=+10)]}, T) is not None
        assert aeroapi.pick_route({"flights": [flight("X", off=-60, on=-10)]}, T) is not None
        assert aeroapi.pick_route({"flights": [flight("X", off=+20)]}, T) is None
        assert aeroapi.pick_route({"flights": [flight("X", off=-60, on=-20)]}, T) is None

    def test_estimated_times_stand_in(self):
        f = flight("X", off=None)
        f["estimated_off"] = (T - timedelta(minutes=30)).isoformat()
        f["estimated_on"] = (T + timedelta(minutes=30)).isoformat()
        assert aeroapi.pick_route({"flights": [f]}, T) is not None

    def test_cancelled_flights_are_skipped(self):
        assert aeroapi.pick_route({"flights": [flight("X", off=-30, cancelled=True)]}, T) is None

    def test_a_flight_without_a_plan_gives_half_a_route(self):
        # N81BV on 2026-12-07: off KSBP with no flight plan, destination blank.
        f = flight("N81BV", off=-12, position_only=True, aircraft_type=None)
        f["destination"] = {"code": None, "code_icao": None, "code_iata": None, "name": None}
        route = aeroapi.pick_route({"flights": [f]}, T)
        assert route is not None
        assert route.codes == "FUL-?" and route.destination_unknown
        assert route.origin.icao == "KFUL" and route.destination is None
        assert route.source == "flightaware"
        # Once it has landed FlightAware fills the destination in.
        landed = flight("N81BV", off=-40, on=-5, position_only=True)
        assert aeroapi.pick_route({"flights": [landed]}, T).codes == "FUL-LAX"

    def test_coordinate_strings_are_not_airports(self):
        f = flight("X", off=-30)
        f["origin"] = {"code": "L 33.75 -117.83", "code_icao": None, "name": None}
        assert aeroapi.pick_route({"flights": [f]}, T) is None
        f = dict(flight("X", off=-30), destination={"code": "L 34.1 -118.4", "code_icao": None})
        assert aeroapi.pick_route({"flights": [f]}, T).codes == "FUL-?"

    def test_empty(self):
        assert aeroapi.pick_route({}, T) is None
        assert aeroapi.pick_route({"flights": []}, T) is None


class FakeFetch:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def __call__(self, url, api_key, timeout_s):
        self.calls.append((url, api_key))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


ANSWER = {"flights": [flight("N222RD", off=-40)]}


class TestLookup:
    def test_route_for_an_aircraft_takes_its_callsign_registration_and_time(self):
        from abovetustin.aircraft import Aircraft

        aircraft = Aircraft(
            hex="a1b2c3",
            flight=None,
            registration="N222RD",
            aircraft_type="C182",
            lat_deg=33.75,
            lon_deg=-117.82,
            altitude_m=600.0,
            on_ground=False,
            ground_speed_m_per_s=60.0,
            track_deg=90.0,
            vertical_rate_m_per_s=0.0,
            squawk="1200",
            rssi_db=-9.0,
            seen_s=0.1,
            seen_pos_s=0.2,
            distance_m=1500.0,
            bearing_deg=10.0,
            elevation_deg=20.0,
            observed_at=T,
        )
        fetch = FakeFetch(ANSWER)
        api = AeroApi(AeroApiConfig(api_key="k"), fetch)
        route = api.route_for(aircraft)
        assert route is not None and route.codes == "FUL-LAX" and route.source == "flightaware"
        assert api.name == "flightaware"
        assert "flights/N222RD?ident_type=registration" in fetch.calls[0][0]

    def test_registration_and_designator_idents(self):
        fetch = FakeFetch(ANSWER)
        api = AeroApi(AeroApiConfig(api_key="k"), fetch)
        assert api.lookup(None, "N222RD", T).codes == "FUL-LAX"
        assert api.lookup("SKW553Y", "N87380", T) is not None
        assert api.lookup("n805fa", None, T) is not None
        urls = [u for u, _ in fetch.calls]
        assert (
            urls[0]
            == "https://aeroapi.flightaware.com/aeroapi/flights/N222RD?ident_type=registration&max_pages=1"
        )
        assert "flights/SKW553Y?ident_type=designator" in urls[1]
        assert "flights/N805FA?ident_type=registration" in urls[2]
        assert all(key == "k" for _, key in fetch.calls)

    def test_every_lookup_is_logged_with_its_answer(self, caplog):
        fetch = FakeFetch(ANSWER)
        api = AeroApi(AeroApiConfig(api_key="k", daily_limit=100), fetch)
        with caplog.at_level("INFO"):
            api.lookup("N222RD", None, T)
            api.lookup("N222RD", None, T)  # cached: no lookup, no line
            AeroApi(AeroApiConfig(api_key="k"), FakeFetch({"flights": []})).lookup("N1", None, T)
        lines = [r.getMessage() for r in caplog.records if "AeroAPI lookup" in r.getMessage()]
        n = len(ANSWER["flights"])
        assert lines == [
            f"AeroAPI lookup 1 of 100 today for N222RD: FUL-LAX ({n} flights returned)",
            "AeroAPI lookup 1 of 100 today for N1: no route (0 flights returned)",
        ]

    def test_nothing_to_ask_about(self):
        fetch = FakeFetch(ANSWER)
        api = AeroApi(AeroApiConfig(api_key="k"), fetch)
        assert api.lookup(None, None, T) is None
        assert api.lookup("~f00001", None, T) is None
        assert fetch.calls == []

    def test_cache(self):
        clock = [1_000_000.0]
        fetch = FakeFetch(ANSWER)
        api = AeroApi(AeroApiConfig(api_key="k", cache_s=100.0), fetch, clock=lambda: clock[0])
        api.lookup("N222RD", None, T)
        api.lookup(" n222rd ", None, T)
        assert len(fetch.calls) == 1
        clock[0] += 101
        api.lookup("N222RD", None, T)
        assert len(fetch.calls) == 2

    def test_daily_limit_and_reset(self, caplog):
        clock = [1_700_000_000.0]
        fetch = FakeFetch({"flights": []})
        api = AeroApi(AeroApiConfig(api_key="k", daily_limit=2), fetch, clock=lambda: clock[0])
        with caplog.at_level("WARNING"):
            for ident in ("N1", "N2", "N3", "N4"):
                api.lookup(ident, None, T)
        assert len(fetch.calls) == 2
        assert caplog.text.count("daily limit of 2 lookups reached") == 1
        clock[0] += 86_400
        api.lookup("N5", None, T)
        assert len(fetch.calls) == 3

    def test_rejected_key_stops_the_day(self, caplog):
        fetch = FakeFetch(AeroApiError(401, "Invalid API key"))
        api = AeroApi(AeroApiConfig(api_key="bad"), fetch)
        with caplog.at_level("ERROR"):
            assert api.lookup("N1", None, T) is None
            assert api.lookup("N2", None, T) is None
        assert len(fetch.calls) == 1
        assert "rejected the key" in caplog.text

    def test_other_failures_are_warnings_and_not_cached(self, caplog):
        fetch = FakeFetch(AeroApiError(429, "Too many requests"))
        api = AeroApi(AeroApiConfig(api_key="k"), fetch)
        with caplog.at_level("WARNING"):
            assert api.lookup("N1", None, T) is None
            assert api.lookup("N1", None, T) is None
        assert len(fetch.calls) == 2
        assert "HTTP 429" in caplog.text

    def test_usage_asks_for_this_month(self):
        fetch = FakeFetch({"total_calls": 12, "total_cost": 0.06})
        api = AeroApi(AeroApiConfig(api_key="k"), fetch, clock=lambda: T.timestamp())
        assert api.usage()["total_calls"] == 12
        assert (
            fetch.calls[0][0]
            == "https://aeroapi.flightaware.com/aeroapi/account/usage?start=2026-12-01"
        )


def test_fetch_json_turns_http_errors_into_aeroapi_errors(monkeypatch):
    import io
    from urllib.error import HTTPError

    def urlopen(request, timeout):
        assert request.get_header("X-apikey") == "k"
        body = io.BytesIO(
            json.dumps(
                {"title": "Unauthorized", "detail": "Invalid API key", "status": 401}
            ).encode()
        )
        raise HTTPError(request.full_url, 401, "Unauthorized", {}, body)

    monkeypatch.setattr(aeroapi, "urlopen", urlopen)
    with pytest.raises(AeroApiError, match="HTTP 401: Invalid API key") as exc:
        aeroapi.fetch_json("https://x/flights/N1", "k", 1.0)
    assert exc.value.status == 401
