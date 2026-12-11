"""Post sightings to X through the X API v2.

The post is the Bluesky one cut to X's 280 characters, with the same images
uploaded again and given the same alt text. X signs every request with
OAuth 1.0a user context: the app's key and secret plus an access token and
secret for the posting account, none of which expire. The signing is a few
lines of HMAC-SHA1, so no library is needed.

X charges for the API per request, and the prices shape the defaults here.
A plain post costs about a cent and a half, but a post that carries a URL
costs about thirteen times as much, so the tracking links are left off
unless the config asks for them (and with them the photo credit, which is a
link, so the aircraft photo too). Setting the alt text is a separate
request at a third of a cent per image, which can be turned off. Only
sightings with certain tags need go to X at all: see only_tagged. The
prices are from X's pricing page in December 2026 and change without
notice; the Developer Console has the current ones and takes a spending cap.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import time
from base64 import b64encode
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from hashlib import sha1
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from abovetustin import __version__
from abovetustin.post import Post
from abovetustin.post.bluesky import credit, post_images, tagged_for
from abovetustin.post.links import Link, tracking_links
from abovetustin.post.template import PostConfig, compose

log = logging.getLogger(__name__)

#: X allows 280 characters of text on an account without Premium.
MAX_LENGTH = 280
#: Every URL in a post counts as a t.co link of this many characters.
URL_LENGTH = 23
#: X allows 1,000 characters of alt text per image.
MAX_ALT_LENGTH = 1000
API = "https://api.x.com/2"
USER_AGENT = f"abovetustin/{__version__}"

#: One HTTP request: (method, url, headers, body, timeout_s) -> the JSON reply.
Transport = Callable[[str, str, dict[str, str], bytes | None, float], dict]


class XError(Exception):
    """X refused or could not be reached; the message says why."""


@dataclass(frozen=True, slots=True)
class XConfig:
    #: The app's API key and secret (OAuth 1.0a consumer key and secret).
    api_key: str
    api_key_secret: str
    #: The posting account's access token and secret, made with read and write
    #: permission.
    access_token: str
    access_token_secret: str
    #: Write the tracking links (and the photo credit, so the photo) under the
    #: text. Off by default: a post with a URL costs far more.
    links: bool = False
    #: Give each image its alt text, one more request per image.
    alt_text: bool = True
    timeout_s: float = 30.0
    #: Post only sightings that matched a rule with one of these tags; empty means all.
    only_tagged: frozenset[str] = frozenset()


def footer(links: Sequence[Link]) -> str:
    """The links under the text, one per line, each with its label."""
    return "".join(f"\n{link.label}: {link.url}" for link in links)


def footer_length(links: Sequence[Link]) -> int:
    """How much of the 280 characters the footer takes, as X counts it."""
    return sum(len(f"\n{link.label}: ") + URL_LENGTH for link in links)


def post_links(post: Post, post_config: PostConfig, links: bool) -> list[Link]:
    """The links the post carries: none unless the config asks for them."""
    if not links:
        return []
    out = tracking_links(post.sighting, post_config.links)
    photo = post.photo if post_config.photo != "none" else None
    if photo is not None and photo.link:
        out.append(credit(photo))
    return out


def compose_text(post: Post, post_config: PostConfig, links: bool = False) -> str:
    """The post's text, with the links written out under it when they are on,
    within X's limit."""
    out = post_links(post, post_config, links)
    text = compose(post.sighting, post_config, MAX_LENGTH - footer_length(out))
    return text + footer(out)


def images_for(post: Post, post_config: PostConfig, links: bool) -> list[tuple[bytes, str]]:
    """The images to upload, each with its alt text: the map, and the aircraft
    photo only when the links are on, since its credit is a link."""
    config = post_config if links else replace(post_config, photo="none")
    return [(data, alt) for data, alt, _width, _height in post_images(post, config)]


