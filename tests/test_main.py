import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from abovetustin import main
from abovetustin.aircraft import Aircraft
from abovetustin.post import HostedImage, Post
from abovetustin.render import MapImage
from abovetustin.source.readsb import Snapshot
from abovetustin.tracker import Tracker, TrackerConfig

T0 = datetime(2026, 1, 1, tzinfo=UTC)
CONFIG = TrackerConfig(distance_alarm_m=1609.344, elevation_alarm_deg=50.0, wait_updates=2)
IMAGE = MapImage(b"\x89PNG", "image/png", 1280, 720)


def aircraft(distance_m: float, poll: int) -> Aircraft:
    return Aircraft(
        hex="a1b2c3",
        flight="TEST001",
        registration=None,
        aircraft_type=None,
        lat_deg=0.0,
        lon_deg=0.0,
        altitude_m=500.0,
        on_ground=False,
        ground_speed_m_per_s=100.0,
        track_deg=90.0,
        vertical_rate_m_per_s=None,
        squawk=None,
        rssi_db=None,
        seen_s=0.0,
        seen_pos_s=0.0,
        distance_m=distance_m,
        bearing_deg=0.0,
        elevation_deg=10.0,
        observed_at=T0 + timedelta(seconds=poll),
    )


def snapshots(*distances_m: float | None) -> list[Snapshot]:
    """One snapshot per entry; None is an empty sky."""
    return [
        Snapshot(T0 + timedelta(seconds=i), 0, () if d is None else (aircraft(d, i),))
        for i, d in enumerate(distances_m)
    ]


class FakeSource:
    def __init__(self, items):
        self.items = list(items)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_one_pass_reaches_every_sink():
    source = FakeSource(snapshots(5000.0, 800.0, 300.0, 5000.0, None))
    seen_a, seen_b, sleeps = [], [], []
    count = main.poll_loop(
        source,
        Tracker(CONFIG),
        [seen_a.append, seen_b.append],
        interval_s=0.5,
        sleep=sleeps.append,
        max_polls=5,
    )
    assert count == 1
    assert [p.sighting.closest.distance_m for p in seen_a] == [300.0]
    assert seen_b == seen_a
    assert all(isinstance(p, Post) and p.image is None for p in seen_a)
    assert sleeps == [0.5] * 5


def test_enrich_runs_before_render_and_sinks(caplog):
    from dataclasses import replace

    from abovetustin.route import Airport, Route

    route = Route("TEST001", (Airport("KSMF", "SMF", "n", "c", 0.0, 0.0),) * 2)
    source = FakeSource(snapshots(800.0, None, None))
    seen, rendered = [], []

    def render(sighting):
        rendered.append(sighting.route)
        return IMAGE

    with caplog.at_level(logging.INFO, logger="abovetustin"):
        main.poll_loop(
            source,
            Tracker(CONFIG),
            [seen.append],
            interval_s=0,
            enrich=lambda s: replace(s, route=route),
            render=render,
            sleep=lambda _: None,
            max_polls=3,
        )
    assert rendered == [route]
    assert seen[0].sighting.route == route
    assert "sighting TEST001 (SMF-SMF):" in caplog.text


def test_skipped_sighting_is_not_rendered_but_reaches_the_sinks(caplog):
    source = FakeSource(snapshots(800.0, None, None))
    seen, rendered = [], []
    with caplog.at_level(logging.INFO, logger="abovetustin"):
        count = main.poll_loop(
            source,
            Tracker(CONFIG),
            [seen.append],
            interval_s=0,
            skip=lambda s: "post.rules[1]" if s.closest.distance_m < 1000.0 else None,
            render=lambda s: rendered.append(s) or IMAGE,
            sleep=lambda _: None,
            max_polls=3,
        )
    assert count == 1
    assert rendered == []
    assert seen[0].skipped_by == "post.rules[1]" and seen[0].image is None
    assert "sighting TEST001: 0.5 mi away" in caplog.text
    assert "not posted: matches post.rules[1]" in caplog.text


