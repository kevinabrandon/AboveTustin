import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from abovetustin.aircraft import Aircraft
from abovetustin.post import Post, jsonl, text
from abovetustin.post.images import ImageDirectory
from abovetustin.render import MapImage
from abovetustin.route import Airport, Route
from abovetustin.tracker import Sighting

T0 = datetime(2026, 1, 1, 20, 2, 31, tzinfo=UTC)

CLOSEST = Aircraft(
    hex="a1b2c3",
    flight="TEST001",
    registration="N12345",
    aircraft_type="CRJ2",
    lat_deg=33.75,
    lon_deg=-117.82,
    altitude_m=487.68,  # 1,600 ft
    on_ground=False,
    ground_speed_m_per_s=59.0,  # 132 mph
    track_deg=225.0,
    vertical_rate_m_per_s=-3.0,
    squawk="2200",
    rssi_db=-8.1,
    seen_s=0.1,
    seen_pos_s=0.2,
    distance_m=321.87,  # 0.2 mi
    bearing_deg=190.0,
    elevation_deg=59.7,
    observed_at=T0,
)
SIGHTING = Sighting(CLOSEST, T0 - timedelta(seconds=12), T0 + timedelta(seconds=9), samples=22)
ROUTE = Route(
    "TEST001",
    (
        Airport("KSMF", "SMF", "Sacramento International Airport", "Sacramento", 38.7, -121.6),
        Airport("KSNA", "SNA", "John Wayne Airport", "Santa Ana", 33.7, -117.9),
    ),
)
ROUTED = replace(SIGHTING, route=ROUTE)
IMAGE = MapImage(b"\x89PNG", "image/png", 1280, 720)
JPEG = MapImage(b"\xff\xd8", "image/jpeg", 1280, 720)


class TestSummary:
    def test_full(self):
        assert text.summary(SIGHTING, tz=UTC) == (
            "TEST001: 0.2 mi away at 1,600 ft, 59.7° above the horizon, "
            "heading SW at 132 mph, 20:02:31"
        )

    def test_airframe_names_registration_and_address(self):
        assert text.summary(SIGHTING, tz=UTC, airframe=True).startswith(
            "TEST001, registration N12345, hex A1B2C3: 0.2 mi away at 1,600 ft"
        )
        assert text.summary(ROUTED, tz=UTC, airframe=True).startswith(
            "TEST001 (SMF-SNA), registration N12345, hex A1B2C3: 0.2 mi away"
        )

    def test_airframe_does_not_repeat_the_label(self):
        no_call = replace(CLOSEST, flight=None)
        assert text.summary(replace(SIGHTING, closest=no_call), tz=UTC, airframe=True).startswith(
            "N12345, hex A1B2C3: 0.2 mi away"
        )
        bare = replace(CLOSEST, flight=None, registration=None)
        assert text.summary(replace(SIGHTING, closest=bare), tz=UTC, airframe=True).startswith(
            "A1B2C3: 0.2 mi away"
        )

    def test_airframe_leaves_out_a_tisb_address(self):
        tisb = replace(CLOSEST, hex="~a1b2c3", registration=None)
        assert text.summary(replace(SIGHTING, closest=tisb), tz=UTC, airframe=True).startswith(
            "TEST001: 0.2 mi away"
        )

    def test_gaps_are_left_out(self):
        bare = replace(
            CLOSEST,
            flight=None,
            registration=None,
            altitude_m=None,
            elevation_deg=None,
            track_deg=None,
            ground_speed_m_per_s=None,
        )
        assert text.summary(replace(SIGHTING, closest=bare), tz=UTC) == (
            "A1B2C3: 0.2 mi away, 20:02:31"
        )

    def test_on_the_ground(self):
        grounded = replace(CLOSEST, on_ground=True, altitude_m=0.0, elevation_deg=0.0)
        assert text.summary(replace(SIGHTING, closest=grounded), tz=UTC).startswith(
            "TEST001: 0.2 mi away, on the ground, 0.0° above the horizon"
        )

    def test_route_joins_the_label(self):
        assert text.summary(ROUTED, tz=UTC).startswith("TEST001 (SMF-SNA): 0.2 mi away")

    def test_speed_without_heading_is_omitted(self):
        no_track = replace(CLOSEST, track_deg=None)
        assert "mph" not in text.summary(replace(SIGHTING, closest=no_track), tz=UTC)


