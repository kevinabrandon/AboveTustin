import json
from base64 import b64decode
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

import pytest

from abovetustin.aircraft import Aircraft
from abovetustin.post import Post, x
from abovetustin.post.template import PostConfig, Rule
from abovetustin.post.x import TokenStore, XConfig, XError, XPoster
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
API = x.API


def config(tmp_path, **overrides):
    return XConfig("CID", "CSECRET", "acc-0", "ref-0", tmp_path / "x_token.json", **overrides)


class FakeX:
    """X's side: records every request and answers like the API. Knows which
    access token is current and which refresh token is live; a refresh
    retires the old refresh token and issues a new pair."""

    def __init__(self):
        self.calls = []
        self.media = 0
        self.refuse = None
        self.access = "acc-0"
        self.refresh = "ref-0"
        self.refreshes = 0

    def __call__(self, method, url, headers, body, timeout_s):
        assert headers["User-Agent"].startswith("abovetustin/")
        self.calls.append((method, url, headers, body))
        if url == x.TOKEN_URL:
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            assert headers["Content-Type"] == "application/x-www-form-urlencoded"
            assert b64decode(headers["Authorization"].split()[1]) == b"CID:CSECRET"
            assert form["grant_type"] == "refresh_token"
            if form["refresh_token"] != self.refresh:
                raise XError(
                    "HTTP 400: invalid_request: Value passed for the token was invalid.", 400
                )
            self.refreshes += 1
            self.access = f"acc-{self.refreshes}"
            self.refresh = f"ref-{self.refreshes}"
            return {
                "token_type": "bearer",
                "expires_in": 7200,
                "access_token": self.access,
                "scope": "tweet.read tweet.write users.read media offline.access",
                "refresh_token": self.refresh,
            }
        if headers["Authorization"] != f"Bearer {self.access}":
            raise XError("HTTP 401: Unauthorized", 401)
        if self.refuse:
            raise XError(*self.refuse)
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

    def urls(self):
        return [u for m, u, h, b in self.calls]

    def bodies(self, path):
        return [json.loads(b) for m, u, h, b in self.calls if u == f"{API}/{path}"]


def poster(tmp_path, cfg=None, post_config=POST_CONFIG, now=T0):
    fake = FakeX()
    clock = {"now": now}
    p = XPoster(cfg or config(tmp_path), post_config, transport=fake, clock=lambda: clock["now"])
    return p, fake, clock


def test_login_reads_the_account_and_records_the_tokens(tmp_path):
    p, fake, _ = poster(tmp_path)
    assert p.login() == "above_example"
    assert fake.urls() == [f"{API}/users/me"]
    assert fake.calls[0][3] is None
    saved = json.loads((tmp_path / "x_token.json").read_text())
    assert saved == {
        "source": "ref-0",
        "access_token": "acc-0",
        "refresh_token": "ref-0",
        "expires_at": None,
    }
    assert oct((tmp_path / "x_token.json").stat().st_mode & 0o777) == "0o600"


def test_bad_tokens_raise_with_xs_message(tmp_path):
    p, fake, _ = poster(tmp_path)
    fake.refuse = ("HTTP 403: Forbidden: Your client app is not configured", 403)
    with pytest.raises(XError, match="403"):
        p.login()


def test_post_uploads_the_map_with_alt_text_and_no_links(tmp_path):
    p, fake, _ = poster(tmp_path)
    assert p.post(Post(SIGHTING, MAP, PHOTO)) == "1890"
    assert fake.urls() == [f"{API}/media/upload", f"{API}/media/metadata", f"{API}/tweets"]
    upload = fake.calls[0][3]
    assert b'name="media_category"\r\n\r\ntweet_image' in upload
    assert (
        b'name="media"; filename="image.jpeg"\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8map'
        in upload
    )
    assert fake.bodies("media/metadata") == [{"id": "m1", "metadata": {"alt_text": {"text": ALT}}}]
    assert fake.bodies("tweets") == [{"text": TEXT, "media": {"media_ids": ["m1"]}}]


def test_links_on_writes_them_out_and_brings_the_photo(tmp_path):
    p, fake, _ = poster(tmp_path, config(tmp_path, links=True))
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


def test_alt_text_can_be_turned_off(tmp_path):
    p, fake, _ = poster(tmp_path, config(tmp_path, alt_text=False))
    p.post(Post(SIGHTING, MAP))
    assert fake.urls() == [f"{API}/media/upload", f"{API}/tweets"]


def test_no_image_is_a_text_post(tmp_path):
    p, fake, _ = poster(tmp_path)
    p.post(Post(SIGHTING))
    assert fake.bodies("tweets") == [{"text": TEXT}]