def test_paid_lookup_waits_for_the_skip_rules(caplog):
    # A sighting the skip rules drop costs nothing: the free sources are asked
    # for every sighting, the paid one only for a sighting that will post.
    from abovetustin.route import Airport, Route
    from abovetustin.source.route_chain import Plausibility, RouteChain

    class Src:
        def __init__(self, name, paid, answer=None):
            self.name, self.paid, self.answer, self.asked = name, paid, answer, []

        def route_for(self, aircraft):
            self.asked.append(aircraft.flight)
            return self.answer

    from dataclasses import replace

    sfo = Airport("KSFO", "SFO", "n", "c", None, None)
    free = Src("adsb.im", False)
    paid = Src("flightaware", True, Route("TEST001", (sfo, sfo), source="flightaware"))
    chain = RouteChain([free, paid], Plausibility())
    assert chain.paid_last and chain.paid_names == ("flightaware",)

    # First poll: the aircraft is close (skipped), then far (posted).
    seen = []
    main.poll_loop(
        FakeSource(snapshots(800.0, None, None)),
        Tracker(CONFIG),
        [seen.append],
        interval_s=0,
        enrich=main._enrich(chain, None, paid=False),
        skip=lambda s: "post.rules[1]",
        enrich_posted=main._enrich_paid(chain),
        sleep=lambda _: None,
        max_polls=3,
    )
    assert free.asked == ["TEST001"] and paid.asked == []
    assert seen[0].skipped_by == "post.rules[1]" and seen[0].sighting.route is None

    seen.clear()
    main.poll_loop(
        FakeSource(snapshots(800.0, None, None)),
        Tracker(CONFIG),
        [seen.append],
        interval_s=0,
        enrich=main._enrich(chain, None, paid=False),
        skip=lambda s: None,
        enrich_posted=main._enrich_paid(chain),
        sleep=lambda _: None,
        max_polls=3,
    )
    assert free.asked == ["TEST001", "TEST001"] and paid.asked == ["TEST001"]
    assert seen[0].sighting.route is not None and seen[0].sighting.route.source == "flightaware"

    # The second step leaves a sighting alone when the free sources already knew.
    known = replace(seen[0].sighting, route=Route("TEST001", (sfo, sfo), source="adsb.im"))
    assert main._enrich_paid(chain)(known) is known
    assert paid.asked == ["TEST001"]


def test_enrich_hook_looks_up_route_at_the_aircraft_position_and_the_airline():
    from dataclasses import replace

    from abovetustin.source.airlines import AirlineDirectory

    class Chain:
        asked = []

        def route_for(self, closest, *, paid=True):
            self.asked.append(closest)
            return None

    chain = Chain()
    enrich = main._enrich(chain, AirlineDirectory({"TSA": "Test Air"}))
    flight = replace(aircraft(300.0, 0), flight="TSA123")
    out = enrich(main.Sighting(flight, T0, T0, 1))
    assert chain.asked == [flight]
    assert out.operator == "Test Air" and out.route is None
    anon = replace(flight, hex="~f00001")
    assert enrich(main.Sighting(anon, T0, T0, 1)).operator is None
    assert chain.asked == [flight]
    assert main._enrich(None, None)(main.Sighting(flight, T0, T0, 1)).operator is None


MINIMAL = """
[receiver]
latitude_deg = 33.7458
longitude_deg = -117.8261

[tracker]
distance_alarm = "2 km"
elevation_alarm_deg = 45
"""


def test_route_chain_is_built_in_the_configured_order():
    from abovetustin import config
    from abovetustin.source.aeroapi import AeroApi
    from abovetustin.source.routes import RouteApiSource, StandingDataSource

    chain = main._route_chain(config.parse(MINIMAL))
    assert chain is not None and chain.names == ("adsb.im", "standing-data")
    assert [type(s) for s in chain.sources] == [RouteApiSource, StandingDataSource]
    assert chain.plausibility.max_off_route_m == 150_000.0

    cfg = config.parse(
        MINIMAL
        + '[routes]\norder = ["flightaware", "standing-data"]\nmax_off_route = "200 km"\n'
        + '[aeroapi]\napi_key = "k"\n'
    )
    chain = main._route_chain(cfg)
    assert chain is not None and chain.names == ("flightaware", "standing-data")
    assert isinstance(chain.sources[0], AeroApi)
    assert chain.plausibility.max_off_route_m == 200_000.0

    assert main._route_chain(config.parse(MINIMAL + "[routes]\nenabled = false\n")) is None
    empty = main._route_chain(config.parse(MINIMAL + "[routes]\norder = []\n"))
    assert empty is not None and empty.names == ()


def test_render_or_none_passes_the_photo_lookup_result():
    from abovetustin.source.photos import Photo

    class Renderer:
        calls = []

        def render(self, hex_code, position, photo=None):
            self.calls.append((hex_code, position, photo))
            return MapImage(b"x", "image/jpeg", 1, 1)

    class Photos:
        def lookup(self, hex_code):
            return Photo(b"p", "image/jpeg", "l", "who") if hex_code == "a1b2c3" else None

    renderer = Renderer()
    sighting = main.Sighting(aircraft(300.0, 0), T0, T0, 1)
    assert main._render_or_none(renderer, sighting, Photos()) is not None
    assert renderer.calls[-1][2] == Photo(b"p", "image/jpeg", "l", "who")
    main._render_or_none(renderer, sighting, None)
    assert renderer.calls[-1][2] is None


def test_render_result_travels_with_the_post():
    source = FakeSource(snapshots(800.0, None, None))
    seen = []
    main.poll_loop(
        source,
        Tracker(CONFIG),
        [seen.append],
        0,
        render=lambda s: MapImage(b"\xff\xd8" + s.closest.hex.encode(), "image/jpeg", 4, 3),
        sleep=lambda s: None,
        max_polls=3,
    )
    assert seen[0].image.data == b"\xff\xd8a1b2c3"
    assert seen[0].image_name == "20260101T000000Z_a1b2c3.jpg"


