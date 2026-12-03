"""Readable forms of the shouted strings in readsb's aircraft database.

The FAA registry, and so readsb, write owners as ``REACH AIR MEDICAL
SERVICES LLC`` and types as ``AIRBUS HELICOPTERS EC-135/635``. These
helpers give ``Reach Air Medical Services`` and ``Airbus Helicopters
EC-135/635``: all-caps words become title case, except acronyms and
anything with digits, connecting words go lower case, and the corporate
suffix comes off the owner. Heuristics, so the raw forms stay available.
"""

from __future__ import annotations

import re

#: Trailing words that say what kind of company, not who.
CORPORATE_SUFFIXES = frozenset(
    {
        "LLC",
        "L.L.C.",
        "L.L.C",
        "INC",
        "INC.",
        "INCORPORATED",
        "CO",
        "CO.",
        "CORP",
        "CORP.",
        "CORPORATION",
        "LTD",
        "LTD.",
        "LIMITED",
        "LP",
        "L.P.",
        "LLP",
        "PLC",
        "GMBH",
        "AG",
        "SA",
        "S.A.",
        "NV",
        "N.V.",
        "BV",
        "B.V.",
        "PTY",
    }
)

#: All-caps words that stay that way even though they have vowels.
ACRONYMS = frozenset(
    {
        "USA",
        "US",
        "UK",
        "UAE",
        "NASA",
        "FAA",
        "DEA",
        "FBI",
        "CBP",
        "USAF",
        "USN",
        "USMC",
        "USCG",
        "USDA",
        "UPS",
        "DHL",
        "SAS",
        "KLM",
        "ANA",
        "JAL",
        "LATAM",
        "TUI",
        "FBO",
        "MRO",
        "NA",  # national association, in bank names
    }
)

#: Lower case when not the first word.
CONNECTIVES = frozenset(
    {"OF", "AND", "THE", "FOR", "DE", "DEL", "LA", "DBA", "A", "AN", "IN", "AT"}
)

_VOWELS = re.compile(r"[AEIOUY]")
_ROMAN = re.compile(r"^(II|III|IV|VI|VII|VIII|IX|X)$")


def tidy_owner(raw: str | None) -> str | None:
    """``REACH AIR MEDICAL SERVICES LLC`` to ``Reach Air Medical Services``."""
    if raw is None:
        return None
    words = raw.split()
    while len(words) > 1 and words[-1].upper() in CORPORATE_SUFFIXES:
        words.pop()
    return _recase(words) or None


def tidy_description(raw: str | None) -> str | None:
    """``AIRBUS HELICOPTERS EC-135/635`` to ``Airbus Helicopters EC-135/635``.
    Only all-caps words of four letters or more are recased, so ``737 MAX 8``
    and ``PC-12`` are left alone."""
    if raw is None:
        return None
    out = []
    for word in raw.split():
        if word.isupper() and word.isalpha() and len(word) >= 4 and word not in ACRONYMS:
            out.append(word.capitalize())
        else:
            out.append(word)
    return " ".join(out) or None


def _recase(words: list[str]) -> str:
    out = []
    for i, word in enumerate(words):
        core = word.strip(".,()")
        if not word.isupper() or not core.isalpha():
            out.append(word)  # mixed case, digits, punctuation: as written
        elif i > 0 and core in CONNECTIVES:
            out.append(word.lower())
        elif (
            core in ACRONYMS or _ROMAN.match(core) or (len(core) <= 3 and not _VOWELS.search(core))
        ):
            out.append(word)
        else:
            out.append(_capitalize(word))
    return " ".join(out)


def _capitalize(word: str) -> str:
    """Title case that respects hyphens and apostrophes: ``O'HARE-SMITH``."""
    return re.sub(r"[A-Za-z]+", lambda m: m.group(0).capitalize(), word)
