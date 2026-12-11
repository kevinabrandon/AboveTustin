import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from abovetustin.aircraft import Aircraft
from abovetustin.post import Post, x
from abovetustin.post.template import PostConfig, Rule
from abovetustin.post.x import XConfig, XError, XPoster
from abovetustin.render import MapImage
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
MAP = MapImage(b"\xff\xd8map", "image/jpeg", 1280, 720)
PHOTO = Photo(b"\x89PNGpic", "image/png", "https://www.planespotters.net/photo/1/x", "Ruoyang Yan")
POST_CONFIG = PostConfig(
    template="#${flight}: ${dist_mi} mi away at ${alt_ft} ft, ${time}",
    hashtags=("#ADSB",),
    rules=(Rule(tag="#ProbablyLanding", altitude_max_m=762.0),),
    tz=ZoneInfo("America/Los_Angeles"),
    links=("adsb.fi",),
    photo="after",
)
TEXT = "#SKW4530: 0.2 mi away at 1600 ft, 20:02:31 #ProbablyLanding #ADSB"
ALT = (
    "SKW4530, hex A1B2C3: 0.2 mi away at 1,600 ft, 59.7° above the horizon, heading SW at 132 mph, "
    "20:02:31"
)
CONFIG = XConfig("K", "KS", "T", "TS")
API = x.API


class FakeX:
    """X's side: records every request and answers like the API, after
    checking that each one is signed as the account."""

    def __init__(self):
        self.calls = []
        self.media = 0
        self.refuse = None

    def __call__(self, method, url, headers, body, timeout_s):
        auth = headers["Authorization"]
        assert auth.startswith("OAuth ") and 'oauth_consumer_key="K"' in auth
        assert 'oauth_token="T"' in auth and "oauth_signature=" in auth
        assert headers["User-Agent"].startswith("abovetustin/")
        self.calls.append((method, url, headers, body))
        if self.refuse:
            raise XError(self.refuse)
        if url == f"{API}/users/me":
            return {"data": {"id": "12", "name": "Above", "username": "above_example"}}
        if url == f"{API}/media/upload":
            assert headers["Content-Type"].startswith("multipart/form-data; boundary=")
            self.media += 1
            return {"data": {"id": f"m{self.media}", "media_key": f"3_m{self.media}", "size": 7}}
        if url == f"{API}/media/metadata":
            assert headers["Content-Type"] == "application/json"
            return {"data": {"id": json.loads(body)["id"], "associated_metadata": {}}}
        if url == f"{API}/tweets":
            assert headers["Content-Type"] == "application/json"
            return {"data": {"id": "1890", "text": json.loads(body)["text"]}}
        raise AssertionError(url)

    def bodies(self, path):
        return [json.loads(b) for m, u, h, b in self.calls if u == f"{API}/{path}"]


def poster(config=CONFIG, post_config=POST_CONFIG):
    fake = FakeX()
    return XPoster(config, post_config, transport=fake, nonce=lambda: "n", clock=lambda: 1.0), fake


def test_login_reads_the_account():
    p, fake = poster()
    assert p.login() == "above_example"
    assert [c[:2] for c in fake.calls] == [("GET", f"{API}/users/me")]
    assert fake.calls[0][3] is None


def test_bad_keys_raise_with_xs_message():
    p, fake = poster()
    fake.refuse = "HTTP 401: Unauthorized"
    with pytest.raises(XError, match="401"):
        p.login()


def test_post_uploads_the_map_with_alt_text_and_no_links():
    p, fake = poster()
    assert p.post(Post(SIGHTING, MAP, PHOTO)) == "1890"
    assert [c[:2] for c in fake.calls] == [
        ("POST", f"{API}/media/upload"),
        ("POST", f"{API}/media/metadata"),
        ("POST", f"{API}/tweets"),
    ]
    upload = fake.calls[0][3]
    assert b'name="media_category"\r\n\r\ntweet_image' in upload
    assert (
        b'name="media"; filename="image.jpeg"\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8map'
        in upload
    )
    assert fake.bodies("media/metadata") == [{"id": "m1", "metadata": {"alt_text": {"text": ALT}}}]
    assert fake.bodies("tweets") == [{"text": TEXT, "media": {"media_ids": ["m1"]}}]


def test_links_on_writes_them_out_and_brings_the_photo():
    p, fake = poster(XConfig("K", "KS", "T", "TS", links=True))
    p.post(Post(SIGHTING, MAP, PHOTO))
    assert fake.media == 2
    assert b'filename="image.png"\r\nContent-Type: image/png\r\n\r\n\x89PNGpic' in fake.calls[2][3]
    (body,) = fake.bodies("tweets")
    assert body["media"] == {"media_ids": ["m1", "m2"]}
    assert body["text"] == (
        TEXT
        + "\nadsb.fi: https://globe.adsb.fi/?icao=a1b2c3&showTrace=2026-01-02"
        + "\nphoto: Ruoyang Yan: https://www.planespotters.net/photo/1/x"
    )


