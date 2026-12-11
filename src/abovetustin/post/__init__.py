"""Where sightings go: a local log, an image directory, and the social accounts."""

from __future__ import annotations

from dataclasses import dataclass

from abovetustin.render import MapImage
from abovetustin.source.photos import Photo
from abovetustin.tracker import Sighting

#: Where a post went, by sink: the URL of the post it became on a social
#: network (True when it was posted but the URL could not be learned), True
#: for a webhook that was called, False where the sending failed. A sink the
#: post never reached, because it was not configured or its filter held, is
#: absent.
Manifest = dict[str, str | bool]


@dataclass(frozen=True, slots=True)
class Post:
    """A completed sighting, its map image if one was rendered, and a photo
    of the aircraft if one was found."""

    sighting: Sighting
    image: MapImage | None = None
    photo: Photo | None = None
    #: Set when a skip rule matched: the sighting is logged but not posted.
    skipped_by: str | None = None

    @property
    def image_name(self) -> str:
        """File name for the image, the same wherever it is written or referenced."""
        closest = self.sighting.closest
        extension = "png" if self.image is None else self.image.extension
        return f"{closest.observed_at:%Y%m%dT%H%M%SZ}_{closest.hex.lstrip('~')}.{extension}"


@dataclass(frozen=True, slots=True)
class HostedImage:
    """One of a post's images at a public URL, for a network that fetches
    images rather than taking an upload."""

    url: str
    alt: str
