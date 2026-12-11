"""Append every sighting to a JSON Lines file.

Always on, whether or not anything is posted. The record is the internal
representation (SI units, suffixed keys) so it can be replayed into later
versions of the templates or the tracker without loss.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from abovetustin.aircraft import Aircraft
from abovetustin.post import Manifest, Post
from abovetustin.route import Airport, Route
from abovetustin.tracker import Sighting

#: 2 added ``route``; a schema 1 record reads back with no route. 3 added
#: ``posted`` (whether the sighting went to the posters, or was skipped by a
#: rule) and ``seen``; an older record has neither, and ``post.seen`` judges
#: it by the current skip rules. 4 added ``id`` and ``posts``, the manifest
#: of where the sighting went (see :data:`abovetustin.post.Manifest`); an
#: older record's id is still derivable, its manifest is unknown.
SCHEMA_VERSION = 4


def record(
    sighting: Sighting,
    image_name: str | None = None,
    posted: bool | None = None,
    posts: Manifest | None = None,
) -> dict[str, Any]:
    """The JSON-ready form of a sighting."""
    closest = asdict(sighting.closest)
    closest["observed_at"] = sighting.closest.observed_at.isoformat()
    return {
        "schema": SCHEMA_VERSION,
        "id": sighting.id,
        "first_seen_at": sighting.first_seen_at.isoformat(),
        "last_seen_at": sighting.last_seen_at.isoformat(),
        "samples": sighting.samples,
        "image": image_name,
        "posted": posted,
        "posts": posts,
        "seen": sighting.seen,
        "closest": closest,
        "route": None if sighting.route is None else asdict(sighting.route),
        "operator": sighting.operator,
    }


def from_record(record: dict[str, Any]) -> Sighting:
    """Inverse of :func:`record`."""
    closest = dict(record["closest"])
    closest["observed_at"] = datetime.fromisoformat(closest["observed_at"])
    return Sighting(
        closest=Aircraft(**closest),
        first_seen_at=datetime.fromisoformat(record["first_seen_at"]),
        last_seen_at=datetime.fromisoformat(record["last_seen_at"]),
        samples=int(record["samples"]),
        route=_route(record.get("route")),
        operator=record.get("operator"),
        seen=record.get("seen"),
    )


def _route(data: dict[str, Any] | None) -> Route | None:
    if data is None:
        return None
    return Route(
        data["callsign"],
        tuple(Airport(**a) for a in data["airports"]),
        source=data.get("source", ""),
        destination_unknown=bool(data.get("destination_unknown", False)),
    )


def records(path: Path) -> Iterator[dict[str, Any]]:
    """Every record in a log file as written, oldest first."""
    with path.open() as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def read(path: Path) -> Iterator[tuple[Sighting, str | None]]:
    """Every sighting in a log file, oldest first, with its image name."""
    for rec in records(path):
        yield from_record(rec), rec.get("image")


class JsonlLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def post(self, post: Post, posts: Manifest | None = None) -> None:
        """Append the sighting, with the manifest of where it went when the
        poll loop has one: it calls this last, after the other sinks."""
        image_name = post.image_name if post.image is not None else None
        rec = record(post.sighting, image_name, posted=post.skipped_by is None, posts=posts)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
