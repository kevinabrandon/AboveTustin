"""Aircraft photos from planespotters.net, fetched by the bot itself.

planespotters.net's edge blocks headless browsers, so tar1090 cannot
fetch its photos from inside the renderer. The bot asks instead, with a
User-Agent that names this program and the operator's contact as the
site requires of automated clients, and hands the result to tar1090 to
draw (see ``render.tar1090``). The thumbnail bytes come along too, so
the page never has to reach the photo host either.

Answers, including "no photo", are cached by address for ``cache_s``.
Anything that fails yields no photo rather than an error.

The same photo can go into the post as an image of its own (``[post]
photo``), with the photographer credited and the photo's page linked, as
the site asks of anyone showing its pictures.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.request import Request, urlopen

from abovetustin import __version__

log = logging.getLogger(__name__)

DEFAULT_URL = "https://api.planespotters.net/pub/photos/hex/{hex}"


@dataclass(frozen=True, slots=True)
class PhotoConfig:
    #: Who runs this bot, a URL or email; sent in the User-Agent.
    contact: str
    #: With a ``{hex}`` placeholder for the upper-case 24-bit address.
    url: str = DEFAULT_URL
    timeout_s: float = 10.0
    cache_s: float = 6 * 3600.0


@dataclass(frozen=True, slots=True)
class Photo:
    data: bytes
    media_type: str
    #: The photo's page, for the link under it.
    link: str
    photographer: str
    #: Pixel size of the thumbnail, when the site said.
    width_px: int | None = None
    height_px: int | None = None

    @property
    def data_url(self) -> str:
        import base64

        return f"data:{self.media_type};base64,{base64.b64encode(self.data).decode()}"


def user_agent(contact: str) -> str:
    """``abovetustin/2.0 (+https://example.org/bot)``, the form planespotters.net asks for."""
    contact = contact.strip()
    if "://" in contact:
        contact = "+" + contact
    return f"abovetustin/{__version__} ({contact})"


class PhotoLookup:
    def __init__(
        self,
        config: PhotoConfig,
        fetch: Callable[[str, str, float], tuple[bytes, str]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._fetch = fetch or fetch_bytes
        self._clock = clock
        self._agent = user_agent(config.contact)
        self._cache: dict[str, tuple[float, Photo | None]] = {}

    def lookup(self, hex_code: str) -> Photo | None:
        """A photo of the aircraft with this address, or None."""
        if hex_code.startswith("~"):
            return None
        key = hex_code.lower()
        now = self._clock()
        cached = self._cache.get(key)
        if cached is not None and now - cached[0] < self.config.cache_s:
            return cached[1]
        try:
            body, _ = self._fetch(
                self.config.url.format(hex=key.upper()), self._agent, self.config.timeout_s
            )
            photo = self._first_photo(json.loads(body))
        except Exception as exc:
            log.warning("photo lookup for %s failed: %s", key, exc)
            return None
        self._cache[key] = (now, photo)
        self._expire(now)
        return photo

    def _first_photo(self, document: dict[str, Any]) -> Photo | None:
        photos = document.get("photos") or []
        if not photos:
            return None
        entry = photos[0]
        thumb = entry.get("thumbnail_large") or entry.get("thumbnail") or {}
        src = thumb.get("src") if isinstance(thumb, dict) else thumb
        if not src:
            return None
        data, media_type = self._fetch(str(src), self._agent, self.config.timeout_s)
        size = thumb.get("size") if isinstance(thumb, dict) else None
        width, height = (None, None)
        if isinstance(size, dict) and size.get("width") and size.get("height"):
            width, height = int(size["width"]), int(size["height"])
        return Photo(
            data=data,
            media_type=media_type or "image/jpeg",
            link=str(entry.get("link") or ""),
            photographer=str(entry.get("photographer") or ""),
            width_px=width,
            height_px=height,
        )

    def _expire(self, now_s: float) -> None:
        for key in [k for k, (at, _) in self._cache.items() if now_s - at >= self.config.cache_s]:
            del self._cache[key]


def fetch_bytes(url: str, agent: str, timeout_s: float) -> tuple[bytes, str]:
    """The body at ``url`` and its media type, sent as ``agent``."""
    request = Request(url, headers={"User-Agent": agent})
    with urlopen(request, timeout=timeout_s) as response:
        media_type = (response.headers.get("Content-Type") or "").split(";")[0].strip()
        return response.read(), media_type
