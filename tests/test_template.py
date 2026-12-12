from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from abovetustin.aircraft import Aircraft
from abovetustin.post import template
from abovetustin.post.template import PostConfig, Rule, skip_rules_need_route
from abovetustin.route import Airport, Route
from abovetustin.tracker import Sighting

PACIFIC = ZoneInfo("America/Los_Angeles")
# 2026-01-02 is a Friday; 04:02:31 UTC is 20:02:31 the previous evening in LA.
T0 = datetime(2026, 1, 2, 4, 2, 31, tzinfo=UTC)

CLOSEST = Aircraft(
    hex="a1b2c3",
    flight="SKW4530",
    registration="N456SW",
    aircraft_type="CRJ2",
    lat_deg=33.75,
    lon_deg=-117.82,
    altitude_m=487.68,  # 1,600 ft
    on_ground=False,
    ground_speed_m_per_s=59.14,  # 132 mph
    track_deg=225.0,
    vertical_rate_m_per_s=-5.08,  # -1,000 ft/min
    squawk="2200",
    rssi_db=-8.1,
    seen_s=0.1,
    seen_pos_s=0.2,
    distance_m=321.87,  # 0.2 mi
    bearing_deg=190.4,
    elevation_deg=59.7,
    observed_at=T0,
)
SIGHTING = Sighting(CLOSEST, T0 - timedelta(seconds=12), T0 + timedelta(seconds=9), samples=22)
ROUTE = Route(
    "SKW4530",
    (
        Airport("KSMF", "SMF", "Sacramento International Airport", "Sacramento", 38.7, -121.6),
        Airport("KSNA", "SNA", "John Wayne Airport", "Santa Ana", 33.7, -117.9),
    ),
)
ROUTED = replace(SIGHTING, route=ROUTE)

V1_TEMPLATE = (
    "#${flight} : ${dist_mi} mi away @ ${alt_ft} ft and ${el}° frm hrzn, "
    "heading ${heading} @ ${speed_mph}mi/h ${time}."
)


