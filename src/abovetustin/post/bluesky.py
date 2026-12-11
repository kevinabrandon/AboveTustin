"""Post sightings to Bluesky through the atproto SDK.

Hashtags in the composed text become tag facets so they are clickable,
and the tracking-site links the config asks for go on a line of their own
under the text, as link facets; room is kept for them before hashtags are
added. The map image, when there is one, is attached with the plain-language
summary as its alt text and its aspect ratio declared, which is what lets
clients lay the post out before the image arrives. With ``[post] photo``
set, the aircraft photo is a second image, after the map or before it, and
the photographer is credited on the links line with the photo's page
linked.

Every image is uploaded as a blob first, and Bluesky's CDN serves each blob
at a public URL built from the account's DID and the blob's content hash.
``post`` returns those URLs, so another network that wants an image by URL
rather than by upload (Threads) can point at the copy Bluesky already holds.

The account's repository can hold more than posts. With ``manifest`` on,
each posted sighting also becomes a small record of its own in a collection
named by the config: the sighting's id and the URL of each post it became,
on Bluesky, Threads and X. Anyone can list that collection without a key
(``com.atproto.repo.listRecords``), so a web page showing the Bluesky posts
can link each one to its twins.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from abovetustin.post import HostedImage, Manifest, Post
from abovetustin.post.links import Link, tracking_links
from abovetustin.post.template import PostConfig, compose, matched_tags
from abovetustin.post.text import summary
from abovetustin.source.photos import Photo

log = logging.getLogger(__name__)

#: Bluesky's limit is 300 graphemes. Posts here are ASCII plus the odd
#: degree sign and middle dot, for which code points are the same count.
MAX_LENGTH = 300
#: Between the links on the last line.
SEPARATOR = " · "
#: Where Bluesky's CDN serves an uploaded image, full size, as a JPEG.
CDN_IMAGE_URL = "https://cdn.bsky.app/img/feed_fullsize/plain/{did}/{cid}@jpeg"
#: Where a post is read, from the record's AT URI.
POST_URL = "https://bsky.app/profile/{handle}/post/{rkey}"
#: The collection the sighting records go to unless the config names another:
#: a reverse-domain name, this project's.
DEFAULT_MANIFEST_COLLECTION = "io.github.kevinabrandon.abovetustin.sighting"

_TOKENS = re.compile(r"\s+|\S+")
# A word after the #, not all digits: "#2CloseForComfort" is a tag, "#2" is not.
_HASHTAG = re.compile(r"^#(?!\d+$)(\w+)$")


@dataclass(frozen=True, slots=True)
class BlueskyConfig:
    handle: str
    app_password: str
    service: str = "https://bsky.social"
    #: Post only sightings that matched a rule with one of these tags; empty means all.
    only_tagged: frozenset[str] = frozenset()
    #: The collection each posted sighting's record goes to; None writes none.
    manifest_collection: str | None = None


@dataclass(frozen=True, slots=True)
class Published:
    """What a post became: the record's AT URI and its images at their
    public CDN URLs, in the order they appear on the post."""

    uri: str
    images: tuple[HostedImage, ...] = ()


def rich_text(text: str) -> Any:
    """An atproto TextBuilder for ``text`` with every ``#hashtag`` as a tag facet."""
    from atproto import client_utils

    builder = client_utils.TextBuilder()
    for token in _TOKENS.findall(text):
        m = _HASHTAG.match(token)
        if m:
            builder.tag(token, m.group(1))
        else:
            builder.text(token)
    return builder


def footer_length(links: Sequence[Link]) -> int:
    """Characters the links add under the text: the line break, the labels
    and the separators between them. Zero without links."""
    if not links:
        return 0
    return 1 + sum(len(link.label) for link in links) + len(SEPARATOR) * (len(links) - 1)


def credit(photo: Photo) -> Link:
    """The photographer's credit for the links line, linking the photo's page."""
    return Link(f"photo: {photo.photographer or 'planespotters.net'}", photo.link)


def photo_alt(post: Post) -> str:
    assert post.photo is not None
    a = post.sighting.closest
    who = post.photo.photographer or "an unnamed photographer"
    return f"Photo of {a.registration or a.ident} by {who}, from planespotters.net"


def post_images(
    post: Post, post_config: PostConfig
) -> list[tuple[bytes, str, int | None, int | None]]:
    """The post's images in order, each as (data, alt text, width, height):
    the map, and the aircraft photo before or after it when the config asks
    for one and the lookup found one."""
    photo = post.photo if post_config.photo != "none" else None
    images: list[tuple[bytes, str, int | None, int | None]] = []
    if post.image is not None:
        alt = summary(post.sighting, post_config.tz, airframe=True)
        images.append((post.image.data, alt, post.image.width_px, post.image.height_px))
    if photo is not None:
        entry = (photo.data, photo_alt(post), photo.width_px, photo.height_px)
        images.insert(0 if post_config.photo == "before" else len(images), entry)
    return images