def test_only_tagged_leaves_out_posts_without_the_tag(tmp_path):
    p, fake, _ = poster(tmp_path, config(tmp_path, only_tagged=frozenset({"#Military"})))
    assert p.post(Post(SIGHTING, MAP)) is None
    assert fake.calls == []
    p, fake, _ = poster(tmp_path, config(tmp_path, only_tagged=frozenset({"#ProbablyLanding"})))
    assert p.post(Post(SIGHTING, MAP)) == "1890"


def test_skipped_post_is_not_sent(tmp_path):
    p, fake, _ = poster(tmp_path)
    assert p.post(Post(SIGHTING, MAP, skipped_by="rule 3")) is None
    assert fake.calls == []


def test_upload_error_stops_the_post(tmp_path):
    p, fake, _ = poster(tmp_path)
    fake.refuse = ("HTTP 402: Payment Required: Insufficient credits", 402)
    with pytest.raises(XError, match="402"):
        p.post(Post(SIGHTING, MAP))
    assert len(fake.calls) == 1


def test_long_alt_text_is_cut_to_xs_limit(tmp_path):
    p, fake, _ = poster(tmp_path)
    p._upload(b"\xff\xd8", "a" * 1200)
    assert len(fake.bodies("media/metadata")[0]["metadata"]["alt_text"]["text"]) == 1000


class TestTokens:
    def test_a_rejected_access_token_is_refreshed_once_and_the_pair_kept(self, tmp_path):
        p, fake, _ = poster(tmp_path)
        fake.access = "acc-stale"  # the config's access token has expired
        assert p.login() == "above_example"
        assert fake.urls() == [f"{API}/users/me", x.TOKEN_URL, f"{API}/users/me"]
        assert fake.calls[2][2]["Authorization"] == "Bearer acc-1"
        saved = json.loads((tmp_path / "x_token.json").read_text())
        assert (saved["source"], saved["access_token"], saved["refresh_token"]) == (
            "ref-0",
            "acc-1",
            "ref-1",
        )
        assert saved["expires_at"] == (T0 + timedelta(hours=2)).isoformat()

    def test_refreshed_before_the_access_token_runs_out(self, tmp_path):
        p, fake, clock = poster(tmp_path)
        fake.access = "acc-stale"
        p.login()  # refreshed: acc-1 until T0 + 2 h
        clock["now"] = T0 + timedelta(hours=1, minutes=49)
        p.post(Post(SIGHTING))
        assert fake.refreshes == 1
        clock["now"] = T0 + timedelta(hours=1, minutes=51)
        p.post(Post(SIGHTING))
        assert fake.refreshes == 2
        assert fake.calls[-1][2]["Authorization"] == "Bearer acc-2"

    def test_the_kept_pair_outlives_a_restart(self, tmp_path):
        p, fake, _ = poster(tmp_path)
        fake.access = "acc-stale"
        p.login()
        again = XPoster(config(tmp_path), POST_CONFIG, transport=fake, clock=lambda: T0)
        assert again.login() == "above_example"
        assert fake.refreshes == 1  # the saved acc-1 / ref-1 pair was used, not the config's

    def test_a_new_config_pair_starts_over(self, tmp_path):
        TokenStore(tmp_path / "x_token.json").save(x.TokenState("ref-old", "acc-9", "ref-9"))
        p, fake, _ = poster(tmp_path)
        assert (p.state.access_token, p.state.refresh_token) == ("acc-0", "ref-0")

    def test_a_damaged_state_file_starts_over(self, tmp_path):
        (tmp_path / "x_token.json").write_text("{not json")
        p, fake, _ = poster(tmp_path)
        assert p.state.refresh_token == "ref-0"
        (tmp_path / "x_token.json").write_text('{"source": "ref-0"}')
        p, fake, _ = poster(tmp_path)
        assert p.state.access_token == "acc-0"

    def test_a_used_up_refresh_token_is_explained(self, tmp_path):
        p, fake, _ = poster(tmp_path)
        fake.access = "acc-stale"
        fake.refresh = "ref-elsewhere"
        with pytest.raises(XError, match="refresh failed.*new access_token and refresh_token"):
            p.login()

    def test_a_public_client_sends_its_id_in_the_form(self, tmp_path):
        cfg = XConfig("CID", "", "acc-0", "ref-0", tmp_path / "t.json")

        def transport(method, url, headers, body, timeout_s):
            assert "Authorization" not in headers
            assert parse_qs(body.decode())["client_id"] == ["CID"]
            return {"access_token": "a", "refresh_token": "r", "expires_in": 7200}

        p = XPoster(cfg, POST_CONFIG, transport=transport, clock=lambda: T0)
        p._refresh()
        assert p.state.access_token == "a"


