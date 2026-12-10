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
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from abovetustin.post import Post
from abovetustin.post.links import Link, tracking_links
from abovetustin.post.template import PostConfig, compose
from abovetustin.post.text import summary
from abovetustin.source.photos import Photo

log = logging.getLogger(__name__)

#: Bluesky's limit is 300 graphemes. Posts here are ASCII plus the odd
#: degree sign and middle dot, for which code points are the same count.
MAX_LENGTH = 300
#: Between the links on the last line.
SEPARATOR = " · "

_TOKENS = re.compile(r"\s+|\S+")
# A word after the #, not all digits: "#2CloseForComfort" is a tag, "#2" is not.
_HASHTAG = re.compile(r"^#(?!\d+$)(\w+)$")


@dataclass(frozen=True, slots=True)
class BlueskyConfig:
    handle: str
    app_password: str
    service: str = "https://bsky.social"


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

    def login(self) -> str:
        """Authenticate; returns the account's DID. Raises on bad credentials."""
        self._client = self._client_factory(self.config.service)
        profile = self._client.login(self.config.handle, self.config.app_password)
        did = getattr(profile, "did", None) or self.config.handle
        log.info("logged in to Bluesky as %s", self.config.handle)
        return did

    def post(self, post: Post) -> None:
        if post.skipped_by is not None:
            return
        if self._client is None:
            self.login()
        photo = post.photo if self.post_config.photo != "none" else None
        links = tracking_links(post.sighting, self.post_config.links)
        if photo is not None and photo.link:
            links.append(credit(photo))
        text = compose(post.sighting, self.post_config, MAX_LENGTH - footer_length(links))
        body = add_footer(rich_text(text), links)
        images = self._images(post, photo)
        if len(images) > 1:
            self._client.send_images(
                text=body,
                images=[data for data, _, _ in images],
                image_alts=[alt for _, alt, _ in images],
                image_aspect_ratios=[ratio for _, _, ratio in images],
            )
        elif images:
            data, alt, ratio = images[0]
            self._client.send_image(text=body, image=data, image_alt=alt, image_aspect_ratio=ratio)
        else:
            self._client.send_post(body)
        log.info("posted to Bluesky: %s", body.build_text().replace("\n", " / "))

    def _images(self, post: Post, photo: Photo | None) -> list[tuple[bytes, str, Any]]:
        """The post's images in order, each with its alt text and aspect ratio."""
        images: list[tuple[bytes, str, Any]] = []
        if post.image is not None:
            alt = summary(post.sighting, self.post_config.tz, airframe=True)
            images.append((post.image.data, alt, _ratio(post.image.width_px, post.image.height_px)))
        if photo is not None:
            entry = (photo.data, photo_alt(post), _ratio(photo.width_px, photo.height_px))
            images.insert(0 if self.post_config.photo == "before" else len(images), entry)
        return images


def _ratio(width_px: int | None, height_px: int | None) -> Any:
    if not width_px or not height_px:
        return None
    from atproto import models

    return models.AppBskyEmbedDefs.AspectRatio(width=width_px, height=height_px)


def _default_client(service: str) -> Any:
    from atproto import Client

    return Client(service)