def test_seen_count_is_attached_and_grows_with_each_posted_sighting():
    from abovetustin.post.seen import SeenCounter

    counter = SeenCounter({"a1b2c3": 2})
    enrich = main._enrich(None, None, counter)
    seen = []
    main.poll_loop(
        FakeSource(snapshots(800.0, None, None, 800.0, None, None)),
        Tracker(CONFIG),
        [counter.post, seen.append],
        0,
        enrich=enrich,
        sleep=lambda s: None,
        max_polls=6,
    )
    assert [p.sighting.seen for p in seen] == [3, 4]
    # Skipped sightings are numbered but not counted.
    seen.clear()
    main.poll_loop(
        FakeSource(snapshots(800.0, None, None, 800.0, None, None)),
        Tracker(CONFIG),
        [counter.post, seen.append],
        0,
        enrich=enrich,
        skip=lambda s: "post.rules[0]",
        sleep=lambda s: None,
        max_polls=6,
    )
    assert [p.sighting.seen for p in seen] == [5, 5]
    assert main._enrich(None, None)(seen[0].sighting).seen is None


def test_photo_travels_with_the_post_and_is_not_sought_for_skipped_sightings():
    from abovetustin.source.photos import Photo

    photo = Photo(b"p", "image/jpeg", "l", "who")
    asked = []

    def find(sighting):
        asked.append(sighting.closest.hex)
        return photo

    seen = []
    main.poll_loop(
        FakeSource(snapshots(800.0, None, None)),
        Tracker(CONFIG),
        [seen.append],
        0,
        photo=find,
        sleep=lambda s: None,
        max_polls=3,
    )
    assert seen[0].photo == photo and asked == ["a1b2c3"]
    seen.clear()
    main.poll_loop(
        FakeSource(snapshots(800.0, None, None)),
        Tracker(CONFIG),
        [seen.append],
        0,
        skip=lambda s: "post.rules[0]",
        photo=find,
        sleep=lambda s: None,
        max_polls=3,
    )
    assert seen[0].photo is None and asked == ["a1b2c3"]


def test_when_idle_runs_only_with_nothing_tracked():
    source = FakeSource(snapshots(None, 800.0, 800.0, None, None, None))
    idle_polls = []
    tracker = Tracker(CONFIG)
    main.poll_loop(
        source,
        tracker,
        [],
        0,
        when_idle=lambda: idle_polls.append(source.calls),
        sleep=lambda s: None,
        max_polls=6,
    )
    # Poll 1 is empty; polls 2-3 track; polls 4-5 are misses still tracked; the
    # sighting completes on poll 5, so poll 5 and 6 are idle again.
    assert idle_polls == [1, 5, 6]


def test_idle_housekeeping_failure_is_logged_and_the_loop_goes_on(caplog):
    # 2026-12-12: the tar1090 reload timed out in when_idle and took the
    # process down with it; systemd restarted the bot a minute later.
    source = FakeSource(snapshots(None, None, 800.0, None, None))
    idle_calls = []

    def flaky_idle():
        idle_calls.append(source.calls)
        if len(idle_calls) == 1:
            raise TimeoutError("Page.goto: Timeout 60000ms exceeded.")

    seen = []
    with caplog.at_level(logging.ERROR, logger="abovetustin"):
        count = main.poll_loop(
            source,
            Tracker(CONFIG),
            [seen.append],
            0,
            when_idle=flaky_idle,
            sleep=lambda s: None,
            max_polls=5,
        )
    assert idle_calls == [1, 2, 5]  # the failure on poll 1 did not stop the loop
    assert count == 1 and len(seen) == 1
    assert "idle housekeeping failed; carrying on" in caplog.text
    assert "Page.goto: Timeout" in caplog.text


def test_repeated_snapshot_is_not_a_new_poll():
    same = snapshots(800.0)[0]
    # Same observed_at three times, then nothing: only one tracker update happens,
    # so the two misses needed to complete never accrue.
    source = FakeSource([same, same, same])
    seen = []
    main.poll_loop(source, Tracker(CONFIG), [seen.append], 0, sleep=lambda s: None, max_polls=3)
    assert seen == []


def test_fetch_failure_is_logged_and_skipped(caplog):
    good = snapshots(800.0, None, None)
    source = FakeSource([good[0], ConnectionError("boom"), good[1], good[2]])
    seen = []
    with caplog.at_level(logging.WARNING, logger="abovetustin"):
        count = main.poll_loop(
            source, Tracker(CONFIG), [seen.append], 0, sleep=lambda s: None, max_polls=4
        )
    assert count == 1
    assert "fetch failed: boom" in caplog.text