def test_multipart_body_has_the_fields_and_the_file():
    body, content_type = x.multipart({"media_category": "tweet_image"}, "media", "image/jpeg", b"1")
    boundary = content_type.split("boundary=", 1)[1]
    assert body.startswith(f"--{boundary}\r\n".encode())
    assert body.endswith(f"\r\n--{boundary}--\r\n".encode())
    assert body.count(f"--{boundary}".encode()) == 3


def test_post_url_names_the_account_once_logged_in(tmp_path):
    p, _, _ = poster(tmp_path)
    assert p.post_url("1890") == "https://x.com/i/status/1890"
    p.login()
    assert p.post_url("1890") == "https://x.com/above_example/status/1890"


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
    assert (
        x.describe_error(
            400, '{"error":"invalid_request","error_description":"The token was invalid."}'
        )
        == "HTTP 400: invalid_request: The token was invalid."
    )
    assert x.describe_error(502, "<html>") == "HTTP 502"
    assert x.describe_error(500, "[]") == "HTTP 500"


class TestLogin:
    LOGIN = x.Login("verifier", "st8", "http://localhost:8765/callback", x.SCOPES)

    def test_pkce_challenge_matches_rfc_7636(self):
        verifier, challenge = x.pkce_pair("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
        assert challenge == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
        verifier, _ = x.pkce_pair()
        assert 43 <= len(verifier) <= 128

    def test_authorize_url(self):
        url = x.authorize_url("CID", self.LOGIN, "chal")
        assert url.startswith(x.AUTHORIZE_URL + "?response_type=code&client_id=CID&")
        query = {k: v[0] for k, v in parse_qs(url.split("?", 1)[1]).items()}
        assert query["scope"] == "tweet.read tweet.write users.read media offline.access"
        assert query["redirect_uri"] == "http://localhost:8765/callback"
        assert (query["state"], query["code_challenge"], query["code_challenge_method"]) == (
            "st8",
            "chal",
            "S256",
        )

    def test_code_from_redirect(self):
        assert (
            x.code_from_redirect("http://localhost:8765/callback?state=st8&code=abc", "st8")
            == "abc"
        )
        assert x.code_from_redirect("  abc \n", "st8") == "abc"
        with pytest.raises(XError, match="state"):
            x.code_from_redirect("http://localhost:8765/callback?state=other&code=abc", "st8")
        with pytest.raises(XError, match="access_denied"):
            x.code_from_redirect(
                "http://localhost:8765/callback?error=access_denied&state=st8", "st8"
            )
        with pytest.raises(XError, match="no code"):
            x.code_from_redirect("http://localhost:8765/callback?state=st8", "st8")

    def test_exchange_code_sends_the_verifier_as_the_client(self, tmp_path):
        calls = []

        def transport(method, url, headers, body, timeout_s):
            calls.append((method, url, headers, parse_qs(body.decode())))
            return {"access_token": "A", "refresh_token": "R", "expires_in": 7200, "scope": "media"}

        reply = x.exchange_code(config(tmp_path), self.LOGIN, "abc", transport)
        assert reply["access_token"] == "A"
        method, url, headers, form = calls[0]
        assert (method, url) == ("POST", x.TOKEN_URL)
        assert b64decode(headers["Authorization"].split()[1]) == b"CID:CSECRET"
        assert form == {
            "grant_type": ["authorization_code"],
            "code": ["abc"],
            "redirect_uri": ["http://localhost:8765/callback"],
            "code_verifier": ["verifier"],
            "client_id": ["CID"],
        }
        with pytest.raises(XError, match="unexpected token reply"):
            x.exchange_code(config(tmp_path), self.LOGIN, "abc", lambda *a: {"error": "x"})

    def test_login_store_round_trip(self, tmp_path):
        store = x.LoginStore(tmp_path / "x_login.json")
        assert store.load() is None
        store.save(self.LOGIN)
        assert store.load() == self.LOGIN
        assert oct((tmp_path / "x_login.json").stat().st_mode & 0o777) == "0o600"
        store.clear()
        assert store.load() is None
        store.clear()


def test_receive_redirect_takes_one_request_and_answers_it():
    import socket
    import threading
    import urllib.request

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    uri = f"http://127.0.0.1:{port}/callback"
    got = {}

    def browser():
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"{uri}?state=s&code=c", timeout=1) as r:
                    got["body"] = r.read()
                return
            except OSError:
                import time

                time.sleep(0.05)

    t = threading.Thread(target=browser)
    t.start()
    landed = x.receive_redirect(uri, timeout_s=5)
    t.join()
    assert landed == f"{uri}?state=s&code=c"
    assert b"can be closed" in got["body"]
    with pytest.raises(XError, match="no browser arrived"):
        x.receive_redirect(uri, timeout_s=0.2)
