from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from abovetustin.aircraft import Aircraft
from abovetustin.post import HostedImage, Post, bluesky
from abovetustin.post.template import PostConfig, Rule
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
IMAGE = MapImage(b"\x89PNG", "image/png", 1280, 720)
PHOTO = Photo(
    b"\xff\xd8photo",
    "image/jpeg",
    "https://www.planespotters.net/photo/1/x",
    "Ruoyang Yan",
    420,
    280,
)
POST_CONFIG = PostConfig(
    template="${flight}: ${dist_mi} mi away at ${alt_ft} ft, ${time}",
    hashtags=("#ADSB",),
    rules=(Rule(tag="#ProbablyLanding", altitude_max_m=762.0),),
    tz=ZoneInfo("America/Los_Angeles"),
)
CDN = "https://cdn.bsky.app/img/feed_fullsize/plain/did:plc:fake/"


class TestRichText:
    def test_hashtags_become_tag_facets_and_text_is_preserved(self):
        builder = bluesky.rich_text("SKW4530 over the house #ProbablyLanding #ADSB, done")
        assert builder.build_text() == "SKW4530 over the house #ProbablyLanding #ADSB, done"
        facets = builder.build_facets()
        # "#ADSB," is not a tag because of the trailing comma; v1 never emitted those.
        assert [f.features[0].tag for f in facets] == ["ProbablyLanding"]

    def test_lone_hash_and_all_digit_tags_are_text(self):
        assert bluesky.rich_text("# 1 #2 #22").build_facets() == []
        tags = [
            f.features[0].tag for f in bluesky.rich_text("#x1 #2CloseForComfort").build_facets()
        ]
        assert tags == ["x1", "2CloseForComfort"]


class FakeClient:
    """Enough of atproto's Client: login, blob upload and send_post. Each
    uploaded blob gets a made-up CID, so a send_post call is recorded with the
    bytes behind each embedded image, its alt text and its aspect ratio."""

    def __init__(self, service):
        self.service = service
        self.calls = []
        self.blobs = {}
        self.com = _Namespace(atproto=_Namespace(repo=_Namespace(create_record=self.create_record)))

    def create_record(self, data):
        self.calls.append(("create_record", data.collection, data.rkey, dict(data.record)))

        class Created:
            uri = f"at://did:plc:fake/{data.collection}/{data.rkey}"
            cid = "bafyreirecord"

        return Created()

    def login(self, handle, password):
        self.calls.append(("login", handle, password))

        class Profile:
            did = "did:plc:fake"

        return Profile()

    def upload_blob(self, data):
        from atproto_client.models.blob_ref import BlobRef, IpldLink

        cid = f"bafkreiblob{len(self.blobs) + 1}"
        self.blobs[cid] = data

        class Response:
            blob = BlobRef(mime_type="image/jpeg", size=len(data), ref=IpldLink(link=cid))

        return Response()

    def send_post(self, text, embed=None):
        self.body = text
        images = []
        for image in embed.images if embed is not None else []:
            ratio = (
                (image.aspect_ratio.width, image.aspect_ratio.height)
                if image.aspect_ratio
                else None
            )
            images.append((self.blobs[image.image.ref.link], image.alt, ratio))
        self.calls.append(("send_post", text.build_text(), images))

        class Record:
            uri = "at://did:plc:fake/app.bsky.feed.post/3k"
            cid = "bafyreipost"

        return Record()


class _Namespace:
    def __init__(self, **attrs):
        self.__dict__.update(attrs)


def links_in(body):
    """(url, linked text) per link facet; facet indices are UTF-8 byte offsets."""
    raw = body.build_text().encode()
    return [
        (f.features[0].uri, raw[f.index.byte_start : f.index.byte_end].decode())
        for f in body.build_facets()
        if hasattr(f.features[0], "uri")
    ]


def make_poster(post_config=POST_CONFIG, **overrides):
    clients = []

    def factory(service):
        client = FakeClient(service)
        clients.append(client)
        return client

    config = bluesky.BlueskyConfig(
        handle="above.example.com", app_password="xxxx-xxxx", **overrides
    )
    return bluesky.BlueskyPoster(config, post_config, client_factory=factory), clients


def test_post_url_names_the_handle_and_the_record_key():
    poster, _ = make_poster()
    assert (
        poster.post_url("at://did:plc:fake/app.bsky.feed.post/3k")
        == "https://bsky.app/profile/above.example.com/post/3k"
    )
    assert poster.post_url("") == ""