class TestVariables:
    def test_v1_post_reproduced(self):
        text = template.compose(SIGHTING, PostConfig(V1_TEMPLATE, tz=PACIFIC), 300)
        assert text == (
            "#SKW4530 : 0.2 mi away @ 1600 ft and 59.7° frm hrzn, heading SW @ 132mi/h 20:02:31."
        )

    def test_database_variables(self):
        a = replace(
            CLOSEST,
            description="AIRBUS HELICOPTERS EC-135/635",
            owner="REACH AIR MEDICAL SERVICES LLC",
            year=2016,
            category="A7",
        )
        v = template.variables(replace(SIGHTING, closest=a), PACIFIC)
        assert v["desc"] == "Airbus Helicopters EC-135/635"
        assert v["desc_raw"] == "AIRBUS HELICOPTERS EC-135/635"
        assert v["owner"] == "Reach Air Medical Services"
        assert v["owner_raw"] == "REACH AIR MEDICAL SERVICES LLC"
        assert (v["year"], v["category"]) == ("2016", "helicopter")
        bare = template.variables(SIGHTING, PACIFIC)
        keys = ("desc_raw", "owner", "owner_raw", "year", "category", "airline")
        assert {bare[k] for k in keys} == {"?"}
        assert bare["desc"] == "CRJ2"  # no long name: the type designator stands in

    def test_desc_falls_back_to_the_type_then_unknown(self):
        no_type = replace(SIGHTING, closest=replace(CLOSEST, aircraft_type=None))
        assert template.variables(no_type, PACIFIC)["desc"] == "?"
        assert template.variables(no_type, PACIFIC)["type"] == "?"

    @pytest.mark.parametrize(
        ("word", "code"),
        [("helicopter", "A7"), ("Helicopter", "A7"), ("a7", "A7"), ("heavy", "A5"), ("boat", None)],
    )
    def test_category_code(self, word, code):
        assert template.category_code(word) == code

    def test_operator_prefers_the_airline_to_the_owner(self):
        leased = replace(CLOSEST, owner="UMB BANK NA TRUSTEE")
        v = template.variables(replace(SIGHTING, closest=leased), PACIFIC)
        assert (v["airline"], v["operator"], v["owner"]) == (
            "?",
            "UMB Bank NA Trustee",
            "UMB Bank NA Trustee",
        )
        flown = replace(SIGHTING, closest=leased, operator="Southwest Airlines")
        v = template.variables(flown, PACIFIC)
        assert (v["airline"], v["operator"], v["owner"]) == (
            "Southwest Airlines",
            "Southwest Airlines",
            "UMB Bank NA Trustee",
        )

    @pytest.mark.parametrize(
        ("code", "name"),
        [
            ("A1", "light"),
            ("a5", "heavy"),
            ("A7", "helicopter"),
            ("A0", "?"),
            ("", "?"),
            (None, "?"),
        ],
    )
    def test_category_names(self, code, name):
        assert template.category_name(code) == name

    def test_route_variables(self):
        v = template.variables(ROUTED, PACIFIC)
        assert (v["route"], v["origin"], v["dest"]) == ("SMF-SNA", "SMF", "SNA")
        assert (v["origin_icao"], v["dest_icao"]) == ("KSMF", "KSNA")
        assert (v["origin_city"], v["dest_city"]) == ("Sacramento", "Santa Ana")
        unknown = template.variables(SIGHTING, PACIFIC)
        assert {unknown[k] for k in ("route", "origin", "dest", "dest_city")} == {"?"}
        assert v["route_source"] == "?"  # the fixture's route records no source
        paid = replace(SIGHTING, route=replace(ROUTE, source="flightaware"))
        assert template.variables(paid, PACIFIC)["route_source"] == "flightaware"
        assert unknown["route_source"] == "?"

    def test_half_a_route_reads_origin_dash_question_mark(self):
        half = Route("N81BV", (ROUTE.origin,), source="flightaware", destination_unknown=True)
        v = template.variables(replace(SIGHTING, route=half), PACIFIC)
        assert (v["route"], v["route_full"]) == ("SMF-?", "SMF-?")
        assert (v["origin"], v["origin_icao"], v["origin_city"]) == ("SMF", "KSMF", "Sacramento")
        assert (v["dest"], v["dest_icao"], v["dest_city"]) == ("?", "?", "?")
        assert v["route_source"] == "flightaware"

    def test_multi_stop_route_shows_the_leg_in_progress(self):
        # SKW4530 is over Tustin at 33.75, -117.82: between LAX and SNA, not on the first leg.
        sfo = Airport("KSFO", "SFO", "San Francisco International", "San Francisco", 37.62, -122.38)
        lax = Airport("KLAX", "LAX", "Los Angeles International", "Los Angeles", 33.94, -118.41)
        sna = ROUTE.destination
        three = replace(SIGHTING, route=Route("SKW4530", (sfo, lax, sna)))
        v = template.variables(three, PACIFIC)
        assert v["route"] == "LAX-SNA"
        assert v["route_full"] == "SFO-LAX-SNA"
        assert (v["origin"], v["dest"]) == ("LAX", "SNA")
        assert (v["origin_city"], v["dest_city"]) == ("Los Angeles", "Santa Ana")
        # Rules see the leg too: from the house, this aircraft came from LAX, not SFO.
        assert Rule(origin=frozenset({"LAX"})).matches(three, T0.astimezone(PACIFIC))
        assert not Rule(origin=frozenset({"SFO"})).matches(three, T0.astimezone(PACIFIC))
        assert template.variables(ROUTED, PACIFIC)["route_full"] == "SMF-SNA"

    def test_route_in_the_template(self):
        cfg = PostConfig("#${flight} ${route} to ${dest_city}", tz=PACIFIC)
        assert template.compose(ROUTED, cfg, 300) == "#SKW4530 SMF-SNA to Santa Ana"

    def test_every_variable_renders(self):
        v = template.variables(SIGHTING, PACIFIC)
        assert set(v) == set(template.VARIABLES)
        assert v["icao"] == "A1B2C3"
        assert v["registration"] == "N456SW"
        assert v["type"] == "CRJ2"
        assert v["dist_km"] == "0.3" and v["dist_nm"] == "0.2"
        assert v["alt_m"] == "488"
        assert v["az"] == "190" and v["track"] == "225"
        assert v["speed_kmph"] == "213" and v["speed_kts"] == "115"
        assert v["vert_rate_ftpm"] == "-1000" and v["vert_rate_mpm"] == "-305"
        assert v["squawk"] == "2200" and v["rssi"] == "-8.1"
        assert v["date"] == "2026-01-01"

    def test_unknowns_render_as_question_marks(self):
        bare = replace(
            CLOSEST,
            flight=None,
            registration=None,
            aircraft_type=None,
            altitude_m=None,
            elevation_deg=None,
            track_deg=None,
            ground_speed_m_per_s=None,
            vertical_rate_m_per_s=None,
            squawk=None,
            rssi_db=None,
        )
        v = template.variables(replace(SIGHTING, closest=bare), UTC)
        assert v["flight"] == "A1B2C3"
        for key in ("registration", "type", "alt_ft", "el", "heading", "speed_mph", "squawk"):
            assert v[key] == "?", key

    def test_time_follows_the_configured_zone(self):
        assert template.variables(SIGHTING, UTC)["time"] == "04:02:31"
        assert template.variables(SIGHTING, PACIFIC)["time"] == "20:02:31"