class XPoster:
    def __init__(
        self,
        config: XConfig,
        post_config: PostConfig,
        transport: Transport | None = None,
        nonce: Callable[[], str] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.post_config = post_config
        self._transport = transport or _urllib_transport
        self._nonce = nonce or (lambda: secrets.token_hex(16))
        self._clock = clock
        self.username: str | None = None

    def login(self) -> str:
        """Check the keys against the account they belong to; returns the
        username. Raises XError when X does not accept them. (This is one
        read of the bot's own user, which X bills at a fraction of a cent.)"""
        me = self._request("GET", f"{API}/users/me")["data"]
        self.username = str(me.get("username") or me["id"])
        log.info("logged in to X as @%s", self.username)
        return self.username

    def post(self, post: Post) -> str | None:
        """Send the post with its images; returns the post id, or None when a
        skip rule held, or the post has none of the tags this account is
        limited to, and nothing was sent."""
        if post.skipped_by is not None:
            return None
        if not tagged_for(post, self.post_config, self.config.only_tagged):
            log.debug("not posted to X: no tag in %s", sorted(self.config.only_tagged))
            return None
        text = compose_text(post, self.post_config, self.config.links)
        media_ids = [
            self._upload(data, alt)
            for data, alt in images_for(post, self.post_config, self.config.links)
        ]
        body: dict = {"text": text}
        if media_ids:
            body["media"] = {"media_ids": media_ids}
        reply = self._request("POST", f"{API}/tweets", json_body=body)
        log.info("posted to X: %s", text.replace("\n", " / "))
        return str(reply["data"]["id"])

    def _upload(self, data: bytes, alt: str) -> str:
        """Upload one image and, when asked, set its alt text; returns the media id."""
        media_type = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
        body, content_type = multipart({"media_category": "tweet_image"}, "media", media_type, data)
        reply = self._request("POST", f"{API}/media/upload", body=body, content_type=content_type)
        media_id = str(reply["data"]["id"])
        if self.config.alt_text and alt:
            self._request(
                "POST",
                f"{API}/media/metadata",
                json_body={
                    "id": media_id,
                    "metadata": {"alt_text": {"text": alt[:MAX_ALT_LENGTH]}},
                },
            )
        return media_id

    def _request(
        self,
        method: str,
        url: str,
        json_body: dict | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> dict:
        if json_body is not None:
            body = json.dumps(json_body).encode()
            content_type = "application/json"
        headers = {
            "Authorization": authorization(
                method,
                url,
                self.config.api_key,
                self.config.api_key_secret,
                self.config.access_token,
                self.config.access_token_secret,
                nonce=self._nonce(),
                timestamp=int(self._clock()),
            ),
            "User-Agent": USER_AGENT,
        }
        if content_type is not None:
            headers["Content-Type"] = content_type
        return self._transport(method, url, headers, body, self.config.timeout_s)


def percent(value: str) -> str:
    """RFC 3986 percent-encoding, the way OAuth 1.0a wants it."""
    return quote(value, safe="-._~")


def signature(
    method: str,
    url: str,
    params: dict[str, str],
    api_key_secret: str,
    access_token_secret: str,
) -> str:
    """The HMAC-SHA1 signature over the request: its method, its URL without
    the query, and every parameter (the oauth_ ones, the query's and a form
    body's), sorted. A JSON or multipart body is not part of it."""
    parts = urlsplit(url)
    base_url = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))
    pairs = sorted((percent(k), percent(v)) for k, v in params.items())
    normalized = "&".join(f"{k}={v}" for k, v in pairs)
    base = "&".join((method.upper(), percent(base_url), percent(normalized)))
    key = f"{percent(api_key_secret)}&{percent(access_token_secret)}".encode()
    return b64encode(hmac.new(key, base.encode(), sha1).digest()).decode()


def authorization(
    method: str,
    url: str,
    api_key: str,
    api_key_secret: str,
    access_token: str,
    access_token_secret: str,
    *,
    nonce: str,
    timestamp: int,
    form: dict[str, str] | None = None,
) -> str:
    """The OAuth 1.0a Authorization header for one request. ``form`` holds the
    parameters of a form-encoded body, which are signed; a JSON or multipart
    body is not."""
    oauth = {
        "oauth_consumer_key": api_key,
        "oauth_nonce": nonce,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(timestamp),
        "oauth_token": access_token,
        "oauth_version": "1.0",
    }
    params = dict(oauth)
    params.update(parse_qsl(urlsplit(url).query, keep_blank_values=True))
    params.update(form or {})
    oauth["oauth_signature"] = signature(method, url, params, api_key_secret, access_token_secret)
    return "OAuth " + ", ".join(f'{percent(k)}="{percent(v)}"' for k, v in sorted(oauth.items()))


def multipart(
    fields: dict[str, str], file_field: str, media_type: str, data: bytes
) -> tuple[bytes, str]:
    """A multipart/form-data body with these fields and one file; returns the
    body and its Content-Type with the boundary."""
    boundary = "abovetustin" + secrets.token_hex(12)
    extension = media_type.split("/", 1)[1]
    lines: list[bytes] = []
    for name, value in fields.items():
        lines += [
            f"--{boundary}".encode(),
            f'Content-Disposition: form-data; name="{name}"'.encode(),
            b"",
            value.encode(),
        ]
    disposition = (
        f'Content-Disposition: form-data; name="{file_field}"; filename="image.{extension}"'
    )
    lines += [
        f"--{boundary}".encode(),
        disposition.encode(),
        f"Content-Type: {media_type}".encode(),
        b"",
        data,
        f"--{boundary}--".encode(),
        b"",
    ]
    return b"\r\n".join(lines), f"multipart/form-data; boundary={boundary}"


def _urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float
) -> dict:
    """One request to the X API; the keys travel in the Authorization header,
    never in a log line. Errors come back as XError with X's message."""
    request = Request(url, data=body, method=method, headers=headers)
    try:
        with urlopen(request, timeout=timeout_s) as response:
            return json.loads(response.read().decode())
    except HTTPError as exc:
        raise XError(describe_error(exc.code, exc.read().decode(errors="replace"))) from None
    except URLError as exc:
        raise XError(f"cannot reach X: {exc.reason}") from None
    except TimeoutError:
        raise XError(f"X did not answer in {timeout_s:.0f} s") from None


def describe_error(status: int, body: str) -> str:
    """X's title and detail out of an error reply (or the messages of its
    older errors list), or the bare status."""
    try:
        reply = json.loads(body)
    except ValueError:
        return f"HTTP {status}"
    if not isinstance(reply, dict):
        return f"HTTP {status}"
    title = reply.get("title")
    detail = reply.get("detail")
    if title or detail:
        if title and detail and title != detail:
            return f"HTTP {status}: {title}: {detail}"
        return f"HTTP {status}: {title or detail}"
    messages = [
        str(e.get("message") or e.get("detail"))
        for e in reply.get("errors", [])
        if isinstance(e, dict) and (e.get("message") or e.get("detail"))
    ]
    if messages:
        return f"HTTP {status}: {'; '.join(messages)}"
    return f"HTTP {status}"
