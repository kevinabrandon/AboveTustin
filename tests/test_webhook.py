import logging
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from abovetustin.aircraft import Aircraft
from abovetustin.post import Post, webhook
from abovetustin.post.template import PostConfig, Rule
from abovetustin.post.webhook import WebhookConfig, WebhookPoster
from abovetustin.route import Airport, Route
from abovetustin.tracker import Sighting

PACIFIC = ZoneInfo("America/Los_Angeles")
T0 = datetime(2026, 1, 2, 4, 2, 31, tzinfo=UTC)  # 20:02:31 the evening before in LA
CLOSEST = Aircraft(
    hex="a1b2c3",
    flight="SKW4530",
    registration="N456SW",
    aircraft_type="CRJ2",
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
    observed_at=T0,
)
SIGHTING = Sighting(CLOSEST, T0 - timedelta(seconds=12), T0 + timedelta(seconds=9), 22)
POST_CONFIG = PostConfig(
    template="#${flight} : ${dist_mi} mi away @ ${alt_ft} ft",
    rules=(
        Rule(tag="#LowAndSlow", altitude_max_m=1000.0),
        Rule(tag="#FastMover", speed_min_m_per_s=200.0),
    ),
    tz=PACIFIC,
)
CLOCK = WebhookConfig(
    name="clock",
    url="http://display.example/show?text=${text}&color=00ff28&speed=25",
    template="${flight} ${type} ${alt_ft}ft ${heading} ${el}°",
)


class TestRenderUrl:
    def test_text_is_rendered_and_encoded(self):
        url = webhook.render_url(CLOCK, Post(SIGHTING), POST_CONFIG)
        assert url == (
            "http://display.example/show?text=SKW4530%20CRJ2%201600ft%20SW%2059.7%C2%B0"
            "&color=00ff28&speed=25"
        )

    def test_default_template_is_the_post_template(self):
        plain = replace(CLOCK, template=None)
        url = webhook.render_url(plain, Post(SIGHTING), POST_CONFIG)
        assert url.startswith("http://display.example/show?text=%23SKW4530%20%3A%200.2%20mi%20away")

    def test_rules_choose_the_text_when_they_hold(self):
        with_route = replace(
            CLOCK,
            template="${flight} ${alt_ft}ft",
            rules=(
                Rule(altitude_max_m=100.0, template="low ${flight}"),  # does not hold: 1,600 ft
                Rule(route_known=True, template="${flight} ${route} ${alt_ft}ft"),
            ),
        )
        route = Route(
            "SKW4530",
            (
                Airport("KSMF", "SMF", "Sacramento", "Sacramento", 38.6954, -121.591),
                Airport("KSNA", "SNA", "John Wayne", "Santa Ana", 33.6757, -117.868),
            ),
        )
        url = webhook.render_url(with_route, Post(replace(SIGHTING, route=route)), POST_CONFIG)
        assert url.startswith("http://display.example/show?text=SKW4530%20SMF-SNA%201600ft&")
        # no rule holds: the webhook's own template
        url = webhook.render_url(with_route, Post(SIGHTING), POST_CONFIG)
        assert url.startswith("http://display.example/show?text=SKW4530%201600ft&")

    def test_post_variables_in_the_url_and_unknowns(self):
        hook = WebhookConfig(
            name="x", url="http://h.example/${flight}/${squawk}?t=${text}&r=${route}"
        )
        unknown_squawk = replace(SIGHTING, closest=replace(CLOSEST, squawk=None))
        url = webhook.render_url(hook, Post(unknown_squawk), POST_CONFIG)
        assert url.startswith("http://h.example/SKW4530/%3F?t=")
        assert url.endswith("&r=%3F")


