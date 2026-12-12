"""Post sightings to Threads through Meta's Threads API.

The post mirrors the Bluesky one: the same composed text, with the tracking
links written out under it (Threads turns a bare URL into a link, so each
goes on a line of its own with its label), and the same images with the same
alt text. Threads does not take an upload; it fetches each image from a
public URL at publish time. The bot has no public web server, so the images
are the copies the Bluesky post has just uploaded, at their CDN URLs, which
is why Threads posts after Bluesky. With ``images = "none"`` the post is
text only.

Hashtags stay plain text on Threads, which has one topic tag per post
instead: a fixed one from the config, or the first rule tag the post earned.

Publishing is two steps: create a media container (one per image and one
more for the carousel when there are several), wait until Threads has
fetched the images, then publish it. The access token is the long-lived
kind, good for 60 days; the bot refreshes it before it runs out and keeps
the current one in a small file under the data directory, since the one in
the config file stops being the current one after the first refresh.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from abovetustin import __version__
from abovetustin.post import HostedImage, Post
from abovetustin.post.bluesky import credit, tagged_for
from abovetustin.post.links import Link, tracking_links
from abovetustin.post.template import PostConfig, compose, matched_tags

log = logging.getLogger(__name__)

#: Threads allows 500 characters of text.
MAX_LENGTH = 500
API = "https://graph.threads.net/v1.0"
REFRESH_URL = "https://graph.threads.net/refresh_access_token"
#: Where the images come from: the Bluesky post's uploads, or nowhere.
IMAGE_SOURCES = ("bluesky", "none")
USER_AGENT = f"abovetustin/{__version__}"
#: How long to wait for Threads to fetch the images and declare the post
#: ready to publish, and how often to ask.
READY_TIMEOUT_S = 60.0
READY_POLL_S = 2.0
#: Refresh the token when it has less than this left of its 60 days, ...
REFRESH_WHEN_LEFT = timedelta(days=14)
#: ... or, when its age is unknown (a token straight from the config), once
#: it has been in use this long: a token under 24 hours old cannot be refreshed.
REFRESH_WHEN_USED = timedelta(days=2)
#: After a failed refresh, wait this long before trying again.
REFRESH_RETRY = timedelta(hours=12)
#: Meta's "action is blocked" subcode: the account may not do that for a
#: while. Seen on 2026-12-11 for the topic tag, after 18 tagged posts in a day.
BLOCKED_SUBCODE = 2207051
#: After Threads blocks the topic tag, post without one for this long.
TAG_RETRY = timedelta(hours=6)
#: Meta subcodes seen on 2026-12-11 on requests that went through when sent
#: again a moment later: "the requested resource does not exist" (4279009) when
#: publishing a container Threads had just called finished, and "invalid
#: parameter" (4279004) for a carousel whose items were all finished.
TRANSIENT_SUBCODES = frozenset({4279004, 4279009})
#: How long to wait before sending such a request once more.
RETRY_WAIT_S = 5.0


class ThreadsError(Exception):
    """Threads refused or could not be reached; the message says why, and
    ``subcode`` is Meta's error subcode when the reply carried one."""

    def __init__(self, message: str, subcode: int | None = None) -> None:
        super().__init__(message)
        self.subcode = subcode


@dataclass(frozen=True, slots=True)
class ThreadsConfig:
    #: A long-lived user access token with threads_basic and threads_content_publish.
    access_token: str
    #: Where the current token is kept once it has been refreshed.
    token_path: Path
    #: "bluesky": the post's images are the copies the Bluesky post uploaded; "none": text only.
    images: str = "bluesky"
    #: The post's topic tag: a tag name for the same one on every post, True
    #: for the first rule tag the post earned, False for none.
    topic_tag: str | bool = True
    timeout_s: float = 30.0
    #: Post only sightings that matched a rule with one of these tags; empty means all.
    only_tagged: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TokenState:
    """The token in use and what is known about it. ``source`` is the config
    token it descends from, so a new token in the config starts over."""

    source: str
    access_token: str
    first_used: datetime
    expires_at: datetime | None = None


class TokenStore:
    """``TokenState`` as a JSON file, readable by its owner only."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self, source: str, now: datetime) -> TokenState:
        fresh = TokenState(source, source, now)
        try:
            data = json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            return fresh
        if not isinstance(data, dict) or data.get("source") != source:
            return fresh
        try:
            expires = data.get("expires_at")
            return TokenState(
                source,
                data["access_token"],
                datetime.fromisoformat(data["first_used"]),
                None if expires is None else datetime.fromisoformat(expires),
            )
        except (KeyError, TypeError, ValueError):
            return fresh

    def save(self, state: TokenState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "source": state.source,
                    "access_token": state.access_token,
                    "first_used": state.first_used.isoformat(),
                    "expires_at": None
                    if state.expires_at is None
                    else state.expires_at.isoformat(),
                },
                indent=2,
            )
            + "\n"
        )
        tmp.chmod(0o600)
        tmp.replace(self.path)


#: (method, url, form fields, timeout) -> the decoded JSON reply. Raises ThreadsError.
Transport = Callable[[str, str, dict[str, str], float], dict]


def footer(links: Sequence[Link]) -> str:
    """The links under the text, one per line, each with its label."""
    return "".join(f"\n{link.label}: {link.url}" for link in links)


def footer_length(links: Sequence[Link]) -> int:
    return len(footer(links))


def compose_text(post: Post, post_config: PostConfig) -> str:
    """The post's text with the links written out under it, within the limit."""
    photo = post.photo if post_config.photo != "none" else None
    links = tracking_links(post.sighting, post_config.links)
    if photo is not None and photo.link:
        links.append(credit(photo))
    text = compose(post.sighting, post_config, MAX_LENGTH - footer_length(links))
    return text + footer(links)


