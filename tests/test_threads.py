import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from abovetustin.aircraft import Aircraft
from abovetustin.post import HostedImage, Post, threads
from abovetustin.post.template import PostConfig, Rule
from abovetustin.post.threads import ThreadsConfig, ThreadsError, ThreadsPoster, TokenStore
from abovetustin.source.photos import Photo
from abovetustin.tracker import Sighting

T0 = datetime(2026, 1, 2, 4, 2, 31, tzinfo=UTC)
CLOSEST = Aircraft(
    hex="a1b2c3",
    flight="SKW4530",
    registration=None,
    aircraft_type=None,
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
PHOTO = Photo(b"\xff\xd8", "image/jpeg", "https://www.planespotters.net/photo/1/x", "Ruoyang Yan")
POST_CONFIG = PostConfig(
    template="#${flight}: ${dist_mi} mi away at ${alt_ft} ft, ${time}",
    hashtags=("#ADSB",),
    rules=(Rule(tag="#ProbablyLanding", altitude_max_m=762.0),),
    tz=ZoneInfo("America/Los_Angeles"),
)
TEXT = "#SKW4530: 0.2 mi away at 1600 ft, 20:02:31 #ProbablyLanding #ADSB"
MAP = HostedImage("https://cdn.example/map@jpeg", "SKW4530, hex A1B2C3: 0.2 mi away")
PICTURE = HostedImage("https://cdn.example/photo@jpeg", "Photo of SKW4530 by Ruoyang Yan")
API = threads.API


class FakeThreads:
    """Meta's side: records every request and answers like the Graph API.
    Containers are ready after ``pending`` status checks, and, as on the real
    thing, a carousel is refused while any of its items is unfinished."""

    def __init__(self, pending=0, token="tok-config"):
        self.calls = []
        self.pending = pending
        self.finished = set()
        self.token = token
        self.containers = 0
        self.refreshes = 0
        self.fail_refresh = False
        self.block_tags = False
        self.hiccups = 0  # how many more create or publish calls fail transiently

    def __call__(self, method, url, form, timeout_s):
        self.calls.append((method, url, dict(form)))
        if url == threads.REFRESH_URL:
            if self.fail_refresh:
                raise ThreadsError("HTTP 400: token too young")
            self.refreshes += 1
            self.token = f"tok-refreshed-{self.refreshes}"
            return {"access_token": self.token, "token_type": "bearer", "expires_in": 5184000}
        if form.get("access_token") != self.token:
            raise ThreadsError("HTTP 400: Invalid OAuth access token (code 190)")
        if url == f"{API}/me":
            return {"id": "17841400000", "username": "above.example"}
        if url == f"{API}/17841400000/threads" and self.hiccups > 0:
            self.hiccups -= 1
            raise ThreadsError("HTTP 400: Invalid parameter (code 100, subcode 4279004)", 4279004)
        if url == f"{API}/17841400000/threads_publish" and self.hiccups > 0:
            self.hiccups -= 1
            raise ThreadsError(
                "HTTP 400: The requested resource does not exist (code 24, subcode 4279009)",
                4279009,
            )
        if url == f"{API}/17841400000/threads":
            if self.block_tags and "topic_tag" in form:
                raise ThreadsError(
                    "HTTP 400: An unknown error occurred (code 1, subcode 2207051)", 2207051
                )
            if form.get("media_type") == "CAROUSEL":
                if not set(form["children"].split(",")) <= self.finished:
                    raise ThreadsError("HTTP 400: Invalid parameter (code 100, subcode 4279004)")
            self.containers += 1
            return {"id": f"c{self.containers}"}
        if url == f"{API}/17841400000/threads_publish":
            return {"id": "post-" + form["creation_id"]}
        if url.startswith(f"{API}/post-"):
            assert method == "GET" and form["fields"] == "permalink"
            post_id = url.rsplit("/", 1)[-1]
            return {
                "id": post_id,
                "permalink": f"https://www.threads.net/@above.example/post/{post_id}",
            }
        if url.startswith(f"{API}/c"):
            self.pending -= 1
            if self.pending >= 0:
                return {"status": "IN_PROGRESS"}
            self.finished.add(url.rsplit("/", 1)[-1])
            return {"status": "FINISHED"}
        raise AssertionError(f"unexpected {method} {url}")

    def posts(self):
        """The create-container requests, without the token."""
        return [
            {k: v for k, v in form.items() if k != "access_token"}
            for method, url, form in self.calls
            if url == f"{API}/17841400000/threads"
        ]


def make_poster(tmp_path, post_config=POST_CONFIG, fake=None, now=T0, **overrides):
    fake = fake or FakeThreads()
    config = ThreadsConfig(
        access_token="tok-config", token_path=tmp_path / "state" / "threads_token.json", **overrides
    )
    clock = {"now": now}
    slept = []
    poster = ThreadsPoster(
        config, post_config, transport=fake, clock=lambda: clock["now"], sleep=slept.append
    )
    return poster, fake, clock, slept


def test_login_checks_the_token_and_records_the_state(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path)
    assert poster.login() == "above.example"
    assert poster.user_id == "17841400000"
    assert fake.calls == [
        ("GET", f"{API}/me", {"fields": "id,username", "access_token": "tok-config"})
    ]
    state = json.loads((tmp_path / "state" / "threads_token.json").read_text())
    assert state == {
        "source": "tok-config",
        "access_token": "tok-config",
        "first_used": T0.isoformat(),
        "expires_at": None,
    }
    assert oct((tmp_path / "state" / "threads_token.json").stat().st_mode)[-3:] == "600"


def test_bad_token_raises_with_metas_message(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path, fake=FakeThreads(token="something-else"))
    with pytest.raises(ThreadsError, match="Invalid OAuth access token"):
        poster.login()


def test_single_image_post_creates_waits_and_publishes(tmp_path):
    poster, fake, _, slept = make_poster(tmp_path, fake=FakeThreads(pending=2))
    assert poster.post(Post(SIGHTING), [MAP]) == "post-c1"
    assert fake.posts() == [
        {
            "media_type": "IMAGE",
            "image_url": MAP.url,
            "alt_text": MAP.alt,
            "text": TEXT,
            "topic_tag": "ProbablyLanding",
        }
    ]
    kinds = [(m, u.removeprefix(API + "/")) for m, u, _ in fake.calls]
    assert kinds == [
        ("GET", "me"),
        ("POST", "17841400000/threads"),
        ("GET", "c1"),
        ("GET", "c1"),
        ("GET", "c1"),
        ("POST", "17841400000/threads_publish"),
    ]
    assert slept == [threads.READY_POLL_S, threads.READY_POLL_S]
    assert fake.calls[-1][2]["creation_id"] == "c1"


def test_two_images_become_a_carousel(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path)
    assert poster.post(Post(SIGHTING), [MAP, PICTURE]) == "post-c3"
    assert fake.posts() == [
        {
            "media_type": "IMAGE",
            "image_url": MAP.url,
            "alt_text": MAP.alt,
            "is_carousel_item": "true",
        },
        {
            "media_type": "IMAGE",
            "image_url": PICTURE.url,
            "alt_text": PICTURE.alt,
            "is_carousel_item": "true",
        },
        {
            "media_type": "CAROUSEL",
            "children": "c1,c2",
            "text": TEXT,
            "topic_tag": "ProbablyLanding",
        },
    ]


def test_carousel_waits_for_its_items_before_it_is_created(tmp_path):
    # Threads refuses a carousel whose items it has not finished fetching, which
    # is what every two-image post ran into on 2026-12-10.
    poster, fake, _, slept = make_poster(tmp_path, fake=FakeThreads(pending=2))
    assert poster.post(Post(SIGHTING), [MAP, PICTURE]) == "post-c3"
    assert [(m, u.removeprefix(f"{API}/")) for m, u, f in fake.calls[1:]] == [
        ("POST", "17841400000/threads"),
        ("POST", "17841400000/threads"),
        ("GET", "c1"),
        ("GET", "c1"),
        ("GET", "c1"),
        ("GET", "c2"),
        ("POST", "17841400000/threads"),
        ("GET", "c3"),
        ("POST", "17841400000/threads_publish"),
    ]
    assert slept == [threads.READY_POLL_S, threads.READY_POLL_S]


def test_no_images_is_a_text_post(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path)
    poster.post(Post(SIGHTING))
    assert fake.posts() == [{"media_type": "TEXT", "text": TEXT, "topic_tag": "ProbablyLanding"}]


def test_images_none_posts_text_whatever_it_is_given(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path, images="none")
    poster.post(Post(SIGHTING), [MAP])
    assert fake.posts()[0]["media_type"] == "TEXT"


def test_fixed_topic_tag_goes_on_every_post(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path, topic_tag="planespotting")
    poster.post(Post(SIGHTING))
    assert fake.posts()[0]["topic_tag"] == "planespotting"
    plain = replace(POST_CONFIG, hashtags=(), rules=())
    poster, fake, _, _ = make_poster(tmp_path, plain, topic_tag="planespotting")
    poster.post(Post(SIGHTING), [MAP, PICTURE])
    assert fake.posts()[-1]["topic_tag"] == "planespotting"


def test_only_tagged_leaves_out_posts_without_the_tag(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path, only_tagged=frozenset({"#Never"}))
    assert poster.post(Post(SIGHTING), [MAP]) is None
    assert fake.calls == []
    poster, fake, _, _ = make_poster(tmp_path, only_tagged=frozenset({"#ProbablyLanding"}))
    assert poster.post(Post(SIGHTING), [MAP]) == "post-c1"


def test_a_publish_hiccup_is_sent_once_more(tmp_path, caplog):
    # Twice on 2026-12-11 Threads said a container it had just called finished
    # did not exist; the same publish a moment later goes through.
    fake = FakeThreads()
    poster, fake, _, slept = make_poster(tmp_path, fake=fake)
    poster.login()
    poster._container = lambda text, images, tag: "c1"  # noqa: SLF001 - skip straight to publishing
    fake.hiccups = 1
    with caplog.at_level(logging.WARNING, logger="abovetustin.post.threads"):
        assert poster.post(Post(SIGHTING), []) == "post-c1"
    publishes = [c for c in fake.calls if c[1].endswith("threads_publish")]
    assert len(publishes) == 2
    assert slept == [threads.RETRY_WAIT_S]
    assert [r.getMessage() for r in caplog.records] == [
        "Threads hiccup, sending once more in 5 s: HTTP 400: The requested resource does not "
        "exist (code 24, subcode 4279009)"
    ]


def test_a_carousel_hiccup_is_sent_once_more_with_the_same_items(tmp_path):
    # The 21:59 failure on 2026-12-11: a carousel refused although its items
    # were finished, and accepted when built again from the same items.
    fake = FakeThreads()
    poster, fake, _, slept = make_poster(tmp_path, fake=fake)
    poster.login()
    fake.calls.clear()
    # Items are created first; the hiccup must land on the carousel itself.
    real = fake.__call__

    def flaky(method, url, form, timeout_s):
        if form.get("media_type") == "CAROUSEL" and not getattr(flaky, "done", False):
            flaky.done = True
            raise ThreadsError("HTTP 400: Invalid parameter (code 100, subcode 4279004)", 4279004)
        return real(method, url, form, timeout_s)

    poster._transport = flaky  # noqa: SLF001
    assert poster.post(Post(SIGHTING), [MAP, PICTURE]) == "post-c3"
    carousels = [f for m, u, f in fake.calls if f.get("media_type") == "CAROUSEL"]
    assert len(carousels) == 1  # the refused attempt never reached the fake's record
    assert carousels[0]["children"] == "c1,c2"
    assert slept == [threads.RETRY_WAIT_S]


def test_a_second_hiccup_fails_the_post(tmp_path):
    fake = FakeThreads()
    poster, fake, _, _ = make_poster(tmp_path, fake=fake)
    fake.hiccups = 2
    with pytest.raises(ThreadsError, match="subcode 4279004"):
        poster.post(Post(SIGHTING), [])


def test_a_blocked_topic_tag_is_dropped_and_left_off_for_a_while(tmp_path, caplog):
    # Threads blocked the account from topic tagging on 2026-12-11 (subcode
    # 2207051); the post must still go out, and the tag rests before another try.
    fake = FakeThreads()
    fake.block_tags = True
    poster, fake, clock, _ = make_poster(tmp_path, fake=fake, topic_tag="planespotting")
    with caplog.at_level(logging.WARNING, logger="abovetustin.post.threads"):
        assert poster.post(Post(SIGHTING), [MAP]) == "post-c1"
    assert [p.get("topic_tag") for p in fake.posts()] == ["planespotting", None]
    assert [r.getMessage() for r in caplog.records] == [
        "Threads blocked the topic tag planespotting, posting without one for 6 hours: "
        "HTTP 400: An unknown error occurred (code 1, subcode 2207051)"
    ]
    # The next post does not even try the tag ...
    assert poster.post(Post(SIGHTING), []) == "post-c2"
    assert "topic_tag" not in fake.posts()[-1]
    # ... until the rest is over, when it goes back on.
    fake.block_tags = False
    clock["now"] = T0 + threads.TAG_RETRY
    assert poster.post(Post(SIGHTING), []) == "post-c3"
    assert fake.posts()[-1]["topic_tag"] == "planespotting"


def test_a_blocked_carousel_tag_reuses_the_items(tmp_path):
    fake = FakeThreads()
    fake.block_tags = True
    poster, fake, _, _ = make_poster(tmp_path, fake=fake, topic_tag="planespotting")
    assert poster.post(Post(SIGHTING), [MAP, PICTURE]) == "post-c3"
    carousels = [p for p in fake.posts() if p["media_type"] == "CAROUSEL"]
    assert [c.get("topic_tag") for c in carousels] == ["planespotting", None]
    assert {c["children"] for c in carousels} == {"c1,c2"}


def test_other_errors_with_a_tag_still_fail(tmp_path):
    fake = FakeThreads(pending=1000)
    poster, _, _, _ = make_poster(tmp_path, fake=fake, topic_tag="planespotting")
    with pytest.raises(ThreadsError, match="did not finish building"):
        poster.post(Post(SIGHTING), [MAP])


def test_error_subcode_is_read_from_the_reply():
    body = '{"error":{"message":"An unknown error occurred","code":1,"error_subcode":2207051}}'
    assert threads.error_subcode(body) == 2207051
    assert threads.error_subcode('{"error":{"message":"x","code":100}}') is None
    assert threads.error_subcode("not json") is None


def test_topic_tag_can_be_turned_off_and_is_absent_without_a_tag(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path, topic_tag=False)
    poster.post(Post(SIGHTING))
    assert "topic_tag" not in fake.posts()[0]
    plain = replace(POST_CONFIG, hashtags=(), rules=())
    poster, fake, _, _ = make_poster(tmp_path, plain)
    poster.post(Post(SIGHTING))
    assert "topic_tag" not in fake.posts()[0]
    assert fake.posts()[0]["text"] == "#SKW4530: 0.2 mi away at 1600 ft, 20:02:31"


def test_topic_tag_prefers_a_rule_tag_over_the_standing_hashtag():
    cfg = replace(POST_CONFIG, hashtags=("#ADSB",), rules=(Rule(tag="#Never", altitude_max_m=1.0),))
    assert threads.topic_tag(Post(SIGHTING), cfg, "x #ADSB") == "ADSB"
    assert threads.topic_tag(Post(SIGHTING), POST_CONFIG, "x #ADSB") == "ADSB"
    assert threads.topic_tag(Post(SIGHTING), POST_CONFIG, "x #ProbablyLanding #ADSB") == (
        "ProbablyLanding"
    )


def test_links_are_written_out_under_the_text(tmp_path):
    cfg = replace(POST_CONFIG, links=("adsb.fi", "flightaware"), photo="after")
    poster, fake, _, _ = make_poster(tmp_path, cfg)
    poster.post(Post(SIGHTING, photo=PHOTO))
    assert fake.posts()[0]["text"] == (
        TEXT + "\nadsb.fi: https://globe.adsb.fi/?icao=a1b2c3&showTrace=2026-01-02"
        "\nFlightAware: https://www.flightaware.com/live/flight/SKW4530"
        "\nphoto: Ruoyang Yan: https://www.planespotters.net/photo/1/x"
    )


def test_links_keep_their_room_within_the_limit(tmp_path):
    cfg = replace(POST_CONFIG, template="${flight} " + "x" * 425, links=("adsb.fi",))
    poster, fake, _, _ = make_poster(tmp_path, cfg)
    poster.post(Post(SIGHTING))
    text = fake.posts()[0]["text"]
    assert len(text) <= threads.MAX_LENGTH
    assert text.endswith("\nadsb.fi: https://globe.adsb.fi/?icao=a1b2c3&showTrace=2026-01-02")
    assert "#ADSB" not in text


def test_skipped_post_is_not_sent(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path)
    assert poster.post(Post(SIGHTING, skipped_by="post.rules[0]"), [MAP]) is None
    assert fake.calls == []


def test_container_error_is_reported(tmp_path):
    fake = FakeThreads()
    poster, _, _, _ = make_poster(tmp_path, fake=fake)

    def failing(method, url, form, timeout_s):
        if url.startswith(f"{API}/c"):
            return {"status": "ERROR", "error_message": "Image fetch failed"}
        return fake(method, url, form, timeout_s)

    poster._transport = failing
    with pytest.raises(ThreadsError, match="could not build the post: Image fetch failed"):
        poster.post(Post(SIGHTING), [MAP])


def test_gives_up_waiting_for_a_container(tmp_path):
    poster, fake, _, slept = make_poster(tmp_path, fake=FakeThreads(pending=1000))
    with pytest.raises(ThreadsError, match="did not finish building the post in 60 s"):
        poster.post(Post(SIGHTING), [MAP])
    assert sum(slept) == threads.READY_TIMEOUT_S


class TestTokenRefresh:
    def test_not_refreshed_while_new(self, tmp_path):
        poster, fake, clock, _ = make_poster(tmp_path)
        poster.login()
        clock["now"] = T0 + timedelta(days=1, hours=23)
        poster.post(Post(SIGHTING))
        assert fake.refreshes == 0

    def test_refreshed_after_two_days_of_use_and_kept(self, tmp_path):
        poster, fake, clock, _ = make_poster(tmp_path)
        poster.login()
        clock["now"] = T0 + timedelta(days=2)
        poster.post(Post(SIGHTING))
        assert fake.refreshes == 1
        assert fake.calls[1] == (
            "GET",
            threads.REFRESH_URL,
            {"grant_type": "th_refresh_token", "access_token": "tok-config"},
        )
        assert poster.token == "tok-refreshed-1"
        assert fake.posts()[0] == {
            "media_type": "TEXT",
            "text": TEXT,
            "topic_tag": "ProbablyLanding",
        }
        state = json.loads((tmp_path / "state" / "threads_token.json").read_text())
        assert state["access_token"] == "tok-refreshed-1"
        assert state["expires_at"] == (clock["now"] + timedelta(seconds=5184000)).isoformat()
        # A new process picks the refreshed token up from the file.
        again, _, clock2, _ = make_poster(tmp_path, fake=fake, now=clock["now"])
        again.login()
        assert again.token == "tok-refreshed-1" and fake.refreshes == 1
        # ... and refreshes it again two weeks before it expires.
        clock2["now"] = clock["now"] + timedelta(days=46, minutes=1)
        again.post(Post(SIGHTING))
        assert fake.refreshes == 2 and again.token == "tok-refreshed-2"

    def test_a_new_config_token_starts_over(self, tmp_path):
        store = TokenStore(tmp_path / "state" / "threads_token.json")
        state = store.load("tok-config", T0)
        store.save(replace(state, access_token="tok-refreshed-9", expires_at=T0))
        assert store.load("tok-config", T0).access_token == "tok-refreshed-9"
        fresh = store.load("tok-other", T0)
        assert (fresh.access_token, fresh.first_used, fresh.expires_at) == ("tok-other", T0, None)

    def test_a_damaged_state_file_starts_over(self, tmp_path):
        path = tmp_path / "state" / "threads_token.json"
        path.parent.mkdir()
        path.write_text("{not json")
        assert TokenStore(path).load("tok-config", T0).access_token == "tok-config"
        path.write_text('{"source": "tok-config", "access_token": 5}')
        assert TokenStore(path).load("tok-config", T0).access_token == "tok-config"

    def test_failed_refresh_is_logged_and_retried_later(self, tmp_path, caplog):
        fake = FakeThreads()
        fake.fail_refresh = True
        poster, _, clock, _ = make_poster(tmp_path, fake=fake)
        poster.login()
        clock["now"] = T0 + timedelta(days=3)
        with caplog.at_level(logging.WARNING, logger="abovetustin.post.threads"):
            poster.post(Post(SIGHTING))
            poster.post(Post(SIGHTING))
        assert [r.getMessage() for r in caplog.records] == [
            "Threads token refresh failed, will try again later: HTTP 400: token too young"
        ]
        assert poster.token == "tok-config"
        refresh_attempts = [c for c in fake.calls if c[1] == threads.REFRESH_URL]
        assert len(refresh_attempts) == 1
        clock["now"] += threads.REFRESH_RETRY
        fake.fail_refresh = False
        poster.post(Post(SIGHTING))
        assert poster.token == "tok-refreshed-1"


def test_permalink_is_fetched_from_the_post(tmp_path):
    poster, fake, _, _ = make_poster(tmp_path)
    poster.login()
    assert poster.permalink("post-c1") == "https://www.threads.net/@above.example/post/post-c1"
    method, url, form = fake.calls[-1]
    assert (method, url, form["fields"]) == ("GET", f"{API}/post-c1", "permalink")


def test_describe_error():
    body = json.dumps(
        {"error": {"message": "Invalid parameter", "type": "OAuthException", "code": 100}}
    )
    assert threads.describe_error(400, body) == "HTTP 400: Invalid parameter (code 100)"
    body = json.dumps({"error": {"message": "x", "code": 190, "error_subcode": 463}})
    assert threads.describe_error(400, body) == "HTTP 400: x (code 190, subcode 463)"
    assert threads.describe_error(502, "<html>") == "HTTP 502"
