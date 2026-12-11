"""Configuration from a TOML file kept outside the repository.

Boundary module: values with units are written as strings with units
(``"1.2 mi"``, ``"30 s"``) and become SI floats here. Angles are plain
numbers in degrees, the one exception to that rule.

See ``config.example.toml`` at the repository root for every key.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, replace
from datetime import time
from pathlib import Path
from string import Template
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from abovetustin import units
from abovetustin.geomath import LatLonDeg
from abovetustin.post.bluesky import DEFAULT_MANIFEST_COLLECTION, BlueskyConfig
from abovetustin.post.links import SITES as LINK_SITES
from abovetustin.post.template import (
    PHOTO_PLACEMENTS,
    VARIABLES,
    PostConfig,
    Rule,
    TemplateError,
    category_code,
    validate_template,
)
from abovetustin.post.threads import IMAGE_SOURCES, ThreadsConfig
from abovetustin.post.webhook import METHODS, URL_ONLY_VARIABLES, WebhookConfig
from abovetustin.post.x import XConfig
from abovetustin.render.tar1090 import CENTER_MODES, PHOTO_SOURCES, RenderConfig
from abovetustin.source.aeroapi import DEFAULT_URL as DEFAULT_AEROAPI_URL
from abovetustin.source.aeroapi import AeroApiConfig
from abovetustin.source.airlines import DEFAULT_URL as DEFAULT_AIRLINES_URL
from abovetustin.source.airlines import AirlineConfig
from abovetustin.source.photos import PhotoConfig
from abovetustin.source.routes import (
    DEFAULT_CONTACT,
    DEFAULT_ORDER,
    DEFAULT_ROUTESET_URL,
    FLIGHTAWARE,
    KNOWN_SOURCES,
    ROUTE_API,
    STANDING_DATA,
    RouteConfig,
)
from abovetustin.source.routes import DEFAULT_URL as DEFAULT_ROUTES_URL
from abovetustin.tracker import TrackerConfig

DEFAULT_PATH = Path("~/.config/abovetustin/config.toml")
DEFAULT_SOURCE_URL = "http://localhost/tar1090/data/aircraft.json"
DEFAULT_RENDER_URL = "http://localhost/tar1090/"


def data_dir() -> Path:
    """Where the sightings log, the images and the airline list go unless the
    config says otherwise: ``$XDG_DATA_HOME/abovetustin`` when that variable
    is set (the Docker image sets it to ``/data``), else
    ``~/.local/share/abovetustin``."""
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path("~/.local/share").expanduser()
    return base / "abovetustin"


#: The v1 tweet template.
DEFAULT_TEMPLATE = (
    "#${flight} : ${dist_mi} mi away @ ${alt_ft} ft and ${el}° frm hrzn, "
    "heading ${heading} @ ${speed_mph}mi/h ${time}."
)

#: Rule keys, how each is parsed, and the Rule field it sets.
_RULE_QUANTITIES = {
    "altitude_min": ("m", "altitude_min_m"),
    "altitude_max": ("m", "altitude_max_m"),
    "distance_min": ("m", "distance_min_m"),
    "distance_max": ("m", "distance_max_m"),
    "speed_min": ("m/s", "speed_min_m_per_s"),
    "speed_max": ("m/s", "speed_max_m_per_s"),
    "vertical_rate_min": ("m/s", "vertical_rate_min_m_per_s"),
    "vertical_rate_max": ("m/s", "vertical_rate_max_m_per_s"),
}
_RULE_ANGLES = ("elevation_min_deg", "elevation_max_deg", "heading_min_deg", "heading_max_deg")
_RULE_FLAGS = (
    "anonymous",
    "on_ground",
    "military",
    "interesting",
    "desc_known",
    "year_known",
    "route_known",
    "destination_known",
)
_RULE_AIRPORTS = ("origin", "destination")
#: List-of-strings keys and the Rule field each fills.
_RULE_LISTS = {
    "type": "aircraft_types",
    "category": "categories",
    "desc_contains": "desc_contains",
    "operator_contains": "operator_contains",
    "route_source": "route_sources",
}
_RULE_YEARS = ("year_min", "year_max")
_RULE_COUNTS = ("seen_min", "seen_max")
_RULE_KEYS = (
    {"tag", "template", "append", "skip", "hours", "weekdays"}
    | set(_RULE_AIRPORTS)
    | set(_RULE_LISTS)
    | set(_RULE_YEARS)
    | set(_RULE_COUNTS)
    | set(_RULE_QUANTITIES)
    | set(_RULE_ANGLES)
    | set(_RULE_FLAGS)
)


class ConfigError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SourceConfig:
    url: str
    poll_interval_s: float
    timeout_s: float


@dataclass(frozen=True, slots=True)
class Config:
    receiver: LatLonDeg
    source: SourceConfig
    tracker: TrackerConfig
    #: Every sighting is appended here as one JSON line, posted or not.
    log_path: Path
    #: None when map images are disabled.
    render: RenderConfig | None
    #: Where rendered images are kept.
    image_dir: Path
    #: None when route lookup is disabled.
    routes: RouteConfig | None
    #: None when the airline list is disabled.
    airlines: AirlineConfig | None
    #: None without an [aeroapi] section: no paid route lookups.
    aeroapi: AeroApiConfig | None
    #: planespotters.net lookups, for the map's panel and the post's own photo;
    #: None when neither wants one.
    photos: PhotoConfig | None
    post: PostConfig
    #: Fired for each posted sighting they want; see ``post.webhook``.
    webhooks: tuple[WebhookConfig, ...]
    #: None when no Bluesky account is configured.
    bluesky: BlueskyConfig | None
    #: None when no Threads account is configured.
    threads: ThreadsConfig | None
    #: None when no X account is configured. Without any account, the bot only logs.
    x: XConfig | None
    #: What each account posts: ``post`` with that section's own template,
    #: hashtags or rules in place of the shared ones, where it gives any.
    bluesky_post: PostConfig
    threads_post: PostConfig
    x_post: PostConfig


def load(path: Path = DEFAULT_PATH) -> Config:
    path = path.expanduser()
    try:
        text = path.read_text()
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path}; copy config.example.toml there") from None
    return parse(text)


def parse(text: str) -> Config:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"config is not valid TOML: {exc}") from None

    receiver = _Section(data, "receiver")
    source = _Section(data, "source", required=False)
    tracker = _Section(data, "tracker")
    log = _Section(data, "log", required=False)
    render = _Section(data, "render", required=False)
    routes = _Section(data, "routes", required=False)
    airlines = _Section(data, "airlines", required=False)
    aeroapi = _Section(data, "aeroapi", required=False)
    post = _Section(data, "post", required=False)
    bluesky = _Section(data, "bluesky", required=False)
    threads = _Section(data, "threads", required=False)
    x = _Section(data, "x", required=False)

    operator_contact = render.string("operator_contact", "").strip()
    photo_source = render.string("photo_source", "planespotting")
    photo_placement = post.choice("photo", PHOTO_PLACEMENTS, "none")
    needs_contact = "planespotters.net requires a URL or email for whoever runs the bot in the "
    "User-Agent of every lookup"
    if photo_source == "planespotters" and not operator_contact:
        raise ConfigError(
            f'[render] photo_source = "planespotters" needs operator_contact: {needs_contact}'
        )
    if photo_placement != "none" and not operator_contact:
        raise ConfigError(
            f'[post] photo = "{photo_placement}" needs [render] operator_contact: {needs_contact}'
        )
    panel_photo = (
        render.boolean("enabled", True)
        and render.boolean("info_panel", False)
        and photo_source == "planespotters"
    )

    rules = tuple(_rule(post, i, raw) for i, raw in enumerate(post.tables("rules")))
    webhooks = tuple(_webhook(post, i, raw, rules) for i, raw in enumerate(post.tables("webhooks")))
    has_aeroapi = bool(aeroapi.table) and aeroapi.boolean("enabled", True)
    threads_images = threads.choice("images", IMAGE_SOURCES, "bluesky")
    if threads.table and threads_images == "bluesky" and not bluesky.table:
        raise ConfigError(
            '[threads] images = "bluesky" takes the images from the Bluesky post, so it needs a '
            '[bluesky] section; or set images = "none" for text-only posts'
        )

    post_config = PostConfig(
        template=post.template("template", DEFAULT_TEMPLATE),
        hashtags=tuple(post.strings("hashtags", [])),
        rules=rules,
        tz=post.timezone("timezone"),
        links=_links(post),
        photo=photo_placement,
    )
    bluesky_post, bluesky_only = _network_post(bluesky, post_config)
    threads_post, threads_only = _network_post(threads, post_config)
    x_post, x_only = _network_post(x, post_config)

    return Config(
        receiver=(receiver.number("latitude_deg"), receiver.number("longitude_deg")),
        source=SourceConfig(
            url=source.string("url", DEFAULT_SOURCE_URL),
            poll_interval_s=source.quantity("poll_interval", "s", "1 s"),
            timeout_s=source.quantity("timeout", "s", "10 s"),
        ),
        tracker=TrackerConfig(
            distance_alarm_m=tracker.quantity("distance_alarm", "m"),
            elevation_alarm_deg=tracker.number("elevation_alarm_deg"),
            wait_updates=tracker.integer("wait_updates", 4),
            max_position_age_s=tracker.quantity("max_position_age", "s", "30 s"),
        ),
        log_path=Path(log.string("path", str(data_dir() / "sightings.jsonl"))).expanduser(),
        render=(
            RenderConfig(
                url=render.string("url", DEFAULT_RENDER_URL),
                zoom=render.integer("zoom", 11),
                width_px=render.integer("width_px", 1280),
                height_px=render.integer("height_px", 720),
                image_format=render.choice("image_format", ("jpeg", "png"), "jpeg"),
                jpeg_quality=render.integer("jpeg_quality", 85),
                center=render.choice("center", CENTER_MODES, "grid"),
                grid_deg=render.number("grid_deg", 0.1),
                show_receiver=render.boolean("show_receiver", False),
                info_panel=render.boolean("info_panel", False),
                labels_selected_only=render.boolean("labels_selected_only", False),
                photo_wait_s=render.quantity("photo_wait", "s", "8 s"),
                photo_source=render.choice("photo_source", PHOTO_SOURCES, "planespotting"),
                operator_contact=render.string("operator_contact", ""),
                ring_distances_m=tuple(
                    render.quantities("ring_distances", "m", ["1 mi", "2 mi", "5 mi"])
                ),
                browser_channel=render.string("browser_channel", "chrome"),
                reload_after_s=render.quantity("reload_after", "s", "1 h"),
                url_params=render.scalars("tar1090"),
                toggles={k: bool(v) for k, v in render.scalars("toggles", bool).items()},
            )
            if render.boolean("enabled", True)
            else None
        ),
        image_dir=Path(render.string("image_dir", str(data_dir() / "images"))).expanduser(),
        routes=_routes(routes, has_aeroapi=has_aeroapi),
        airlines=(
            AirlineConfig(
                url=airlines.string("url", DEFAULT_AIRLINES_URL),
                path=Path(airlines.string("path", str(data_dir() / "airlines.csv"))).expanduser(),
                timeout_s=airlines.quantity("timeout", "s", "30 s"),
                refresh_s=airlines.quantity("refresh", "s", "30 d"),
            )
            if airlines.boolean("enabled", True)
            else None
        ),
        aeroapi=(
            AeroApiConfig(
                api_key=aeroapi.string("api_key"),
                url=aeroapi.string("url", DEFAULT_AEROAPI_URL).rstrip("/"),
                timeout_s=aeroapi.quantity("timeout", "s", "10 s"),
                cache_s=aeroapi.quantity("cache", "s", "6 h"),
                daily_limit=aeroapi.integer("daily_limit", 100),
            )
            if has_aeroapi
            else None
        ),
        photos=(
            PhotoConfig(contact=operator_contact)
            if photo_placement != "none" or panel_photo
            else None
        ),
        post=post_config,
        webhooks=webhooks,
        bluesky=(
            BlueskyConfig(
                handle=bluesky.string("handle"),
                app_password=bluesky.string("app_password"),
                service=bluesky.string("service", "https://bsky.social"),
                only_tagged=bluesky_only,
                manifest_collection=_manifest_collection(bluesky),
            )
            if bluesky.table
            else None
        ),
        threads=(
            ThreadsConfig(
                access_token=threads.string("access_token"),
                token_path=Path(
                    threads.string("token_path", str(data_dir() / "threads_token.json"))
                ).expanduser(),
                images=threads_images,
                topic_tag=_topic_tag(threads),
                timeout_s=threads.quantity("timeout", "s", "30 s"),
                only_tagged=threads_only,
            )
            if threads.table
            else None
        ),
        x=(
            XConfig(
                client_id=x.string("client_id"),
                client_secret=x.string("client_secret", ""),
                access_token=x.string("access_token", ""),
                refresh_token=x.string("refresh_token", ""),
                token_path=Path(
                    x.string("token_path", str(data_dir() / "x_token.json"))
                ).expanduser(),
                links=x.boolean("links", False),
                alt_text=x.boolean("alt_text", True),
                timeout_s=x.quantity("timeout", "s", "30 s"),
                only_tagged=x_only,
            )
            if x.table
            else None
        ),
        bluesky_post=bluesky_post,
        threads_post=threads_post,
        x_post=x_post,
    )


def _topic_tag(threads: _Section) -> str | bool:
    """``[threads] topic_tag``: a tag name for the same tag on every post,
    true for the first rule tag the post earned (the default), false for none."""
    value = threads.table.get("topic_tag", True)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        tag = value.strip().lstrip("#")
        if tag and " " not in tag:
            return tag
    raise ConfigError(
        "[threads] topic_tag is a tag name (one word, with or without the #), true for the "
        "first rule tag, or false"
    )


def _network_post(section: _Section, base: PostConfig) -> tuple[PostConfig, frozenset[str]]:
    """An account section's own ``template``, ``hashtags`` and ``[[rules]]``
    laid over the shared ``[post]``, each replacing the shared one only when
    given, and its ``only_tagged`` filter, checked against the rules that
    apply to it. Skip rules stay in ``[post]``: a sighting is posted
    everywhere or nowhere."""
    if not section.table:
        return base, frozenset()
    fields: dict[str, Any] = {}
    if "template" in section.table:
        fields["template"] = section.template("template")
    if "hashtags" in section.table:
        fields["hashtags"] = tuple(section.strings("hashtags"))
    if "rules" in section.table:
        own = [
            _rule(section, i, raw, name=f"{section.name}.rules[{i}]")
            for i, raw in enumerate(section.tables("rules"))
        ]
        if any(rule.skip for rule in own):
            raise ConfigError(
                f"[[{section.name}.rules]] cannot skip: skip rules go in [[post.rules]], so a "
                "sighting is posted everywhere or nowhere"
            )
        fields["rules"] = tuple(own)
    config = replace(base, **fields) if fields else base
    only_tagged: frozenset[str] = frozenset()
    if "only_tagged" in section.table:
        tags = section.strings("only_tagged")
        known = {rule.tag for rule in config.rules if rule.tag}
        where = f"[[{section.name}.rules]]" if "rules" in section.table else "[[post.rules]]"
        if not tags:
            raise ConfigError(f"[{section.name}] only_tagged must list at least one tag")
        bad = [t for t in tags if not t.startswith("#") or t not in known]
        if bad:
            raise ConfigError(
                f"[{section.name}] only_tagged: {', '.join(bad)} is not the tag of any "
                f"{where} entry"
            )
        only_tagged = frozenset(tags)
    return config, only_tagged


def _routes(routes: _Section, has_aeroapi: bool) -> RouteConfig | None:
    """The ``[routes]`` section, or None when route lookup is off. The order
    lists the sources to ask, any of them or none; left out, every source
    that is configured is asked, free ones first."""
    if not routes.boolean("enabled", True):
        return None
    routeset_url = routes.string("routeset_url", DEFAULT_ROUTESET_URL)
    available = {ROUTE_API: bool(routeset_url), STANDING_DATA: True, FLIGHTAWARE: has_aeroapi}
    if "order" in routes.table:
        order = [v.strip() for v in routes.strings("order")]
        unknown = sorted(set(order) - set(KNOWN_SOURCES))
        if unknown:
            raise ConfigError(
                f"[routes] order: unknown source(s) {', '.join(unknown)}; the sources are "
                f"{', '.join(KNOWN_SOURCES)}"
            )
        if len(set(order)) != len(order):
            raise ConfigError("[routes] order lists a source twice")
        missing = [name for name in order if not available[name]]
        if missing:
            needs = {
                ROUTE_API: "a routeset_url",
                FLIGHTAWARE: "an [aeroapi] section with api_key",
            }
            raise ConfigError(
                f"[routes] order names {missing[0]}, which needs {needs.get(missing[0], 'config')}"
            )
    else:
        order = [name for name in DEFAULT_ORDER if available[name]]
    return RouteConfig(
        order=tuple(order),
        routeset_url=routeset_url,
        url=routes.string("url", DEFAULT_ROUTES_URL),
        contact=routes.string("contact", DEFAULT_CONTACT),
        timeout_s=routes.quantity("timeout", "s", "10 s"),
        cache_s=routes.quantity("cache", "s", "6 h"),
        max_off_route_m=routes.quantity("max_off_route", "m", "150 km"),
        max_past_end_m=routes.quantity("max_past_end", "m", "100 km"),
        low_altitude_m=routes.quantity("low_altitude", "m", "10000 ft"),
        terminal_radius_m=routes.quantity("terminal_radius", "m", "100 km"),
    )


def _links(post: _Section) -> tuple[str, ...]:
    """``[post] links``: tracking sites to link under each post, in order."""
    names = [v.strip() for v in post.strings("links", [])]
    unknown = sorted(set(names) - set(LINK_SITES))
    if unknown:
        raise ConfigError(
            f"[post] links: unknown site(s) {', '.join(unknown)}; the sites are "
            f"{', '.join(LINK_SITES)}"
        )
    if len(set(names)) != len(names):
        raise ConfigError("[post] links names a site twice")
    return tuple(names)


def _rule(post: _Section, index: int, raw: Any, name: str | None = None) -> Rule:
    section = _Section({"rule": raw}, "rule")
    section.name = name or f"post.rules[{index}]"
    unknown = sorted(set(section.table) - _RULE_KEYS)
    if unknown:
        raise ConfigError(f"[{section.name}] unknown key(s): {', '.join(unknown)}")
    fields: dict[str, Any] = {"skip": section.boolean("skip", False)}
    says_what = {"tag", "template", "append"} & set(section.table)
    if fields["skip"] and says_what:
        raise ConfigError(
            f"[{section.name}] a skip rule posts nothing, so takes no tag, template or append"
        )
    if not fields["skip"] and not says_what:
        raise ConfigError(f"[{section.name}] needs a tag, a template, an append or skip = true")
    if "tag" in section.table:
        fields["tag"] = section.string("tag")
    if "template" in section.table:
        fields["template"] = section.template("template")
    if "append" in section.table:
        fields["append"] = section.template("append")
    for key, (like, field) in _RULE_QUANTITIES.items():
        if key in section.table:
            fields[field] = section.quantity(key, like)
    for key in _RULE_ANGLES:
        if key in section.table:
            fields[key] = section.number(key)
    for key in _RULE_FLAGS:
        if key in section.table:
            fields[key] = section.boolean(key, False)
    for key in (*_RULE_YEARS, *_RULE_COUNTS):
        if key in section.table:
            fields[key] = section.integer(key)
    for key, field in _RULE_LISTS.items():
        if key in section.table:
            values = [v.strip() for v in section.strings(key) if v.strip()]
            if not values:
                raise ConfigError(f"[{section.name}] {key} must list at least one value")
            if key == "type":
                fields[field] = frozenset(v.upper() for v in values)
            elif key == "category":
                codes = [category_code(v) for v in values]
                if None in codes:
                    bad = [v for v, c in zip(values, codes, strict=True) if c is None]
                    raise ConfigError(
                        f"[{section.name}] category: unknown {', '.join(bad)}; use a code like A7 "
                        "or a word like helicopter"
                    )
                fields[field] = frozenset(c for c in codes if c is not None)
            elif key == "route_source":
                bad = sorted(set(values) - set(KNOWN_SOURCES))
                if bad:
                    raise ConfigError(
                        f"[{section.name}] route_source: unknown {', '.join(bad)}; the sources "
                        f"are {', '.join(KNOWN_SOURCES)}"
                    )
                fields[field] = tuple(values)
            else:
                fields[field] = tuple(values)
    for key in _RULE_AIRPORTS:
        if key in section.table:
            codes = section.table[key]
            if (
                not isinstance(codes, list)
                or not codes
                or not all(isinstance(c, str) and 2 <= len(c.strip()) <= 4 for c in codes)
            ):
                raise ConfigError(
                    f'[{section.name}] {key} must be a list of airport codes, like ["SNA"]'
                )
            fields[key] = frozenset(c.strip().upper() for c in codes)
    if "hours" in section.table:
        fields["hours"] = section.hours("hours")
    if "weekdays" in section.table:
        days = [d.lower()[:3] for d in section.strings("weekdays")]
        bad = [d for d in days if d not in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")]
        if bad:
            raise ConfigError(f"[{section.name}] weekdays: unknown day(s) {', '.join(bad)}")
        fields["weekdays"] = frozenset(days)
    return Rule(**fields)


_WEBHOOK_KEYS = {"name", "url", "template", "rules", "only_tagged", "hours", "method", "timeout"}


def _webhook(post: _Section, index: int, raw: Any, rules: tuple[Rule, ...]) -> WebhookConfig:
    section = _Section({"webhook": raw}, "webhook")
    section.name = f"post.webhooks[{index}]"
    unknown = sorted(set(section.table) - _WEBHOOK_KEYS)
    if unknown:
        raise ConfigError(f"[{section.name}] unknown key(s): {', '.join(unknown)}")
    url = section.string("url")
    try:
        names = {m.group("named") or m.group("braced") for m in Template.pattern.finditer(url)}
        names.discard(None)
        bad = sorted(n for n in names if n not in VARIABLES and n not in URL_ONLY_VARIABLES)
        if bad:
            raise ConfigError(f"[{section.name}] url: unknown variable(s): {', '.join(bad)}")
        Template(url).substitute(dict.fromkeys(names, ""))
    except ValueError as exc:
        raise ConfigError(f"[{section.name}] url: malformed template: {exc}") from None
    fields: dict[str, Any] = {
        "name": section.string("name", f"webhook {index + 1}"),
        "url": url,
        "method": section.choice("method", METHODS, "POST"),
        "timeout_s": section.quantity("timeout", "s", "30 s"),
    }
    if "template" in section.table:
        fields["template"] = section.template("template")
    if "rules" in section.table:
        webhook_rules = []
        for i, raw_rule in enumerate(section.tables("rules")):
            rule_name = f"{section.name}.rules[{i}]"
            rule = _rule(post, i, raw_rule, name=rule_name)
            if (
                rule.skip
                or rule.tag is not None
                or rule.append is not None
                or rule.template is None
            ):
                raise ConfigError(
                    f"[{rule_name}] a webhook rule chooses the text, so it needs a template and "
                    "takes no tag, append or skip"
                )
            webhook_rules.append(rule)
        fields["rules"] = tuple(webhook_rules)
    if "only_tagged" in section.table:
        tags = section.strings("only_tagged")
        known = {rule.tag for rule in rules if rule.tag}
        if not tags:
            raise ConfigError(f"[{section.name}] only_tagged must list at least one tag")
        bad = [t for t in tags if not t.startswith("#") or t not in known]
        if bad:
            raise ConfigError(
                f"[{section.name}] only_tagged: {', '.join(bad)} is not the tag of any "
                "[[post.rules]] entry"
            )
        fields["only_tagged"] = frozenset(tags)
    if "hours" in section.table:
        fields["hours"] = section.hours("hours")
    return WebhookConfig(**fields)


def _manifest_collection(section: _Section) -> str | None:
    """The collection the sighting records go to: the default one with
    ``manifest = true``, another with ``manifest_collection``, none without."""
    if not section.boolean("manifest", False):
        return None
    collection = section.string("manifest_collection", DEFAULT_MANIFEST_COLLECTION).strip()
    if collection.count(".") < 2 or not all(collection.split(".")):
        raise ConfigError(
            f"[{section.name}] manifest_collection must be a reverse-domain name with at least "
            f"three parts, like {DEFAULT_MANIFEST_COLLECTION}"
        )
    return collection


class _Section:
    """One TOML table with typed, well-complained-about accessors."""

    def __init__(self, data: dict[str, Any], name: str, required: bool = True) -> None:
        self.name = name
        table = data.get(name)
        if table is None:
            if required:
                raise ConfigError(f"missing [{name}] section")
            table = {}
        if not isinstance(table, dict):
            raise ConfigError(f"[{name}] must be a table")
        self.table: dict[str, Any] = table

    def _get(self, key: str, default: Any) -> Any:
        if key in self.table:
            return self.table[key]
        if default is None:
            raise ConfigError(f"[{self.name}] is missing {key}")
        return default

    def string(self, key: str, default: str | None = None) -> str:
        value = self._get(key, default)
        if not isinstance(value, str):
            raise ConfigError(f"[{self.name}] {key} must be a string")
        return value

    def choice(self, key: str, choices: tuple[str, ...], default: str) -> str:
        value = self.string(key, default)
        if value not in choices:
            raise ConfigError(f"[{self.name}] {key} must be one of {', '.join(choices)}")
        return value

    def quantities(self, key: str, like: str, default: list[str]) -> list[float]:
        """A list of strings with units, each returned as an SI magnitude."""
        values = self._get(key, default)
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ConfigError(
                f'[{self.name}] {key} must be a list of strings with units, like ["1 mi"]'
            )
        out = []
        for value in values:
            try:
                out.append(units.parse(value, like))
            except Exception as exc:
                raise self._not_a_quantity(key, value, like, exc) from None
        return out

    def _not_a_quantity(self, key: str, value: str, like: str, exc: Exception) -> ConfigError:
        return ConfigError(
            f"[{self.name}] {key}: {value!r} is not a quantity compatible with {like!r} ({exc})"
        )

    def strings(self, key: str, default: list[str] | None = None) -> list[str]:
        values = self._get(key, default)
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ConfigError(f"[{self.name}] {key} must be a list of strings")
        return values

    def tables(self, key: str) -> list[dict[str, Any]]:
        values = self.table.get(key, [])
        if not isinstance(values, list) or not all(isinstance(v, dict) for v in values):
            raise ConfigError(
                f"[{self.name}] {key} must be an array of tables ([[{self.name}.{key}]])"
            )
        return values

    def template(self, key: str, default: str | None = None) -> str:
        text = self.string(key, default)
        try:
            validate_template(text)
        except TemplateError as exc:
            raise ConfigError(f"[{self.name}] {key}: {exc}") from None
        return text

    def timezone(self, key: str) -> ZoneInfo | None:
        """An IANA zone name, or None (the system's local time) when absent."""
        if key not in self.table:
            return None
        name = self.string(key)
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            raise ConfigError(f"[{self.name}] {key}: unknown time zone {name!r}") from None

    def hours(self, key: str) -> tuple[time, time]:
        """A local-time window like "23:00-07:00"."""
        text = self.string(key)
        try:
            start, end = (time.fromisoformat(part.strip()) for part in text.split("-"))
        except ValueError:
            raise ConfigError(f'[{self.name}] {key} must look like "23:00-07:00"') from None
        return (start, end)

    def boolean(self, key: str, default: bool) -> bool:
        value = self._get(key, default)
        if not isinstance(value, bool):
            raise ConfigError(f"[{self.name}] {key} must be true or false")
        return value

    def number(self, key: str, default_deg: float | None = None) -> float:
        """A plain number. The only unit-bearing plain numbers in the config are
        angles in degrees, hence the name of the default."""
        value = self._get(key, default_deg)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ConfigError(f"[{self.name}] {key} must be a number")
        return float(value)

    def integer(self, key: str, default: int | None = None) -> int:
        value = self._get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"[{self.name}] {key} must be a whole number")
        return value

    def scalars(self, key: str, kind: type | tuple[type, ...] = (str, int, float, bool)) -> dict:
        """A sub-table of plain values, e.g. ``[render.tar1090]``; empty when absent."""
        table = self.table.get(key, {})
        if not isinstance(table, dict):
            raise ConfigError(f"[{self.name}] {key} must be a table ([{self.name}.{key}])")
        for k, v in table.items():
            if not isinstance(v, kind) or isinstance(v, dict | list):
                want = "true/false" if kind is bool else "strings, numbers or true/false"
                raise ConfigError(f"[{self.name}.{key}] {k} must be {want}")
        return dict(table)

    def quantity(self, key: str, like: str, default: str | None = None) -> float:
        """A string with units, returned as an SI magnitude."""
        value = self._get(key, default)
        if not isinstance(value, str):
            raise ConfigError(
                f'[{self.name}] {key} must be a string with units, like "{default or like}"'
            )
        try:
            return units.parse(value, like)
        except Exception as exc:  # DimensionalityError, UndefinedUnitError, parse errors
            raise self._not_a_quantity(key, value, like, exc) from None