class TestSocialSink:
    class Bluesky:
        def __init__(self, fail=False):
            self.fail = fail
            self.posts = []
            self.manifests = []

        def post(self, post):
            from abovetustin.post import HostedImage
            from abovetustin.post.bluesky import Published

            if self.fail:
                raise RuntimeError("502 Bad Gateway")
            self.posts.append(post)
            if post.skipped_by is not None:
                return None
            return Published(
                "at://did:plc:fake/app.bsky.feed.post/3k",
                (HostedImage("https://cdn/x@jpeg", "alt"),),
            )

        def post_url(self, uri):
            return f"https://bsky.app/profile/above.example/post/{uri.rsplit('/', 1)[-1]}"

        def publish_manifest(self, post, posts):
            self.manifests.append((post, dict(posts)))

    class Threads:
        def __init__(self, images="bluesky", permalink=True):
            from abovetustin.post.threads import ThreadsConfig

            self.config = ThreadsConfig("T", Path("/nonexistent"), images=images)
            self.posts = []
            self.has_permalink = permalink

        def post(self, post, images=()):
            self.posts.append((post, tuple(images)))
            return None if post.skipped_by is not None else "17900"

        def permalink(self, post_id):
            if not self.has_permalink:
                raise RuntimeError("HTTP 500")
            return f"https://www.threads.net/@above.example/post/{post_id}"

    class X:
        def __init__(self, fail=False, wanted=True):
            self.fail = fail
            self.wanted = wanted
            self.posts = []

        def post(self, post):
            if self.fail:
                raise RuntimeError("HTTP 402")
            self.posts.append(post)
            return "1890" if self.wanted and post.skipped_by is None else None

        def post_url(self, post_id):
            return f"https://x.com/above_example/status/{post_id}"

    def test_manifest_has_every_posts_url_and_is_recorded_on_bluesky(self):
        bluesky, threads, x = self.Bluesky(), self.Threads(), self.X()
        post = Post(make_sighting(), IMAGE)
        posts = main._social(bluesky, threads, x)(post)
        assert posts == {
            "bluesky": "https://bsky.app/profile/above.example/post/3k",
            "threads": "https://www.threads.net/@above.example/post/17900",
            "x": "https://x.com/above_example/status/1890",
        }
        assert bluesky.manifests == [(post, posts)]

    def test_manifest_leaves_out_an_account_that_did_not_want_the_post(self):
        bluesky, threads, x = self.Bluesky(), self.Threads(), self.X(wanted=False)
        posts = main._social(bluesky, threads, x)(Post(make_sighting(), IMAGE))
        assert set(posts) == {"bluesky", "threads"}
        skipped = Post(make_sighting(), skipped_by="post.rules[0]")
        assert main._social(bluesky, threads, x)(skipped) == {}
        assert len(bluesky.manifests) == 1

    def test_manifest_marks_a_failure_and_a_post_whose_url_is_unknown(self, caplog):
        bluesky, threads = self.Bluesky(fail=True), self.Threads(permalink=False)
        with caplog.at_level(logging.WARNING):
            posts = main._social(bluesky, threads, self.X(fail=True))(Post(make_sighting(), IMAGE))
        assert posts == {"bluesky": False, "threads": True, "x": False}
        assert "Threads post 17900 is up, but its URL could not be fetched" in caplog.text

    def test_a_failing_record_does_not_lose_the_manifest(self, caplog):
        bluesky = self.Bluesky()
        bluesky.publish_manifest = lambda post, posts: 1 / 0
        with caplog.at_level(logging.ERROR):
            posts = main._social(bluesky, None, None)(Post(make_sighting(), IMAGE))
        assert posts == {"bluesky": "https://bsky.app/profile/above.example/post/3k"}
        assert "recording the sighting on Bluesky failed" in caplog.text

    def test_x_posts_on_its_own_after_the_others(self, caplog):
        bluesky, threads, x = self.Bluesky(fail=True), self.Threads(), self.X()
        post = Post(make_sighting(), IMAGE)
        with caplog.at_level(logging.WARNING):
            main._social(bluesky, threads, x)(post)
        assert x.posts == [post]
        threads.post = lambda post, images=(): 1 / 0
        x = self.X()
        main._social(None, threads, x)(post)
        assert x.posts == [post]
        assert "Threads post failed" in caplog.text
        x = self.X(fail=True)
        main._social(None, None, x)(post)
        assert "X post failed" in caplog.text

    def test_threads_gets_the_bluesky_images(self):
        bluesky, threads = self.Bluesky(), self.Threads()
        post = Post(make_sighting(), IMAGE)
        main._social(bluesky, threads)(post)
        assert bluesky.posts == [post]
        assert threads.posts == [(post, (HostedImage("https://cdn/x@jpeg", "alt"),))]

    def test_threads_posts_text_only_when_bluesky_fails(self, caplog):
        bluesky, threads = self.Bluesky(fail=True), self.Threads()
        post = Post(make_sighting(), IMAGE)
        with caplog.at_level(logging.WARNING):
            main._social(bluesky, threads)(post)
        assert threads.posts == [(post, ())]
        assert "Bluesky post failed" in caplog.text
        assert "posting to Threads without images: the Bluesky post failed" in caplog.text

    def test_no_warning_for_a_skipped_post_or_text_only_threads(self, caplog):
        bluesky, threads = self.Bluesky(fail=True), self.Threads(images="none")
        with caplog.at_level(logging.WARNING):
            main._social(bluesky, threads)(Post(make_sighting(), IMAGE))
        assert "without images" not in caplog.text
        bluesky, threads = self.Bluesky(), self.Threads()
        skipped = Post(make_sighting(), skipped_by="post.rules[0]")
        main._social(bluesky, threads)(skipped)
        assert threads.posts == [(skipped, ())]

    def test_either_account_alone(self):
        post = Post(make_sighting(), IMAGE)
        threads = self.Threads()
        main._social(None, threads)(post)
        assert threads.posts == [(post, ())]
        bluesky = self.Bluesky()
        main._social(bluesky, None)(post)
        assert bluesky.posts == [post]