class TestJsonl:
    def test_record_is_json_ready_and_si(self):
        rec = jsonl.record(SIGHTING)
        json.dumps(rec)
        assert rec["schema"] == 4
        assert rec["id"] == "20260101T200231Z_a1b2c3"
        assert rec["route"] is None
        assert rec["posted"] is None and rec["seen"] is None and rec["posts"] is None
        assert rec["samples"] == 22
        assert rec["first_seen_at"] == "2026-01-01T20:02:19+00:00"
        assert rec["closest"]["hex"] == "a1b2c3"
        assert rec["closest"]["distance_m"] == 321.87
        assert rec["closest"]["observed_at"] == "2026-01-01T20:02:31+00:00"

    def test_appends_one_line_per_sighting(self, tmp_path):
        path = tmp_path / "deep" / "sightings.jsonl"
        log = jsonl.JsonlLog(path)
        log.post(Post(SIGHTING, IMAGE))
        log.post(Post(replace(SIGHTING, samples=1)))
        lines = path.read_text().splitlines()
        assert len(lines) == 2
        assert [json.loads(line)["samples"] for line in lines] == [22, 1]
        assert [json.loads(line)["image"] for line in lines] == [
            "20260101T200231Z_a1b2c3.png",
            None,
        ]
        assert "\n" not in lines[0]

    def test_posted_says_whether_a_rule_skipped_it(self, tmp_path):
        path = tmp_path / "s.jsonl"
        log = jsonl.JsonlLog(path)
        log.post(Post(SIGHTING, IMAGE))
        log.post(Post(SIGHTING, skipped_by="post.rules[3]"))
        assert [json.loads(line)["posted"] for line in path.read_text().splitlines()] == [
            True,
            False,
        ]

    def test_manifest_is_written_when_the_loop_has_one(self, tmp_path):
        path = tmp_path / "s.jsonl"
        log = jsonl.JsonlLog(path)
        posts = {"bluesky": "https://bsky.app/profile/a.b/post/3k", "clock": True, "x": False}
        log.post(Post(SIGHTING, IMAGE), posts)
        log.post(Post(SIGHTING, IMAGE))
        first, second = (json.loads(line) for line in path.read_text().splitlines())
        assert first["posts"] == posts and first["posted"] is True
        assert second["posts"] is None
        assert jsonl.from_record(first) == SIGHTING

    def test_seen_round_trips_and_defaults(self):
        third = replace(SIGHTING, seen=3)
        rec = json.loads(json.dumps(jsonl.record(third)))
        assert rec["seen"] == 3 and jsonl.from_record(rec) == third
        del rec["seen"]
        assert jsonl.from_record(rec).seen is None