class TestCommaVariables:
    def test_thousands_separated_altitude(self):
        high = replace(SIGHTING, closest=replace(CLOSEST, altitude_m=11354.0))  # 37,251 ft
        v = template.variables(high)
        assert (v["alt_ft"], v["alt_ft_comma"]) == ("37251", "37,251")
        assert (v["alt_m"], v["alt_m_comma"]) == ("11354", "11,354")
        v = template.variables(SIGHTING)  # 1,600 ft, 488 m
        assert (v["alt_ft_comma"], v["alt_m_comma"]) == ("1,600", "488")
        unknown = replace(SIGHTING, closest=replace(CLOSEST, altitude_m=None))
        assert template.variables(unknown)["alt_ft_comma"] == "?"


class TestSeenVariables:
    def test_ordinals(self):
        assert [
            template.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 101, 111, 112)
        ] == [
            "1st",
            "2nd",
            "3rd",
            "4th",
            "11th",
            "12th",
            "13th",
            "21st",
            "22nd",
            "23rd",
            "101st",
            "111th",
            "112th",
        ]
        assert template.variables(replace(SIGHTING, seen=7))["seen_ordinal"] == "7th"
        assert template.variables(SIGHTING)["seen_ordinal"] == "?"

    def test_counts_and_unknown(self):
        v = template.variables(replace(SIGHTING, seen=3))
        assert (v["seen"], v["seen_before"]) == ("3", "2")
        v = template.variables(replace(SIGHTING, seen=1))
        assert (v["seen"], v["seen_before"]) == ("1", "0")
        v = template.variables(SIGHTING)
        assert (v["seen"], v["seen_before"]) == ("?", "?")


class TestValidateTemplate:
    def test_accepts_known_variables(self):
        template.validate_template(V1_TEMPLATE)

    def test_rejects_unknown_variable(self):
        with pytest.raises(template.TemplateError, match="unknown template variable.*altitude"):
            template.validate_template("${flight} at ${altitude}")

    def test_rejects_malformed(self):
        with pytest.raises(template.TemplateError, match="malformed"):
            template.validate_template("cost: $5")


