"""How often each aircraft has been posted, counted from the sightings log.

The log already holds every sighting, so the count is one pass over it at
startup and one increment per posted sighting after that: no second store
to keep. Counting is by 24-bit address; anonymous (MLAT and TIS-B)
addresses identify nothing, so they are neither counted nor numbered.
Records written before the ``posted`` key existed are judged by the
current skip rules, as the ``compose`` command judges them. A dry run
counts like a live run: the log cannot tell them apart.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from abovetustin.post import Post
from abovetustin.post.jsonl import from_record, records
from abovetustin.post.template import PostConfig, skipped_by


class SeenCounter:
    """Posted sightings per address. A sink as well: feed it every post and
    it keeps itself current."""

    def __init__(self, counts: Mapping[str, int] | None = None) -> None:
        self.counts: Counter[str] = Counter(counts or {})

    @classmethod
    def load(cls, path: Path, config: PostConfig) -> SeenCounter:
        """Counts from the log at ``path``; empty when there is no log yet."""
        counts: Counter[str] = Counter()
        if path.exists():
            for rec in records(path):
                hex_code = str(rec["closest"]["hex"])
                if hex_code.startswith("~"):
                    continue
                posted = rec.get("posted")
                if posted is None:
                    posted = skipped_by(from_record(rec), config) is None
                if posted:
                    counts[hex_code.lower()] += 1
        return cls(counts)

    def seen(self, hex_code: str) -> int | None:
        """How many posted sightings this aircraft will have once the one in
        hand is posted: 1 the first time. None for an anonymous address."""
        if hex_code.startswith("~"):
            return None
        return self.counts[hex_code.lower()] + 1

    def post(self, post: Post) -> None:
        """Count the sighting once it has gone to the posters."""
        a = post.sighting.closest
        if post.skipped_by is None and not a.is_anonymous:
            self.counts[a.hex.lower()] += 1

    @property
    def aircraft(self) -> int:
        return sum(1 for n in self.counts.values() if n)

    @property
    def total(self) -> int:
        return sum(self.counts.values())