class TestImages:
    def test_name_extension_follows_the_image_type(self):
        assert Post(SIGHTING, IMAGE).image_name.endswith(".png")
        assert Post(SIGHTING, JPEG).image_name.endswith(".jpg")
        assert Post(SIGHTING).image_name.endswith(".png")

    def test_name_strips_the_anonymous_marker(self):
        anon = replace(CLOSEST, hex="~f00001")
        assert Post(replace(SIGHTING, closest=anon)).image_name == "20260101T200231Z_f00001.png"

    def test_directory_writes_images_and_skips_posts_without(self, tmp_path):
        sink = ImageDirectory(tmp_path / "images")
        sink.post(Post(SIGHTING, IMAGE))
        sink.post(Post(replace(SIGHTING, samples=1)))
        files = sorted(p.name for p in (tmp_path / "images").iterdir())
        assert files == ["20260101T200231Z_a1b2c3.png"]
        assert (tmp_path / "images" / files[0]).read_bytes() == b"\x89PNG"

    def test_record_round_trips_through_json(self):
        assert json.loads(json.dumps(jsonl.record(SIGHTING))) == jsonl.record(SIGHTING)

    def test_from_record_rebuilds_the_sighting(self):
        assert jsonl.from_record(json.loads(json.dumps(jsonl.record(SIGHTING)))) == SIGHTING

    def test_route_round_trips(self):
        rec = json.loads(json.dumps(jsonl.record(ROUTED)))
        assert rec["route"]["airports"][1]["iata"] == "SNA"
        assert jsonl.from_record(rec) == ROUTED

    def test_route_source_and_open_destination_round_trip(self):
        half = Route("N81BV", (ROUTE.origin,), source="flightaware", destination_unknown=True)
        rec = json.loads(json.dumps(jsonl.record(replace(SIGHTING, route=half))))
        assert rec["route"]["source"] == "flightaware" and rec["route"]["destination_unknown"]
        assert jsonl.from_record(rec).route == half
        # Records written before these keys existed read back with the defaults.
        del rec["route"]["source"], rec["route"]["destination_unknown"]
        assert jsonl.from_record(rec).route == Route("N81BV", (ROUTE.origin,))

    def test_operator_round_trips_and_defaults(self):
        flown = replace(SIGHTING, operator="SkyWest Airlines")
        rec = json.loads(json.dumps(jsonl.record(flown)))
        assert rec["operator"] == "SkyWest Airlines"
        assert jsonl.from_record(rec) == flown
        del rec["operator"]
        assert jsonl.from_record(rec).operator is None

    def test_schema_1_record_reads_back_without_a_route(self):
        rec = jsonl.record(SIGHTING)
        del rec["route"]
        rec["schema"] = 1
        for later in ("db_flags", "description", "owner", "year", "category"):
            del rec["closest"][later]
        del rec["operator"], rec["posted"], rec["seen"]
        assert jsonl.from_record(rec) == SIGHTING

    def test_read_yields_sightings_with_image_names(self, tmp_path):
        path = tmp_path / "s.jsonl"
        log = jsonl.JsonlLog(path)
        log.post(Post(SIGHTING, IMAGE))
        log.post(Post(replace(SIGHTING, samples=1)))
        path.write_text(path.read_text() + "\n")  # a blank line is tolerated
        out = list(jsonl.read(path))
        assert out[0] == (SIGHTING, "20260101T200231Z_a1b2c3.png")
        assert out[1] == (replace(SIGHTING, samples=1), None)


class TestSightingId:
    def test_is_the_closest_approach_in_utc_and_the_address(self):
        assert SIGHTING.id == "20260101T200231Z_a1b2c3"
        pacific = replace(CLOSEST, observed_at=T0.astimezone(timezone(timedelta(hours=-8))))
        assert replace(SIGHTING, closest=pacific).id == SIGHTING.id

    def test_keeps_the_anonymous_marker_unlike_the_image_name(self):
        anon = replace(SIGHTING, closest=replace(CLOSEST, hex="~f00001"))
        assert anon.id == "20260101T200231Z_~f00001"
        assert Post(anon).image_name == "20260101T200231Z_f00001.png"

    def test_is_a_template_variable(self):
        from abovetustin.post.template import variables

        assert variables(SIGHTING, tz=UTC)["id"] == SIGHTING.id


def test_summary_defaults_to_local_time():
    # Just that it runs and ends in a clock time; the zone depends on the machine.
    assert text.summary(SIGHTING)[-8:].count(":") == 2


@pytest.mark.parametrize("field", ["distance_m", "altitude_m", "ground_speed_m_per_s"])
def test_record_keeps_si_field_names(field):
    assert field in jsonl.record(SIGHTING)["closest"]