class TestRules:
    LOCAL = T0.astimezone(PACIFIC)

    def match(self, **kw):
        return Rule(**kw).matches(SIGHTING, self.LOCAL)

    def test_no_conditions_always_matches(self):
        assert self.match(tag="#x")

    def test_altitude_band(self):
        assert self.match(altitude_min_m=304.8, altitude_max_m=762.0)  # 1,000 to 2,500 ft
        assert not self.match(altitude_max_m=304.8)
        assert not self.match(altitude_min_m=762.0)

    def test_seen_count(self):
        fifth = replace(SIGHTING, seen=5)
        assert Rule(seen_min=5, seen_max=9).matches(fifth, self.LOCAL)
        assert Rule(seen_max=1).matches(replace(SIGHTING, seen=1), self.LOCAL)
        assert not Rule(seen_max=1).matches(fifth, self.LOCAL)
        assert not Rule(seen_min=10).matches(fifth, self.LOCAL)
        assert Rule(seen_min=10).matches(replace(SIGHTING, seen=10), self.LOCAL)
        # Nobody counted, or an anonymous aircraft: a count condition fails.
        assert not Rule(seen_max=1).matches(SIGHTING, self.LOCAL)

    def test_heading_band_and_wrap(self):
        assert self.match(heading_min_deg=157.5, heading_max_deg=247.5)  # S through SW
        assert not self.match(heading_min_deg=315.0, heading_max_deg=45.0)
        north = replace(SIGHTING, closest=replace(CLOSEST, track_deg=10.0))
        assert Rule(heading_min_deg=315.0, heading_max_deg=45.0).matches(north, self.LOCAL)

    def test_hours_window_crossing_midnight(self):
        assert not self.match(hours=(time(23, 0), time(7, 0)))  # 20:02 is not after hours
        late = replace(SIGHTING, closest=replace(CLOSEST, observed_at=T0 + timedelta(hours=4)))
        assert Rule(hours=(time(23, 0), time(7, 0))).matches(
            late, (T0 + timedelta(hours=4)).astimezone(PACIFIC)
        )
        assert self.match(hours=(time(19, 0), time(21, 0)))

    def test_weekdays(self):
        assert self.match(weekdays=frozenset({"thu"}))  # Thursday evening in LA
        assert not self.match(weekdays=frozenset({"fri"}))

    def test_speed_distance_elevation_vertical_rate(self):
        assert self.match(speed_min_m_per_s=50.0, speed_max_m_per_s=70.0)
        assert self.match(distance_max_m=500.0)
        assert self.match(elevation_min_deg=50.0)
        assert self.match(vertical_rate_max_m_per_s=-2.0)  # descending
        assert not self.match(vertical_rate_min_m_per_s=0.0)

    def test_anonymous_and_ground_flags(self):
        assert self.match(anonymous=False)
        assert not self.match(anonymous=True)
        anon = replace(SIGHTING, closest=replace(CLOSEST, hex="~f00001", flight=None))
        assert Rule(anonymous=True).matches(anon, self.LOCAL)
        assert self.match(on_ground=False)

    def test_military(self):
        assert self.match(military=False)
        assert not self.match(military=True)
        mil = replace(SIGHTING, closest=replace(CLOSEST, db_flags=1))
        assert Rule(military=True).matches(mil, self.LOCAL)
        assert not Rule(military=False).matches(mil, self.LOCAL)

    def test_type_category_and_substrings(self):
        heli = replace(
            CLOSEST,
            aircraft_type="EC35",
            description="AIRBUS HELICOPTERS EC-135/635",
            owner="REACH AIR MEDICAL SERVICES LLC",
            year=2016,
            category="A7",
            db_flags=2,
        )
        s = replace(SIGHTING, closest=heli, operator=None)
        local = self.LOCAL
        assert Rule(aircraft_types=frozenset({"EC35", "C172"})).matches(s, local)
        assert not Rule(aircraft_types=frozenset({"C172"})).matches(s, local)
        assert Rule(categories=frozenset({"A7"})).matches(s, local)
        assert not Rule(categories=frozenset({"A1"})).matches(s, local)
        assert Rule(desc_contains=("helicopter",)).matches(s, local)
        assert not Rule(desc_contains=("cessna",)).matches(s, local)
        assert Rule(operator_contains=("mercy air", "reach air")).matches(s, local)
        assert not Rule(operator_contains=("fedex",)).matches(s, local)
        # The airline counts as the operator too.
        flown = replace(s, operator="Horizon Air")
        assert Rule(operator_contains=("horizon",)).matches(flown, local)
        assert Rule(interesting=True).matches(s, local)
        assert not Rule(interesting=True).matches(SIGHTING, local)
        assert Rule(desc_known=True, year_known=True).matches(s, local)
        assert Rule(desc_known=False, year_known=False).matches(SIGHTING, local)
        assert Rule(year_min=2010, year_max=2020).matches(s, local)
        assert not Rule(year_max=1979).matches(s, local)
        assert not Rule(year_max=1979).matches(SIGHTING, local)  # unknown year fails a range
        # Unknown fields fail substring and set conditions, like any missing value.
        assert not Rule(desc_contains=("x",)).matches(SIGHTING, local)
        assert not Rule(aircraft_types=frozenset({"CRJ2"})).matches(
            replace(SIGHTING, closest=replace(CLOSEST, aircraft_type=None)), local
        )
        assert Rule(aircraft_types=frozenset({"CRJ2"})).matches(SIGHTING, local)

    def test_route_known(self):
        assert self.match(route_known=False)
        assert not self.match(route_known=True)
        assert Rule(route_known=True).matches(ROUTED, self.LOCAL)
        assert not Rule(route_known=False).matches(ROUTED, self.LOCAL)

    def test_destination_known(self):
        half = replace(SIGHTING, route=Route("N81BV", (ROUTE.origin,), destination_unknown=True))
        assert Rule(route_known=True).matches(half, self.LOCAL)
        assert Rule(destination_known=False).matches(half, self.LOCAL)
        assert not Rule(destination_known=True).matches(half, self.LOCAL)
        assert Rule(destination_known=True).matches(ROUTED, self.LOCAL)
        assert not Rule(destination_known=False).matches(ROUTED, self.LOCAL)
        assert self.match(destination_known=False)  # no route: no destination either
        assert not self.match(destination_known=True)
        assert not Rule(destination=frozenset({"SNA"})).matches(half, self.LOCAL)

    def test_route_source(self):
        paid = replace(SIGHTING, route=replace(ROUTE, source="flightaware"))
        assert Rule(route_sources=("flightaware",)).matches(paid, self.LOCAL)
        assert Rule(route_sources=("adsb.im", "flightaware")).matches(paid, self.LOCAL)
        assert not Rule(route_sources=("adsb.im",)).matches(paid, self.LOCAL)
        assert not Rule(route_sources=("flightaware",)).matches(ROUTED, self.LOCAL)  # unrecorded
        assert not self.match(route_sources=("flightaware",))  # no route at all

    def test_origin_and_destination_codes(self):
        assert Rule(destination=frozenset({"SNA"})).matches(ROUTED, self.LOCAL)
        assert Rule(destination=frozenset({"KSNA", "LAX"})).matches(ROUTED, self.LOCAL)
        assert not Rule(destination=frozenset({"SMF"})).matches(ROUTED, self.LOCAL)
        assert Rule(origin=frozenset({"SMF"})).matches(ROUTED, self.LOCAL)
        assert not Rule(origin=frozenset({"SNA"})).matches(ROUTED, self.LOCAL)
        # No route: an airport condition fails, like any other condition on a missing value.
        assert not self.match(destination=frozenset({"SNA"}))
        assert self.match(tag="#x", destination=frozenset())

    def test_unknown_value_fails_a_range_condition(self):
        no_alt = replace(SIGHTING, closest=replace(CLOSEST, altitude_m=None))
        assert not Rule(altitude_min_m=0.0).matches(no_alt, self.LOCAL)
        assert Rule(tag="#x").matches(no_alt, self.LOCAL)

    def test_all_conditions_must_hold(self):
        assert not self.match(altitude_max_m=762.0, heading_min_deg=0.0, heading_max_deg=90.0)