def topic_tag(post: Post, post_config: PostConfig, text: str) -> str | None:
    """The first rule tag that made it into the text, else the first standing
    hashtag that did, without its ``#``; None when the text carries neither."""
    words = set(text.split())
    for tag in matched_tags(post.sighting, post_config) + list(post_config.hashtags):
        if tag in words:
            return tag.lstrip("#")
    return None


class ThreadsPoster:
    def __init__(
        self,
        config: ThreadsConfig,
        post_config: PostConfig,
        transport: Transport | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.post_config = post_config
        self._transport = transport or _urllib_transport
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._store = TokenStore(config.token_path)
        self._state: TokenState | None = None
        self._retry_refresh_after: datetime | None = None
        self._retry_tag_after: datetime | None = None
        self.user_id: str | None = None
        self.username: str | None = None

    @property
    def token(self) -> str:
        """The token in use: the config's, or the refreshed one that replaced it."""
        if self._state is None:
            self._state = self._store.load(self.config.access_token, self._clock())
        return self._state.access_token

    def login(self) -> str:
        """Check the token against the account it belongs to; returns the
        username. Raises ThreadsError when the token is not accepted."""
        self._state = self._store.load(self.config.access_token, self._clock())
        self._store.save(self._state)
        self._refresh_if_due()
        me = self._get("me", fields="id,username")
        self.user_id = str(me["id"])
        self.username = str(me.get("username") or me["id"])
        log.info("logged in to Threads as %s", self.username)
        return self.username

    def post(self, post: Post, images: Sequence[HostedImage] = ()) -> str | None:
        """Publish the sighting with these images; returns the Threads post
        id, or None when a skip rule held, or the post has none of the tags
        this account is limited to, and nothing was sent."""
        if post.skipped_by is not None:
            return None
        if not tagged_for(post, self.post_config, self.config.only_tagged):
            log.debug("not posted to Threads: no tag in %s", sorted(self.config.only_tagged))
            return None
        if self.user_id is None:
            self.login()
        self._refresh_if_due()
        text = compose_text(post, self.post_config)
        tag = self.topic_tag_for(post, text)
        if self.config.images == "none":
            images = ()
        container = self._container(text, images, tag)
        self._wait_ready(container)
        published = self._post_again_if_flaky(
            f"{self.user_id}/threads_publish", creation_id=container
        )
        log.info("posted to Threads: %s", text.replace("\n", " / "))
        return str(published["id"])

    def permalink(self, post_id: str) -> str:
        """Where the post with this id is read, which only Threads can say."""
        return str(self._get(post_id, fields="permalink")["permalink"])

    def topic_tag_for(self, post: Post, text: str) -> str | None:
        """The topic tag the config asks for: its fixed one, the first rule
        tag in the text, or none."""
        setting = self.config.topic_tag
        if isinstance(setting, str):
            return setting
        return topic_tag(post, self.post_config, text) if setting else None

    def _tagged(self, path: str, tag: str | None, **params: str | None) -> dict:
        """Create the post's own container, with the topic tag unless Threads
        has blocked tagging: then the post goes out without one, and the tag
        rests for TAG_RETRY before it is tried again."""
        blocked = self._retry_tag_after is not None and self._clock() < self._retry_tag_after
        if tag is not None and not blocked:
            try:
                return self._post_again_if_flaky(path, topic_tag=tag, **params)
            except ThreadsError as exc:
                if exc.subcode != BLOCKED_SUBCODE:
                    raise
                self._retry_tag_after = self._clock() + TAG_RETRY
                log.warning(
                    "Threads blocked the topic tag %s, posting without one for %d hours: %s",
                    tag,
                    TAG_RETRY // timedelta(hours=1),
                    exc,
                )
        return self._post_again_if_flaky(path, **params)

    def _post_again_if_flaky(self, path: str, **params: str | None) -> dict:
        """Send a request, and once more after a short wait when Meta answers
        with one of the errors it has been seen to take back a moment later."""
        try:
            return self._post(path, **params)
        except ThreadsError as exc:
            if exc.subcode not in TRANSIENT_SUBCODES:
                raise
            log.warning("Threads hiccup, sending once more in %.0f s: %s", RETRY_WAIT_S, exc)
            self._sleep(RETRY_WAIT_S)
            return self._post(path, **params)

    def _container(self, text: str, images: Sequence[HostedImage], tag: str | None) -> str:
        """Create the media container for the post and return its id: text
        only, one image, or a carousel of one container per image. Threads
        refuses a carousel whose items it has not finished fetching (HTTP 400,
        code 100, subcode 4279004), so each item is waited for first."""
        path = f"{self.user_id}/threads"
        if not images:
            reply = self._tagged(path, tag, media_type="TEXT", text=text)
        elif len(images) == 1:
            image = images[0]
            reply = self._tagged(
                path, tag, media_type="IMAGE", image_url=image.url, alt_text=image.alt, text=text
            )
        else:
            children = [
                self._post(
                    path,
                    media_type="IMAGE",
                    image_url=image.url,
                    alt_text=image.alt,
                    is_carousel_item="true",
                )["id"]
                for image in images
            ]
            for child in children:
                self._wait_ready(str(child))
            reply = self._tagged(
                path,
                tag,
                media_type="CAROUSEL",
                children=",".join(str(c) for c in children),
                text=text,
            )
        return str(reply["id"])

    def _wait_ready(self, container: str) -> None:
        """Wait until Threads has fetched the images and the container can be
        published; raise when it gave up or took too long."""
        waited_s = 0.0
        while True:
            info = self._get(container, fields="status,error_message")
            status = info.get("status")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                reason = info.get("error_message") or status
                raise ThreadsError(f"Threads could not build the post: {reason}")
            if waited_s >= READY_TIMEOUT_S:
                raise ThreadsError(
                    f"Threads did not finish building the post in {READY_TIMEOUT_S:.0f} s"
                )
            self._sleep(READY_POLL_S)
            waited_s += READY_POLL_S

    def _refresh_if_due(self) -> None:
        """Trade the token for a fresh 60-day one when it is getting old. A
        failure is logged and tried again later; the current token still works."""
        assert self._state is not None
        now = self._clock()
        state = self._state
        if self._retry_refresh_after is not None and now < self._retry_refresh_after:
            return
        if state.expires_at is not None:
            due = state.expires_at - now <= REFRESH_WHEN_LEFT
        else:
            due = now - state.first_used >= REFRESH_WHEN_USED
        if not due:
            return
        try:
            data = self._transport(
                "GET",
                REFRESH_URL,
                {"grant_type": "th_refresh_token", "access_token": state.access_token},
                self.config.timeout_s,
            )
            token = str(data["access_token"])
            expires_at = now + timedelta(seconds=int(data["expires_in"]))
        except (ThreadsError, KeyError, TypeError, ValueError) as exc:
            log.warning("Threads token refresh failed, will try again later: %s", exc)
            self._retry_refresh_after = now + REFRESH_RETRY
            return
        self._state = replace(state, access_token=token, expires_at=expires_at)
        self._store.save(self._state)
        log.info("refreshed the Threads token; the new one expires %s", expires_at.date())

    def _get(self, path: str, **params: str | None) -> dict:
        return self._call("GET", path, params)

    def _post(self, path: str, **params: str | None) -> dict:
        return self._call("POST", path, params)

    def _call(self, method: str, path: str, params: dict[str, str | None]) -> dict:
        form = {key: value for key, value in params.items() if value is not None}
        form["access_token"] = self.token
        return self._transport(method, f"{API}/{path}", form, self.config.timeout_s)


def _urllib_transport(method: str, url: str, form: dict[str, str], timeout_s: float) -> dict:
    """One request to the Graph API; the token travels in the form, never in
    a log line. Errors come back as ThreadsError with Meta's message."""
    data = None
    if method == "GET":
        url = f"{url}?{urlencode(form)}"
    else:
        data = urlencode(form).encode()
    request = Request(url, data=data, method=method, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=timeout_s) as response:
            return json.loads(response.read().decode())
    except HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise ThreadsError(describe_error(exc.code, body), error_subcode(body)) from None
    except URLError as exc:
        raise ThreadsError(f"cannot reach Threads: {exc.reason}") from None
    except TimeoutError:
        raise ThreadsError(f"Threads did not answer in {timeout_s:.0f} s") from None


def error_subcode(body: str) -> int | None:
    """Meta's error subcode out of an error reply, if it has one."""
    try:
        subcode = json.loads(body)["error"]["error_subcode"]
    except (ValueError, KeyError, TypeError):
        return None
    return subcode if isinstance(subcode, int) else None


def describe_error(status: int, body: str) -> str:
    """Meta's error message and code out of an error reply, or the bare status."""
    try:
        error = json.loads(body)["error"]
        message = error["message"]
    except (ValueError, KeyError, TypeError):
        return f"HTTP {status}"
    code = error.get("code")
    subcode = error.get("error_subcode")
    detail = (
        f" (code {code}{f', subcode {subcode}' if subcode is not None else ''})" if code else ""
    )
    return f"HTTP {status}: {message}{detail}"