class TestManifestRecord:
    POSTS = {
        "bluesky": "https://bsky.app/profile/above.example.com/post/3k",
        "threads": "https://www.threads.net/@above/post/C1",
        "x": True,
        "clock": True,
    }

    def test_goes_to_the_collection_under_the_sighting_id_with_the_urls(self):
        poster, clients = make_poster(manifest_collection="io.example.sighting")
        uri = poster.publish_manifest(Post(SIGHTING, IMAGE), self.POSTS)
        assert uri == f"at://did:plc:fake/io.example.sighting/{SIGHTING.id}"
        kind, collection, rkey, record = clients[0].calls[-1]
        assert (kind, collection, rkey) == ("create_record", "io.example.sighting", SIGHTING.id)
        assert record == {
            "$type": "io.example.sighting",
            "id": SIGHTING.id,
            "observedAt": SIGHTING.closest.observed_at.isoformat(),
            "posts": {
                "bluesky": "https://bsky.app/profile/above.example.com/post/3k",
                "threads": "https://www.threads.net/@above/post/C1",
            },
        }

    def test_logs_in_first_when_it_must(self):
        poster, clients = make_poster(manifest_collection="io.example.sighting")
        poster.publish_manifest(Post(SIGHTING), self.POSTS)
        assert [c[0] for c in clients[0].calls] == ["login", "create_record"]

    def test_nothing_without_a_collection_or_a_url(self):
        poster, clients = make_poster()
        assert poster.publish_manifest(Post(SIGHTING), self.POSTS) is None
        poster, clients = make_poster(manifest_collection="io.example.sighting")
        assert poster.publish_manifest(Post(SIGHTING), {"clock": True, "x": False}) is None
        assert clients == []


def test_login_uses_handle_and_app_password():
    poster, clients = make_poster()
    assert poster.login() == "did:plc:fake"
    assert poster.did == "did:plc:fake"
    assert clients[0].service == "https://bsky.social"
    assert clients[0].calls == [("login", "above.example.com", "xxxx-xxxx")]


def test_post_with_image_attaches_it_with_summary_alt_text():
    poster, clients = make_poster()
    published = poster.post(Post(SIGHTING, IMAGE))
    kind, text, images = clients[0].calls[-1]
    assert kind == "send_post"
    assert text == "SKW4530: 0.2 mi away at 1600 ft, 20:02:31 #ProbablyLanding #ADSB"
    [(image, alt, ratio)] = images
    assert image == b"\x89PNG"
    assert ratio == (1280, 720)
    assert alt.startswith("SKW4530, hex A1B2C3: 0.2 mi away at 1,600 ft, 59.7° above the horizon")
    assert published.uri == "at://did:plc:fake/app.bsky.feed.post/3k"
    assert published.images == (HostedImage(CDN + "bafkreiblob1@jpeg", alt),)


def test_links_go_on_their_own_line_as_link_facets():
    poster, clients = make_poster(replace(POST_CONFIG, links=("adsb.fi", "flightaware")))
    poster.post(Post(SIGHTING))
    body = clients[0].body
    assert body.build_text() == (
        "SKW4530: 0.2 mi away at 1600 ft, 20:02:31 #ProbablyLanding #ADSB\nadsb.fi · FlightAware"
    )
    assert links_in(body) == [
        ("https://globe.adsb.fi/?icao=a1b2c3&showTrace=2026-01-02", "adsb.fi"),
        ("https://www.flightaware.com/live/flight/SKW4530", "FlightAware"),
    ]
    assert [f.features[0].tag for f in body.build_facets() if hasattr(f.features[0], "tag")] == [
        "ProbablyLanding",
        "ADSB",
    ]


def test_links_keep_their_room_and_hashtags_give_way():
    long = replace(
        POST_CONFIG, template="${flight} " + "x" * 280, links=("adsb.fi",), hashtags=("#ADSB",)
    )
    poster, clients = make_poster(long)
    poster.post(Post(SIGHTING))
    text = clients[0].body.build_text()
    assert len(text) <= bluesky.MAX_LENGTH
    assert text.endswith("\nadsb.fi") and "#ADSB" not in text
    assert bluesky.footer_length(bluesky.tracking_links(SIGHTING, ("adsb.fi",))) == len("\nadsb.fi")
    assert bluesky.footer_length([]) == 0