class TestShouldFire:
    def test_every_posted_sighting_by_default(self):
        assert webhook.should_fire(CLOCK, Post(SIGHTING), POST_CONFIG)

    def test_never_for_a_skipped_post(self):
        assert not webhook.should_fire(
            CLOCK, Post(SIGHTING, skipped_by="post.rules[0]"), POST_CONFIG
        )

    def test_only_tagged_uses_the_rules(self):
        low = replace(CLOCK, only_tagged=frozenset({"#LowAndSlow"}))
        fast = replace(CLOCK, only_tagged=frozenset({"#FastMover"}))
        either = replace(CLOCK, only_tagged=frozenset({"#LowAndSlow", "#FastMover"}))
        assert webhook.should_fire(low, Post(SIGHTING), POST_CONFIG)
        assert not webhook.should_fire(fast, Post(SIGHTING), POST_CONFIG)
        assert webhook.should_fire(either, Post(SIGHTING), POST_CONFIG)

    def test_hours_in_local_time_with_wrap(self):
        daytime = replace(CLOCK, hours=(time(8, 0), time(22, 0)))
        night = replace(CLOCK, hours=(time(22, 0), time(8, 0)))
        assert webhook.should_fire(daytime, Post(SIGHTING), POST_CONFIG)  # 20:02 local
        assert not webhook.should_fire(night, Post(SIGHTING), POST_CONFIG)
        late = replace(SIGHTING, closest=replace(CLOSEST, observed_at=T0 + timedelta(hours=3)))
        assert webhook.should_fire(night, Post(late), POST_CONFIG)  # 23:02 local


class FakeSend:
    def __init__(self, status=200, error=None):
        self.status = status
        self.error = error
        self.calls = []

    def __call__(self, method, url, timeout_s):
        self.calls.append((method, url, timeout_s))
        if self.error:
            raise self.error
        return self.status


class TestPoster:
    def test_sends_in_the_background_in_order(self, caplog):
        send = FakeSend()
        poster = WebhookPoster(CLOCK, POST_CONFIG, send)
        with caplog.at_level(logging.INFO):
            poster.post(Post(SIGHTING))
            poster.post(Post(replace(SIGHTING, closest=replace(CLOSEST, flight="SKW1"))))
            poster.post(Post(SIGHTING, skipped_by="post.rules[1]"))
            poster.close(timeout_s=5)
        assert [m for m, _, _ in send.calls] == ["POST", "POST"]
        assert "text=SKW4530" in send.calls[0][1] and "text=SKW1" in send.calls[1][1]
        assert send.calls[0][2] == 30.0
        assert "webhook clock: 200 text=SKW4530 CRJ2 1600ft SW 59.7°" in caplog.text

    def test_failures_are_logged_not_raised(self, caplog):
        poster = WebhookPoster(CLOCK, POST_CONFIG, FakeSend(error=OSError("refused")))
        with caplog.at_level(logging.WARNING):
            poster.post(Post(SIGHTING))
            poster.close(timeout_s=5)
        assert "webhook clock failed: refused" in caplog.text

    def test_non_2xx_is_a_warning(self, caplog):
        poster = WebhookPoster(CLOCK, POST_CONFIG, FakeSend(status=404))
        with caplog.at_level(logging.WARNING):
            poster.post(Post(SIGHTING))
            poster.close(timeout_s=5)
        assert "webhook clock answered 404" in caplog.text

    def test_reports_its_name_for_the_manifest_once_queued(self):
        poster = WebhookPoster(CLOCK, POST_CONFIG, FakeSend())
        assert poster.post(Post(SIGHTING)) == {"clock": True}
        assert poster.post(Post(SIGHTING, skipped_by="post.rules[1]")) is None
        poster.close(timeout_s=5)

    def test_get_method_and_timeout_travel(self):
        send = FakeSend()
        poster = WebhookPoster(replace(CLOCK, method="GET", timeout_s=5.0), POST_CONFIG, send)
        poster.post(Post(SIGHTING))
        poster.close(timeout_s=5)
        assert send.calls[0][0] == "GET" and send.calls[0][2] == 5.0


def test_send_request_posts_an_empty_body(monkeypatch):
    seen = {}

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout):
        seen["method"], seen["data"], seen["timeout"] = request.get_method(), request.data, timeout
        seen["length"] = request.get_header("Content-length")
        return Response()

    monkeypatch.setattr(webhook, "urlopen", urlopen)
    assert webhook.send_request("POST", "http://h.example/x", 3.0) == 200
    assert (seen["method"], seen["data"], seen["timeout"], seen["length"]) == (
        "POST",
        b"",
        3.0,
        "0",
    )
    webhook.send_request("GET", "http://h.example/x", 3.0)
    assert seen["method"] == "GET" and seen["data"] is None
