"""Map images of a sighting's track."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MapImage:
    data: bytes
    #: ``image/jpeg`` or ``image/png``.
    media_type: str
    width_px: int
    height_px: int

    @property
    def extension(self) -> str:
        return "jpg" if self.media_type == "image/jpeg" else "png"