def test_no_links_for_an_anonymous_aircraft_and_no_blank_line():
    poster, clients = make_poster(replace(POST_CONFIG, links=("adsb.fi",)))
    anon = replace(SIGHTING, closest=replace(CLOSEST, hex="~a1b2c3", flight=None))
    poster.post(Post(anon))
    assert "\n" not in clients[0].body.build_text()


def test_photo_follows_the_map_with_the_photographer_credited():
    poster, clients = make_poster(replace(POST_CONFIG, photo="after", links=("adsb.fi",)))
    published = poster.post(Post(SIGHTING, IMAGE, PHOTO))
    kind, text, images = clients[0].calls[-1]
    assert [data for data, _, _ in images] == [b"\x89PNG", b"\xff\xd8photo"]
    assert [ratio for _, _, ratio in images] == [(1280, 720), (420, 280)]
    alts = [alt for _, alt, _ in images]
    assert alts[0].startswith("SKW4530, hex A1B2C3: 0.2 mi away")
    assert alts[1] == "Photo of SKW4530 by Ruoyang Yan, from planespotters.net"
    assert text.endswith("\nadsb.fi · photo: Ruoyang Yan")
    assert links_in(clients[0].body)[-1] == (
        "https://www.planespotters.net/photo/1/x",
        "photo: Ruoyang Yan",
    )
    assert [image.url for image in published.images] == [
        CDN + "bafkreiblob1@jpeg",
        CDN + "bafkreiblob2@jpeg",
    ]
    assert [image.alt for image in published.images] == alts


def test_photo_before_the_map_or_alone_without_one():
    poster, clients = make_poster(replace(POST_CONFIG, photo="before"))
    poster.post(Post(SIGHTING, IMAGE, PHOTO))
    assert [d for d, _, _ in clients[0].calls[-1][2]] == [b"\xff\xd8photo", b"\x89PNG"]
    poster.post(Post(SIGHTING, photo=PHOTO))
    kind, text, images = clients[0].calls[-1]
    [(image, alt, ratio)] = images
    assert (image, ratio) == (b"\xff\xd8photo", (420, 280))
    assert text.endswith("\nphoto: Ruoyang Yan")


def test_photo_left_out_unless_asked_for():
    poster, clients = make_poster(POST_CONFIG)
    poster.post(Post(SIGHTING, IMAGE, PHOTO))
    assert [d for d, _, _ in clients[0].calls[-1][2]] == [b"\x89PNG"]
    assert "photo:" not in clients[0].body.build_text()


def test_photo_without_a_size_or_a_name():
    poster, clients = make_poster(replace(POST_CONFIG, photo="after"))
    bare = replace(PHOTO, width_px=None, height_px=None, photographer="")
    poster.post(Post(SIGHTING, IMAGE, bare))
    kind, text, images = clients[0].calls[-1]
    assert [ratio for _, _, ratio in images] == [(1280, 720), None]
    assert images[1][1] == "Photo of SKW4530 by an unnamed photographer, from planespotters.net"
    assert text.endswith("\nphoto: planespotters.net")
    poster.post(Post(SIGHTING, IMAGE, replace(bare, link="")))
    assert "\n" not in clients[0].body.build_text()


def test_only_tagged_leaves_out_posts_without_the_tag():
    clients = []

    def factory(service):
        client = FakeClient(service)
        clients.append(client)
        return client

    config = bluesky.BlueskyConfig("a.b", "p", only_tagged=frozenset({"#Never"}))
    poster = bluesky.BlueskyPoster(config, POST_CONFIG, client_factory=factory)
    assert poster.post(Post(SIGHTING, IMAGE)) is None
    assert clients == []
    config = bluesky.BlueskyConfig("a.b", "p", only_tagged=frozenset({"#ProbablyLanding"}))
    poster = bluesky.BlueskyPoster(config, POST_CONFIG, client_factory=factory)
    assert poster.post(Post(SIGHTING, IMAGE)) is not None
    assert clients[0].calls[-1][0] == "send_post"


def test_skipped_post_is_not_sent():
    poster, clients = make_poster()
    assert poster.post(Post(SIGHTING, skipped_by="post.rules[0]")) is None
    assert clients == []


def test_post_without_image_is_text_only_and_logs_in_once():
    poster, clients = make_poster()
    published = poster.post(Post(SIGHTING))
    poster.post(Post(replace(SIGHTING, samples=1)))
    assert [c[0] for c in clients[0].calls] == ["login", "send_post", "send_post"]
    assert clients[0].calls[1][2] == []
    assert published.images == ()
    assert len(clients) == 1