class TestAppend:
    def test_matching_rules_append_in_order_before_the_tags(self):
        config = PostConfig(
            "${flight} here.",
            hashtags=("#ADSB",),
            rules=(
                Rule(tag="#Regular", seen_min=5, seen_max=9),
                Rule(append="${seen_ordinal} sighting.", seen_min=2),
                Rule(append="Hello again, ${flight}.", seen_min=5),
            ),
        )
        seventh = replace(SIGHTING, seen=7)
        assert template.compose(seventh, config, 300) == (
            "SKW4530 here. 7th sighting. Hello again, SKW4530. #Regular #ADSB"
        )
        first = replace(SIGHTING, seen=1)
        assert template.compose(first, config, 300) == "SKW4530 here. #ADSB"
        assert template.compose(SIGHTING, config, 300) == "SKW4530 here. #ADSB"  # nobody counted

    def test_appended_text_counts_against_the_limit_before_tags(self):
        config = PostConfig(
            "${flight}", hashtags=("#ADSB",), rules=(Rule(append="x" * 10, seen_min=1),)
        )
        text = template.compose(replace(SIGHTING, seen=1), config, 18)
        assert text == "SKW4530 " + "x" * 10 and "#ADSB" not in text


class TestCompose:
    CONFIG = PostConfig(
        template="${flight}: ${dist_mi} mi, ${alt_ft} ft",
        hashtags=("#ADSB", "#readsb"),
        rules=(
            Rule(
                tag="#ProbablyLanding",
                altitude_min_m=304.8,
                altitude_max_m=762.0,
                heading_min_deg=157.5,
                heading_max_deg=247.5,
            ),
            Rule(tag="#AfterHours", hours=(time(23, 0), time(7, 0))),
            Rule(tag="#2CloseForComfort", altitude_max_m=304.8),
            Rule(template="Anonymous aircraft: ${dist_mi} mi, ${alt_ft} ft", anonymous=True),
        ),
        tz=PACIFIC,
    )

    def test_rule_tags_then_standing_hashtags(self):
        assert template.compose(SIGHTING, self.CONFIG, 300) == (
            "SKW4530: 0.2 mi, 1600 ft #ProbablyLanding #ADSB #readsb"
        )

    def test_tags_dropped_when_they_do_not_fit(self):
        assert template.compose(SIGHTING, self.CONFIG, 45) == (
            "SKW4530: 0.2 mi, 1600 ft #ProbablyLanding"
        )
        assert template.compose(SIGHTING, self.CONFIG, 50) == (
            "SKW4530: 0.2 mi, 1600 ft #ProbablyLanding #ADSB"
        )

    def test_rule_template_replaces_the_base(self):
        anon = replace(
            SIGHTING, closest=replace(CLOSEST, hex="~f00001", flight=None, registration=None)
        )
        assert template.compose(anon, self.CONFIG, 300) == (
            "Anonymous aircraft: 0.2 mi, 1600 ft #ProbablyLanding #ADSB #readsb"
        )

    def test_first_matching_template_wins(self):
        config = replace(
            self.CONFIG,
            rules=(Rule(template="first ${flight}"), Rule(template="second ${flight}")),
        )
        assert template.compose(SIGHTING, config, 300) == "first SKW4530 #ADSB #readsb"

    def test_tag_already_in_text_is_not_repeated(self):
        config = replace(self.CONFIG, template="#ADSB ${flight}")
        assert template.compose(SIGHTING, config, 300) == "#ADSB SKW4530 #ProbablyLanding #readsb"

    def test_matched_rules_and_tags(self):
        cfg = PostConfig(
            V1_TEMPLATE,
            rules=(
                Rule(tag="#Low", altitude_max_m=1000.0),
                Rule(tag="#High", altitude_min_m=10_000.0),
                Rule(skip=True, altitude_max_m=1000.0),
                Rule(template="x", altitude_max_m=1000.0),
            ),
            tz=PACIFIC,
        )
        assert [r.tag for r in template.matched_rules(SIGHTING, cfg)] == ["#Low", None, None]
        assert template.matched_tags(SIGHTING, cfg) == ["#Low"]

    def test_skip_rules_need_route_names_the_first_skip_rule_that_looks_at_it(self):
        plain = Rule(skip=True, altitude_min_m=7620.0)
        assert skip_rules_need_route(PostConfig("t", rules=(plain,))) is None
        assert skip_rules_need_route(PostConfig("t", rules=())) is None
        for field in (
            {"route_known": False},
            {"destination_known": True},
            {"route_sources": ("flightaware",)},
            {"origin": frozenset({"KSBP"})},
            {"destination": frozenset({"KSBP"})},
        ):
            needs = Rule(skip=True, **field)
            assert skip_rules_need_route(PostConfig("t", rules=(plain, needs))) == "post.rules[1]"
        # A tag rule that looks at the route does not count: only skip rules decide early.
        tag = Rule(tag="#Local", origin=frozenset({"KSBP"}))
        assert skip_rules_need_route(PostConfig("t", rules=(tag, plain))) is None

    def test_skipped_by_names_the_first_matching_skip_rule(self):
        cfg = PostConfig(
            V1_TEMPLATE,
            rules=(
                Rule(tag="#Low", altitude_max_m=1000.0),
                Rule(skip=True, altitude_min_m=10_000.0),  # too high: no match
                Rule(skip=True, heading_min_deg=180.0, heading_max_deg=270.0, military=False),
                Rule(skip=True),
            ),
            tz=PACIFIC,
        )
        assert template.skipped_by(SIGHTING, cfg) == "post.rules[2]"
        mil = replace(SIGHTING, closest=replace(CLOSEST, db_flags=1))
        assert template.skipped_by(mil, cfg) == "post.rules[3]"
        assert template.skipped_by(SIGHTING, PostConfig(V1_TEMPLATE, rules=cfg.rules[:2])) is None

    def test_skip_rules_add_nothing_to_the_text(self):
        cfg = PostConfig(V1_TEMPLATE, rules=(Rule(skip=True),), hashtags=("#x",), tz=PACIFIC)
        assert template.compose(SIGHTING, cfg, 300).endswith("20:02:31. #x")

    def test_no_rules_no_hashtags(self):
        assert template.compose(SIGHTING, PostConfig("${flight}"), 300) == "SKW4530"