def add_footer(builder: Any, links: Sequence[Link]) -> Any:
    """Append the links to ``builder`` as a last line of link facets."""
    for i, link in enumerate(links):
        builder.text("\n" if i == 0 else SEPARATOR)
        builder.link(link.label, link.url)
    return builder


class BlueskyPoster:
    def __init__(
        self,
        config: BlueskyConfig,
        post_config: PostConfig,
        client_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.config = config
        self.post_config = post_config
        self._client_factory = client_factory or _default_client
        self._client: Any = None
        self.did: str | None = None

    def login(self) -> str:
        """Authenticate; returns the account's DID. Raises on bad credentials."""
        self._client = self._client_factory(self.config.service)
        profile = self._client.login(self.config.handle, self.config.app_password)
        self.did = getattr(profile, "did", None) or self.config.handle
        log.info("logged in to Bluesky as %s", self.config.handle)
        return self.did

    def post(self, post: Post) -> Published | None:
        """Send the post; None when a skip rule held, or the post has none of
        the tags this account is limited to, and nothing was sent."""
        if post.skipped_by is not None:
            return None
        if not tagged_for(post, self.post_config, self.config.only_tagged):
            log.debug("not posted to Bluesky: no tag in %s", sorted(self.config.only_tagged))
            return None
        if self._client is None:
            self.login()
        photo = post.photo if self.post_config.photo != "none" else None
        links = tracking_links(post.sighting, self.post_config.links)
        if photo is not None and photo.link:
            links.append(credit(photo))
        text = compose(post.sighting, self.post_config, MAX_LENGTH - footer_length(links))
        body = add_footer(rich_text(text), links)
        hosted: list[HostedImage] = []
        embed = None
        images = post_images(post, self.post_config)
        if images:
            from atproto import models

            embedded = []
            for data, alt, width_px, height_px in images:
                blob = self._client.upload_blob(data).blob
                embedded.append(
                    models.AppBskyEmbedImages.Image(
                        alt=alt, image=blob, aspect_ratio=_ratio(width_px, height_px)
                    )
                )
                hosted.append(HostedImage(self.image_url(blob.ref.link), alt))
            embed = models.AppBskyEmbedImages.Main(images=embedded)
        record = self._client.send_post(body, embed=embed)
        log.info("posted to Bluesky: %s", body.build_text().replace("\n", " / "))
        return Published(getattr(record, "uri", ""), tuple(hosted))

    def image_url(self, cid: str) -> str:
        """Where the CDN serves the blob with this content hash."""
        return CDN_IMAGE_URL.format(did=self.did, cid=cid)

    def post_url(self, uri: str) -> str:
        """Where the post with this AT URI is read; empty for an empty URI."""
        if not uri:
            return ""
        return POST_URL.format(handle=self.config.handle, rkey=uri.rsplit("/", 1)[-1])

    def publish_manifest(self, post: Post, posts: Manifest) -> str | None:
        """Write the sighting's record: its id and the URL of each post it
        became. Returns the record's AT URI, or None when the config asks for
        no records or the sighting became no post with a URL."""
        collection = self.config.manifest_collection
        urls = {name: url for name, url in posts.items() if isinstance(url, str)}
        if collection is None or not urls:
            return None
        if self._client is None:
            self.login()
        from atproto import models

        sighting = post.sighting
        record = {
            "$type": collection,
            "id": sighting.id,
            "observedAt": sighting.closest.observed_at.isoformat(),
            "posts": urls,
        }
        created = self._client.com.atproto.repo.create_record(
            models.ComAtprotoRepoCreateRecord.Data(
                repo=self.did, collection=collection, rkey=sighting.id, record=record
            )
        )
        log.info("recorded sighting %s: %s", sighting.id, " ".join(sorted(urls)))
        return str(getattr(created, "uri", ""))


def tagged_for(post: Post, post_config: PostConfig, only_tagged: frozenset[str]) -> bool:
    """Whether the post matched a rule with one of ``only_tagged``; true when
    the set is empty, meaning the account takes every post."""
    if not only_tagged:
        return True
    return bool(only_tagged & set(matched_tags(post.sighting, post_config)))


def _ratio(width_px: int | None, height_px: int | None) -> Any:
    if not width_px or not height_px:
        return None
    from atproto import models

    return models.AppBskyEmbedDefs.AspectRatio(width=width_px, height=height_px)


def _default_client(service: str) -> Any:
    from atproto import Client

    return Client(service)