def test_links_count_as_t_co_links_within_the_limit():
    long_config = PostConfig(
        template="x" * 245, hashtags=("#ADSB",), rules=(), tz=None, links=("adsb.fi",)
    )
    text = x.compose_text(Post(SIGHTING, MAP), long_config, links=True)
    body, footer = text.split("\n", 1)
    assert body == "x" * 245  # the hashtag no longer fits beside a 23-character link
    assert footer.startswith("adsb.fi: https://")
    assert len(body) + len("\nadsb.fi: ") + x.URL_LENGTH <= x.MAX_LENGTH


def test_alt_text_can_be_turned_off():
    p, fake = poster(XConfig("K", "KS", "T", "TS", alt_text=False))
    p.post(Post(SIGHTING, MAP))
    assert [c[1] for c in fake.calls] == [f"{API}/media/upload", f"{API}/tweets"]


def test_no_image_is_a_text_post():
    p, fake = poster()
    p.post(Post(SIGHTING))
    assert fake.bodies("tweets") == [{"text": TEXT}]


def test_only_tagged_leaves_out_posts_without_the_tag():
    p, fake = poster(XConfig("K", "KS", "T", "TS", only_tagged=frozenset({"#Military"})))
    assert p.post(Post(SIGHTING, MAP)) is None
    assert fake.calls == []
    p, fake = poster(XConfig("K", "KS", "T", "TS", only_tagged=frozenset({"#ProbablyLanding"})))
    assert p.post(Post(SIGHTING, MAP)) == "1890"


def test_skipped_post_is_not_sent():
    p, fake = poster()
    assert p.post(Post(SIGHTING, MAP, skipped_by="rule 3")) is None
    assert fake.calls == []


def test_upload_error_stops_the_post():
    p, fake = poster()
    fake.refuse = "HTTP 402: Payment Required: Insufficient credits"
    with pytest.raises(XError, match="402"):
        p.post(Post(SIGHTING, MAP))
    assert len(fake.calls) == 1


def test_long_alt_text_is_cut_to_xs_limit():
    p, fake = poster()
    p._upload(b"\xff\xd8", "a" * 1200)
    assert len(fake.bodies("media/metadata")[0]["metadata"]["alt_text"]["text"]) == 1000


def test_signature_matches_the_published_example():
    # The worked example in X's "Creating a signature" guide.
    header = x.authorization(
        "POST",
        "https://api.x.com/1.1/statuses/update.json?include_entities=true",
        "xvz1evFS4wEEPTGEFPHBog",
        "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
        "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb",
        "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE",
        nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg",
        timestamp=1318622958,
        form={"status": "Hello Ladies + Gentlemen, a signed OAuth request!"},
    )
    assert 'oauth_signature="Ls93hJiZbQ3akF3HF3x1Bz8%2FzU4%3D"' in header
    assert header.startswith('OAuth oauth_consumer_key="xvz1evFS4wEEPTGEFPHBog", oauth_nonce=')
    assert 'oauth_version="1.0"' in header


def test_percent_encoding_is_rfc_3986():
    assert x.percent("Ladies + Gentlemen!~") == "Ladies%20%2B%20Gentlemen%21~"


def test_multipart_body_has_the_fields_and_the_file():
    body, content_type = x.multipart({"media_category": "tweet_image"}, "media", "image/jpeg", b"1")
    boundary = content_type.split("boundary=", 1)[1]
    assert body.startswith(f"--{boundary}\r\n".encode())
    assert body.endswith(f"\r\n--{boundary}--\r\n".encode())
    assert body.count(f"--{boundary}".encode()) == 3


def test_describe_error():
    assert x.describe_error(401, '{"title":"Unauthorized","detail":"Unauthorized"}') == (
        "HTTP 401: Unauthorized"
    )
    assert (
        x.describe_error(
            403, '{"title":"Forbidden","detail":"Your client app is not configured","status":403}'
        )
        == "HTTP 403: Forbidden: Your client app is not configured"
    )
    assert x.describe_error(400, '{"errors":[{"message":"media_ids: bad","code":44}]}') == (
        "HTTP 400: media_ids: bad"
    )
    assert x.describe_error(502, "<html>") == "HTTP 502"
    assert x.describe_error(500, "[]") == "HTTP 500"