def make_sighting():
    from abovetustin.tracker import Sighting

    a = aircraft(500.0, 0)
    return Sighting(a, T0, T0 + timedelta(seconds=5), 3)


def test_record_runs_last_with_what_the_sinks_returned(caplog):
    source = FakeSource(snapshots(5000.0, 800.0, 300.0, 5000.0, None))
    order = []
    recorded = []

    def social(post):
        order.append("social")
        return {"bluesky": "https://bsky.app/profile/a.b/post/3k"}

    def clock(post):
        order.append("clock")
        return {"clock": True}

    def quiet(post):
        order.append("quiet")
        return None

    def broken(post):
        order.append("broken")
        raise RuntimeError("boom")

    def record(post, posts):
        order.append("record")
        recorded.append((post, posts))

    with caplog.at_level(logging.ERROR):
        main.poll_loop(
            source,
            Tracker(CONFIG),
            [social, clock, quiet, broken],
            interval_s=0.0,
            record=record,
            sleep=lambda s: None,
            max_polls=5,
        )
    assert order == ["social", "clock", "quiet", "broken", "record"]
    [(post, posts)] = recorded
    assert isinstance(post, Post)
    assert posts == {"bluesky": "https://bsky.app/profile/a.b/post/3k", "clock": True}
    assert "sink" in caplog.text and "failed" in caplog.text


def test_failing_record_is_logged(caplog):
    source = FakeSource(snapshots(5000.0, 800.0, 300.0, 5000.0, None))

    def record(post, posts):
        raise OSError("disk full")

    with caplog.at_level(logging.ERROR):
        count = main.poll_loop(
            source,
            Tracker(CONFIG),
            [],
            interval_s=0.0,
            record=record,
            sleep=lambda s: None,
            max_polls=5,
        )
    assert count == 1
    assert "recording the sighting failed" in caplog.text


def test_failing_sink_does_not_stop_the_others(caplog):
    def bad(sighting):
        raise RuntimeError("no")

    seen = []
    source = FakeSource(snapshots(800.0, None, None))
    with caplog.at_level(logging.ERROR, logger="abovetustin"):
        main.poll_loop(
            source, Tracker(CONFIG), [bad, seen.append], 0, sleep=lambda s: None, max_polls=3
        )
    assert len(seen) == 1
    assert "sink" in caplog.text and "failed" in caplog.text


def test_tracking_and_sighting_are_logged(caplog):
    source = FakeSource(snapshots(800.0, None, None))
    with caplog.at_level(logging.INFO, logger="abovetustin"):
        main.poll_loop(source, Tracker(CONFIG), [], 0, sleep=lambda s: None, max_polls=3)
    messages = [r.getMessage() for r in caplog.records]
    assert messages[0].startswith("tracking TEST001: 0.5 mi away at 1,640 ft")
    assert messages[1].startswith("sighting TEST001: 0.5 mi away")


