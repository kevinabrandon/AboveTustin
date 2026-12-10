import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from abovetustin.aircraft import Aircraft
from abovetustin.post import Post, jsonl
from abovetustin.post.seen import SeenCounter
from abovetustin.post.template import PostConfig, Rule
from abovetustin.tracker import Sighting

T0 = datetime(2026, 1, 1, 20, 2, 31, tzinfo=UTC)
CLOSEST = Aircraft(
    hex="a1b2c3",
    flight="TEST001",
    registration="N12345",
    aircraft_type="CRJ2",
    lat_deg=33.75,
    lon_deg=-117.82,
    altitude_m=487.68,
    on_ground=False,
    ground_speed_m_per_s=59.0,
    track_deg=225.0,
    vertical_rate_m_per_s=None,
    squawk=None,
    rssi_db=None,
    seen_s=0.1,
    seen_pos_s=0.2,
    distance_m=321.87,
    bearing_deg=190.0,
    elevation_deg=59.7,
    observed_at=T0,
)
SIGHTING = Sighting(CLOSEST, T0 - timedelta(seconds=12), T0 + timedelta(seconds=9), samples=22)
OTHER = replace(SIGHTING, closest=replace(CLOSEST, hex="D0D0D0", flight="OTHER1"))
ANON = replace(SIGHTING, closest=replace(CLOSEST, hex="~f00001", flight=None, registration=None))
# A skip rule for anything above 1,000 ft, so the 1,600 ft sightings here are skipped by it.
HIGH_SKIPPED = PostConfig(template="${flight}", rules=(Rule(skip=True, altitude_min_m=304.8),))
NOTHING_SKIPPED = PostConfig(template="${flight}")


def write(path, *lines):
    path.write_text("".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines))


def test_counts_posted_sightings_by_address_from_the_log(tmp_path):
    path = tmp_path / "s.jsonl"
    log = jsonl.JsonlLog(path)
    log.post(Post(SIGHTING))
    log.post(Post(replace(SIGHTING, closest=replace(CLOSEST, hex="A1B2C3"))))  # case folds
    log.post(Post(SIGHTING, skipped_by="post.rules[0]"))  # not posted, not counted
    log.post(Post(OTHER))
    log.post(Post(ANON))  # anonymous, never counted
    counter = SeenCounter.load(path, NOTHING_SKIPPED)
    assert counter.counts == {"a1b2c3": 2, "d0d0d0": 1}
    assert (counter.aircraft, counter.total) == (2, 3)
    assert counter.seen("A1B2C3") == 3 and counter.seen("d0d0d0") == 2
    assert counter.seen("ffffff") == 1 and counter.seen("~f00001") is None


def test_records_without_the_posted_key_are_judged_by_the_skip_rules(tmp_path):
    path = tmp_path / "s.jsonl"
    old = jsonl.record(SIGHTING)
    del old["posted"]
    write(path, old, old)
    assert SeenCounter.load(path, NOTHING_SKIPPED).counts == {"a1b2c3": 2}
    assert SeenCounter.load(path, HIGH_SKIPPED).counts == {}


def test_no_log_yet_means_nothing_seen(tmp_path):
    counter = SeenCounter.load(tmp_path / "missing.jsonl", NOTHING_SKIPPED)
    assert counter.counts == {} and counter.seen("a1b2c3") == 1


def test_as_a_sink_it_counts_only_what_went_to_the_posters():
    counter = SeenCounter()
    counter.post(Post(SIGHTING))
    counter.post(Post(SIGHTING, skipped_by="post.rules[2]"))
    counter.post(Post(ANON))
    assert counter.counts == {"a1b2c3": 1}
    assert counter.seen("a1b2c3") == 2
    counter.post(Post(SIGHTING))
    assert counter.seen("a1b2c3") == 3
