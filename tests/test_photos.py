import json

import pytest

from abovetustin.source import photos
from abovetustin.source.photos import Photo, PhotoConfig, PhotoLookup

DOCUMENT = {
    "photos": [
        {
            "id": "1874157",
            "thumbnail": {"src": "https://t.example/1874157_t.jpg", "size": {"width": 200}},
            "thumbnail_large": {"src": "https://t.example/1874157_280.jpg", "size": {"width": 420}},
            "link": "https://www.planespotters.net/photo/1874157/n892cs",
            "photographer": "Ralph duenas",
        }
    ]
}
API = "https://api.planespotters.net/pub/photos/hex/AC4D05"


class FakeFetch:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, url, agent, timeout_s):
        self.calls.append((url, agent))
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_user_agent_names_the_program_and_the_operator():
    assert photos.user_agent("https://x.org/bot").startswith("abovetustin/")
    assert photos.user_agent("https://x.org/bot").endswith(" (+https://x.org/bot)")
    assert photos.user_agent(" bot@x.org ").endswith(" (bot@x.org)")


def test_lookup_fetches_the_large_thumbnail_with_the_agent():
    fetch = FakeFetch(
        {
            API: (json.dumps(DOCUMENT).encode(), "application/json"),
            "https://t.example/1874157_280.jpg": (b"\xff\xd8jpeg", "image/jpeg"),
        }
    )
    lookup = PhotoLookup(PhotoConfig(contact="https://x.org/bot"), fetch)
    photo = lookup.lookup("ac4d05")
    assert photo == Photo(
        b"\xff\xd8jpeg",
        "image/jpeg",
        "https://www.planespotters.net/photo/1874157/n892cs",
        "Ralph duenas",
    )
    assert [url for url, _ in fetch.calls] == [API, "https://t.example/1874157_280.jpg"]
    assert all(agent.endswith("(+https://x.org/bot)") for _, agent in fetch.calls)
    assert photo.data_url == "data:image/jpeg;base64,/9hqcGVn"


def test_no_photos_is_none_and_cached():
    fetch = FakeFetch({API: (b'{"photos": []}', "application/json")})
    lookup = PhotoLookup(PhotoConfig(contact="x@y.z"), fetch)
    assert lookup.lookup("AC4D05") is None
    assert lookup.lookup("ac4d05") is None
    assert len(fetch.calls) == 1


def test_cache_expires():
    clock = [0.0]
    fetch = FakeFetch({API: (b'{"photos": []}', "application/json")})
    lookup = PhotoLookup(PhotoConfig(contact="x@y.z", cache_s=100.0), fetch, clock=lambda: clock[0])
    lookup.lookup("ac4d05")
    clock[0] = 99.0
    lookup.lookup("ac4d05")
    clock[0] = 101.0
    lookup.lookup("ac4d05")
    assert len(fetch.calls) == 2


def test_anonymous_addresses_are_not_looked_up():
    fetch = FakeFetch({})
    assert PhotoLookup(PhotoConfig(contact="x@y.z"), fetch).lookup("~f00001") is None
    assert fetch.calls == []


def test_failures_log_and_yield_none(caplog):
    fetch = FakeFetch({API: OSError("boom")})
    lookup = PhotoLookup(PhotoConfig(contact="x@y.z"), fetch)
    with caplog.at_level("WARNING"):
        assert lookup.lookup("ac4d05") is None
    assert "photo lookup for ac4d05 failed: boom" in caplog.text
    assert lookup.lookup("ac4d05") is None and len(fetch.calls) == 2  # not cached


def test_small_thumbnail_when_no_large_one():
    doc = {
        "photos": [{"thumbnail": "https://t.example/small.jpg", "link": "l", "photographer": "p"}]
    }
    fetch = FakeFetch(
        {
            API: (json.dumps(doc).encode(), "application/json"),
            "https://t.example/small.jpg": (b"img", ""),
        }
    )
    photo = PhotoLookup(PhotoConfig(contact="x@y.z"), fetch).lookup("ac4d05")
    assert photo is not None and photo.media_type == "image/jpeg" and photo.data == b"img"


def test_thumbnail_size_is_kept_when_the_site_gives_both_sides():
    doc = {
        "photos": [
            {
                "thumbnail_large": {
                    "src": "https://t.example/big.jpg",
                    "size": {"width": 420, "height": 280},
                },
                "link": "l",
                "photographer": "p",
            }
        ]
    }
    fetch = FakeFetch(
        {
            API: (json.dumps(doc).encode(), "application/json"),
            "https://t.example/big.jpg": (b"img", "image/jpeg"),
        }
    )
    photo = PhotoLookup(PhotoConfig(contact="x@y.z"), fetch).lookup("ac4d05")
    assert (photo.width_px, photo.height_px) == (420, 280)


def test_thumbnail_size_is_unknown_without_a_height():
    fetch = FakeFetch(
        {
            API: (json.dumps(DOCUMENT).encode(), "application/json"),
            "https://t.example/1874157_280.jpg": (b"\xff\xd8jpeg", "image/jpeg"),
        }
    )
    photo = PhotoLookup(PhotoConfig(contact="x@y.z"), fetch).lookup("ac4d05")
    assert (photo.width_px, photo.height_px) == (None, None)


@pytest.mark.parametrize("doc", [{"photos": [{"link": "l"}]}, {}, {"photos": None}])
def test_unusable_answers_are_none(doc):
    fetch = FakeFetch({API: (json.dumps(doc).encode(), "application/json")})
    assert PhotoLookup(PhotoConfig(contact="x@y.z"), fetch).lookup("ac4d05") is None