class TestCli:
    @pytest.fixture(autouse=True)
    def browser_launches(self, monkeypatch):
        """check launches the browser; these tests have none."""
        monkeypatch.setattr(main, "browser_problem", lambda render: None)

    def test_missing_config_is_a_usage_error(self, tmp_path, capsys):
        with pytest.raises(SystemExit) as exc:
            main.main(["run", "--config", str(tmp_path / "none.toml"), "--dry-run"])
        assert exc.value.code == 2
        assert "no config file" in capsys.readouterr().err

    MINIMAL = (
        "[receiver]\nlatitude_deg = 1\nlongitude_deg = 2\n[tracker]\n"
        'distance_alarm = "1 mi"\nelevation_alarm_deg = 50\n'
    )

    def test_live_run_needs_an_account_section(self, tmp_path, capsys):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL)
        with pytest.raises(SystemExit) as exc:
            main.main(["run", "--config", str(cfg)])
        assert exc.value.code == 2
        assert "no [bluesky], [threads] or [x] section" in capsys.readouterr().err

    THREADS = '[threads]\naccess_token = "TH"\n'
    X = '[x]\nclient_id = "CID"\nclient_secret = "CS"\naccess_token = "A"\nrefresh_token = "R"\n'

    def test_live_run_fails_fast_on_a_bad_threads_token(self, tmp_path, capsys, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(
            self.MINIMAL + '[bluesky]\nhandle = "a.b"\napp_password = "p"\n' + self.THREADS
        )
        monkeypatch.setattr(main.BlueskyPoster, "login", lambda self: "did:plc:x")

        def refuse(self):
            raise RuntimeError("HTTP 400: Invalid OAuth access token (code 190)")

        monkeypatch.setattr(main.ThreadsPoster, "login", refuse)
        with pytest.raises(SystemExit) as exc:
            main.main(["run", "--config", str(cfg)])
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "Threads login failed: HTTP 400: Invalid OAuth access token" in err
        assert "TH" not in err.replace("Threads", "")

    def test_live_run_fails_fast_on_bad_x_keys(self, tmp_path, capsys, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + self.X)

        def refuse(self):
            from abovetustin.post.x import XError

            raise XError("HTTP 401: Unauthorized", 401)

        monkeypatch.setattr(main.XPoster, "login", refuse)
        with pytest.raises(SystemExit) as exc:
            main.main(["run", "--config", str(cfg)])
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "X login failed: HTTP 401: Unauthorized" in err
        assert "CS" not in err and '"R"' not in err

    def test_x_login_in_two_runs(self, tmp_path, capsys, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(
            self.MINIMAL
            + f'[x]\nclient_id = "CID"\nclient_secret = "CS"\ntoken_path = "{tmp_path}/t.json"\n'
        )
        import sys

        monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
        assert main.main(["x-login", "--config", str(cfg)]) == 0
        out = capsys.readouterr().out
        url = next(line.strip() for line in out.splitlines() if line.strip().startswith("https://"))
        from urllib.parse import parse_qs

        query = {k: v[0] for k, v in parse_qs(url.split("?", 1)[1]).items()}
        assert query["client_id"] == "CID" and "media" in query["scope"]
        assert (tmp_path / "x_login.json").exists()

        exchanged = []

        def transport(method, url, headers, body, timeout_s):
            exchanged.append(parse_qs(body.decode()))
            return {
                "access_token": "A1",
                "refresh_token": "R1",
                "expires_in": 7200,
                "scope": "tweet.read",
            }

        monkeypatch.setattr(main.x_module, "_urllib_transport", transport)
        landed = f"http://localhost:8765/callback?state={query['state']}&code=thecode"
        assert main.main(["x-login", "--config", str(cfg), "--redirected", landed]) == 0
        out, err = capsys.readouterr()
        assert 'access_token = "A1"\nrefresh_token = "R1"' in out
        assert exchanged[0]["code"] == ["thecode"]
        assert "not granted: media offline.access tweet.write users.read" in err
        assert not (tmp_path / "x_login.json").exists()

        assert main.main(["x-login", "--config", str(cfg), "--redirected", landed]) == 2
        assert "no login in progress" in capsys.readouterr().err

        # --listen: the command catches the browser itself and finishes in one run.
        seen = {}

        def receive(redirect_uri, timeout_s=0):
            seen["uri"] = redirect_uri
            state = (tmp_path / "x_login.json").read_text()
            import json

            return f"{redirect_uri}?state={json.loads(state)['state']}&code=code2"

        monkeypatch.setattr(main.x_module, "receive_redirect", receive)
        assert main.main(["x-login", "--config", str(cfg), "--listen"]) == 0
        out = capsys.readouterr().out
        assert seen["uri"] == "http://localhost:8765/callback"
        assert "Waiting at http://localhost:8765/callback" in out
        assert 'access_token = "A1"' in out and exchanged[-1]["code"] == ["code2"]
        assert not (tmp_path / "x_login.json").exists()

    def test_x_without_tokens_is_told_to_log_in(self, tmp_path, capsys, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + '[x]\nclient_id = "CID"\nclient_secret = "CS"\n')
        with pytest.raises(SystemExit) as exc:
            main.main(["run", "--config", str(cfg)])
        assert exc.value.code == 2
        assert "run abovetustin x-login" in capsys.readouterr().err
        snap = Snapshot(T0, 0, ())
        monkeypatch.setattr(main.readsb, "fetch", lambda url, receiver, timeout_s: snap)
        with caplog.at_level(logging.ERROR):
            assert main.main(["check", "--config", str(cfg)]) == 1
        assert "x: [x] has no access_token and refresh_token yet" in caplog.text

    def test_check_reports_the_x_login(self, tmp_path, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + self.X)
        snap = Snapshot(T0, 0, ())
        monkeypatch.setattr(main.readsb, "fetch", lambda url, receiver, timeout_s: snap)
        monkeypatch.setattr(main.XPoster, "login", lambda self: "above_example")
        with caplog.at_level(logging.INFO):
            assert main.main(["check", "--config", str(cfg)]) == 0
        assert not any("bluesky" in r.getMessage() for r in caplog.records)

        def refuse(self):
            raise RuntimeError("HTTP 401: Unauthorized")

        monkeypatch.setattr(main.XPoster, "login", refuse)
        with caplog.at_level(logging.ERROR):
            assert main.main(["check", "--config", str(cfg)]) == 1
        assert "x: the tokens were not accepted: HTTP 401" in caplog.text

    def test_check_reports_the_threads_login(self, tmp_path, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + self.THREADS.replace("\n", '\nimages = "none"\n', 1))
        snap = Snapshot(T0, 0, ())
        monkeypatch.setattr(main.readsb, "fetch", lambda url, receiver, timeout_s: snap)
        monkeypatch.setattr(main.ThreadsPoster, "login", lambda self: "above.example")
        with caplog.at_level(logging.INFO):
            assert main.main(["check", "--config", str(cfg)]) == 0
        assert not any("bluesky" in r.getMessage() for r in caplog.records)

        def refuse(self):
            raise RuntimeError("HTTP 400: Invalid OAuth access token (code 190)")

        monkeypatch.setattr(main.ThreadsPoster, "login", refuse)
        with caplog.at_level(logging.ERROR):
            assert main.main(["check", "--config", str(cfg)]) == 1
        assert "threads: the token was not accepted: HTTP 400" in caplog.text

    def test_live_run_fails_fast_on_bad_login(self, tmp_path, capsys, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + '[bluesky]\nhandle = "a.b"\napp_password = "nope"\n')

        def refuse(self):
            raise RuntimeError("401 Unauthorized")

        monkeypatch.setattr(main.BlueskyPoster, "login", refuse)
        with pytest.raises(SystemExit) as exc:
            main.main(["run", "--config", str(cfg)])
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "Bluesky login as a.b failed: 401 Unauthorized" in err
        assert "nope" not in err

    def test_compose_prints_the_logged_sightings(self, tmp_path, capsys):
        from abovetustin.post import Post
        from abovetustin.post.jsonl import JsonlLog
        from abovetustin.tracker import Sighting

        log_path = tmp_path / "s.jsonl"
        sighting = Sighting(aircraft(800.0, 0), T0, T0, 3)
        JsonlLog(log_path).post(Post(sighting, IMAGE))
        cfg = tmp_path / "c.toml"
        cfg.write_text(
            self.MINIMAL
            + f'[log]\npath = "{log_path}"\n'
            + '[post]\ntemplate = "${flight} ${dist_mi} mi"\nhashtags = ["#ADSB"]\n'
        )
        assert main.main(["compose", "--config", str(cfg), "--last", "5"]) == 0
        out = capsys.readouterr().out
        assert out.startswith(
            "TEST001 0.5 mi #ADSB\n    [20 chars, image: 20260101T000000Z_a1b2c3.png]"
        )

    def test_compose_shows_the_threads_text_when_it_differs(self, tmp_path, capsys):
        from abovetustin.post import Post
        from abovetustin.post.jsonl import JsonlLog
        from abovetustin.tracker import Sighting

        log_path = tmp_path / "s.jsonl"
        JsonlLog(log_path).post(Post(Sighting(aircraft(800.0, 0), T0, T0, 3), IMAGE))
        cfg = tmp_path / "c.toml"
        shared = (
            self.MINIMAL
            + f'[log]\npath = "{log_path}"\n'
            + '[post]\ntemplate = "${flight} ${dist_mi} mi"\nhashtags = ["#ADSB"]\n'
            + 'links = ["adsb.fi"]\n'
            + '[[post.rules]]\ntag = "#Low"\naltitude_max = "2000 ft"\n'
            + '[[post.rules]]\ntag = "#High"\naltitude_min = "30000 ft"\n'
            + '[bluesky]\nhandle = "a.b"\napp_password = "p"\nonly_tagged = ["#High"]\n'
            + self.THREADS
        )
        cfg.write_text(shared)
        assert main.main(["compose", "--config", str(cfg)]) == 0
        out = capsys.readouterr().out
        assert "threads:" not in out  # same text on both, shown once
        cfg.write_text(
            shared + 'template = "${flight} overhead"\nhashtags = []\ntopic_tag = "planespotting"\n'
            'only_tagged = ["#Low"]\n'
        )
        assert main.main(["compose", "--config", str(cfg)]) == 0
        out = capsys.readouterr().out
        # The shared rules still apply to Threads (only the template and hashtags
        # were replaced), so #Low is appended there too.
        assert out == (
            "TEST001 0.5 mi #Low #ADSB\n"
            "    [25 chars, image: 20260101T000000Z_a1b2c3.png, adsb.fi: "
            "https://globe.adsb.fi/?icao=a1b2c3&showTrace=2026-01-01, "
            "not posted to Bluesky: no tag in only_tagged]\n"
            "    threads: TEST001 overhead #Low\n"
            "    adsb.fi: https://globe.adsb.fi/?icao=a1b2c3&showTrace=2026-01-01\n"
            "    [86 chars, topic: planespotting]\n"
        )

    def test_compose_shows_the_links(self, tmp_path, capsys):
        from abovetustin.post import Post
        from abovetustin.post.jsonl import JsonlLog
        from abovetustin.tracker import Sighting

        log_path = tmp_path / "s.jsonl"
        JsonlLog(log_path).post(Post(Sighting(aircraft(800.0, 0), T0, T0, 3)))
        cfg = tmp_path / "c.toml"
        cfg.write_text(
            self.MINIMAL
            + f'[log]\npath = "{log_path}"\n'
            + '[post]\ntemplate = "${flight}"\nlinks = ["adsb.fi"]\n'
        )
        assert main.main(["compose", "--config", str(cfg)]) == 0
        assert capsys.readouterr().out == (
            "TEST001\n    [7 chars, image: none, "
            "adsb.fi: https://globe.adsb.fi/?icao=a1b2c3&showTrace=2026-01-01]\n"
        )

    def test_check_reports_receiver_and_login(self, tmp_path, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + '[bluesky]\nhandle = "a.b"\napp_password = "p"\n')
        snap = snapshots(800.0)[0]
        monkeypatch.setattr(main.readsb, "fetch", lambda url, receiver, timeout_s: snap)
        monkeypatch.setattr(main.BlueskyPoster, "login", lambda self: "did:plc:x")
        with caplog.at_level(logging.INFO, logger="abovetustin"):
            assert main.main(["check", "--config", str(cfg)]) == 0
        assert "receiver: 1 aircraft with positions" in caplog.text
        assert "config ok" in caplog.text

    def test_config_path_comes_from_the_environment(self, tmp_path, capsys, monkeypatch):
        cfg = tmp_path / "docker.toml"
        cfg.write_text(self.MINIMAL)
        monkeypatch.setattr(
            main.readsb, "fetch", lambda url, receiver, timeout_s: snapshots(None)[0]
        )
        monkeypatch.setenv("ABOVETUSTIN_CONFIG", str(cfg))
        assert main.main(["check"]) == 0
        monkeypatch.setenv("ABOVETUSTIN_CONFIG", str(tmp_path / "none.toml"))
        with pytest.raises(SystemExit):
            main.main(["check"])
        assert "none.toml" in capsys.readouterr().err
        monkeypatch.delenv("ABOVETUSTIN_CONFIG")
        assert main.default_config_path() == main.config_module.DEFAULT_PATH

    def test_check_reports_the_browser(self, tmp_path, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + '[render]\nbrowser_channel = ""\n')
        monkeypatch.setattr(
            main.readsb, "fetch", lambda url, receiver, timeout_s: snapshots(None)[0]
        )
        with caplog.at_level(logging.INFO, logger="abovetustin"):
            assert main.main(["check", "--config", str(cfg)]) == 0
        assert "browser: the downloaded chromium launches" in caplog.text

    def test_check_fails_on_a_browser_that_does_not_launch(self, tmp_path, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + '[render]\nbrowser_channel = "chrome"\n')
        monkeypatch.setattr(
            main.readsb, "fetch", lambda url, receiver, timeout_s: snapshots(None)[0]
        )
        monkeypatch.setattr(
            main, "browser_problem", lambda render: "Chromium distribution 'chrome' is not found"
        )
        with caplog.at_level(logging.ERROR, logger="abovetustin"):
            assert main.main(["check", "--config", str(cfg)]) == 1
        assert "browser: chrome does not launch: Chromium distribution" in caplog.text
        assert "browser_channel" in caplog.text

    def test_check_skips_the_browser_when_rendering_is_off(self, tmp_path, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + "[render]\nenabled = false\n")
        monkeypatch.setattr(
            main.readsb, "fetch", lambda url, receiver, timeout_s: snapshots(None)[0]
        )

        def never(render):
            raise AssertionError("browser checked with rendering off")

        monkeypatch.setattr(main, "browser_problem", never)
        with caplog.at_level(logging.INFO, logger="abovetustin"):
            assert main.main(["check", "--config", str(cfg)]) == 0
        assert "browser:" not in caplog.text

    def test_check_fails_on_unreachable_receiver(self, tmp_path, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL)

        def down(url, receiver, timeout_s):
            raise ConnectionError("refused")

        monkeypatch.setattr(main.readsb, "fetch", down)
        with caplog.at_level(logging.ERROR, logger="abovetustin"):
            assert main.main(["check", "--config", str(cfg)]) == 1
        assert "cannot read" in caplog.text and "refused" in caplog.text

    def test_check_fails_on_bad_login(self, tmp_path, caplog, monkeypatch):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + '[bluesky]\nhandle = "a.b"\napp_password = "nope"\n')
        monkeypatch.setattr(
            main.readsb, "fetch", lambda url, receiver, timeout_s: snapshots(None)[0]
        )

        def refuse(self):
            raise RuntimeError("401")

        monkeypatch.setattr(main.BlueskyPoster, "login", refuse)
        with caplog.at_level(logging.ERROR, logger="abovetustin"):
            assert main.main(["check", "--config", str(cfg)]) == 1
        assert "login as a.b failed: 401" in caplog.text and "nope" not in caplog.text

    def test_compose_without_a_log(self, tmp_path, capsys):
        cfg = tmp_path / "c.toml"
        cfg.write_text(self.MINIMAL + f'[log]\npath = "{tmp_path / "none.jsonl"}"\n')
        assert main.main(["compose", "--config", str(cfg)]) == 1
        assert "no sighting log" in capsys.readouterr().err
