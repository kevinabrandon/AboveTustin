"""The poll loop and the ``abovetustin`` command."""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

from abovetustin import config as config_module
from abovetustin.post import HostedImage, Manifest, Post
from abovetustin.post import bluesky as bluesky_module
from abovetustin.post import threads as threads_module
from abovetustin.post import x as x_module
from abovetustin.post.bluesky import MAX_LENGTH, BlueskyPoster, footer_length
from abovetustin.post.images import ImageDirectory
from abovetustin.post.jsonl import JsonlLog, read
from abovetustin.post.links import tracking_links
from abovetustin.post.seen import SeenCounter
from abovetustin.post.template import compose, skip_rules_need_route, skipped_by
from abovetustin.post.text import summary
from abovetustin.post.threads import ThreadsPoster
from abovetustin.post.webhook import WebhookPoster, render_url
from abovetustin.post.x import XPoster
from abovetustin.render import MapImage
from abovetustin.render.tar1090 import RenderError, Tar1090Renderer, browser_problem
from abovetustin.source import readsb
from abovetustin.source.aeroapi import AeroApi
from abovetustin.source.airlines import AirlineDirectory
from abovetustin.source.photos import Photo, PhotoLookup
from abovetustin.source.route_chain import Plausibility, RouteChain, RouteSource
from abovetustin.source.routes import (
    FLIGHTAWARE,
    ROUTE_API,
    STANDING_DATA,
    RouteApiSource,
    StandingDataSource,
)
from abovetustin.tracker import Sighting, Tracker

log = logging.getLogger("abovetustin")

#: Anything that accepts a completed post: the image directory, the social
#: accounts, a webhook. It may return what it did with the post, for the manifest.
Sink = Callable[[Post], Manifest | None]
#: Writes the sighting down once every sink has had it, with the manifest: the JSONL log.
Record = Callable[[Post, Manifest], None]
#: Produces the map image for a sighting, or None if it cannot.
Render = Callable[[Sighting], MapImage | None]
#: Adds what the receiver could not know, such as the route, to a completed sighting.
Enrich = Callable[[Sighting], Sighting]
#: Finds a photo of the aircraft for the post, or None.
FindPhoto = Callable[[Sighting], Photo | None]
#: Why a sighting should be logged but not posted, or None to post it.
Skip = Callable[[Sighting], str | None]


def poll_loop(
    fetch: Callable[[], readsb.Snapshot],
    tracker: Tracker,
    sinks: Sequence[Sink],
    interval_s: float,
    *,
    enrich: Enrich | None = None,
    skip: Skip | None = None,
    enrich_posted: Enrich | None = None,
    render: Render | None = None,
    photo: FindPhoto | None = None,
    record: Record | None = None,
    when_idle: Callable[[], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_polls: int | None = None,
) -> int:
    """Poll ``fetch`` every ``interval_s``, feed the tracker, pass each
    completed sighting through ``enrich``, render an image for it, find its
    ``photo`` and hand the post to every sink, then to ``record`` with the
    manifest of what the sinks did with it. A sighting ``skip`` gives a reason
    for goes to the sinks unrendered and marked, so the log keeps it and the
    posters leave it; one it lets through goes through ``enrich_posted`` as
    well, the costly part of enrichment, before it is rendered. Returns the
    number of sightings. A failing fetch is
    logged and skipped; a failing sink is logged and the others still run.
    ``when_idle`` runs on polls where nothing is being tracked, for
    housekeeping that would disturb a track; if it fails, the failure is
    logged and the loop goes on.
    """
    sightings = 0
    polls = 0
    last_observed_at = None
    while max_polls is None or polls < max_polls:
        polls += 1
        try:
            snapshot = fetch()
        except Exception as exc:
            log.warning("fetch failed: %s", exc)
            sleep(interval_s)
            continue

        if snapshot.observed_at != last_observed_at:
            last_observed_at = snapshot.observed_at
            tracked_before = {s.closest.hex for s in tracker.in_progress()}
            completed = tracker.update(snapshot.aircraft)
            for provisional in tracker.in_progress():
                if provisional.closest.hex not in tracked_before:
                    log.info("tracking %s", summary(provisional))
            for sighting in completed:
                sightings += 1
                if enrich is not None:
                    sighting = enrich(sighting)
                reason = None if skip is None else skip(sighting)
                if reason is not None:
                    log.info("sighting %s, not posted: matches %s", summary(sighting), reason)
                    post = Post(sighting, skipped_by=reason)
                else:
                    if enrich_posted is not None:
                        sighting = enrich_posted(sighting)
                    log.info("sighting %s", summary(sighting))
                    post = Post(
                        sighting,
                        render(sighting) if render is not None else None,
                        photo(sighting) if photo is not None else None,
                    )
                posts: Manifest = {}
                for sink in sinks:
                    try:
                        went = sink(post)
                    except Exception:
                        log.exception("sink %r failed", sink)
                        continue
                    if went:
                        posts.update(went)
                if record is not None:
                    try:
                        record(post, posts)
                    except Exception:
                        log.exception("recording the sighting failed")
            if when_idle is not None and not tracker.in_progress():
                try:
                    when_idle()
                except Exception:
                    log.exception("idle housekeeping failed; carrying on")
        sleep(interval_s)
    return sightings


def default_config_path() -> Path:
    """``--config``'s default: ``$ABOVETUSTIN_CONFIG`` when set, as the Docker
    image sets it, else the path under the home directory."""
    return Path(os.environ.get("ABOVETUSTIN_CONFIG") or config_module.DEFAULT_PATH)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="abovetustin")
    commands = parser.add_subparsers(dest="command", required=True)
    config_path = default_config_path()
    run = commands.add_parser("run", help="poll the receiver, log sightings and post them")
    run.add_argument("--config", type=Path, default=config_path)
    run.add_argument("--dry-run", action="store_true", help="log and render, do not post anywhere")
    run.add_argument("-v", "--verbose", action="store_true")
    show = commands.add_parser("compose", help="print the post text for logged sightings")
    show.add_argument("--config", type=Path, default=config_path)
    show.add_argument("--last", type=int, default=10, metavar="N", help="how many, newest last")
    show.add_argument("-v", "--verbose", action="store_true")
    check = commands.add_parser(
        "check",
        help="verify the config, the receiver, the browser and the account logins, then exit",
    )
    check.add_argument("--config", type=Path, default=config_path)
    check.add_argument("-v", "--verbose", action="store_true")
    login = commands.add_parser(
        "x-login",
        help="authorize the X account in a browser and print the tokens for [x]",
        description=(
            "Prints the URL at which the posting account approves the app, then trades the "
            "code the browser comes back with for the access and refresh tokens to put in "
            "[x]. With --listen it answers the redirect URI itself and finishes on its own; "
            "otherwise run it once for the URL and again with --redirected (within the 30 "
            "seconds the code lives), or at a terminal, where it asks."
        ),
    )
    login.add_argument("--config", type=Path, default=config_path)
    login.add_argument(
        "--redirect-uri",
        default=x_module.DEFAULT_REDIRECT_URI,
        help="one of the app's callback URLs in the Developer Console (default %(default)s)",
    )
    login.add_argument(
        "--scopes", nargs="+", default=list(x_module.SCOPES), help="default: %(default)s"
    )
    login.add_argument(
        "--redirected",
        metavar="URL",
        help="the address the browser landed on after approving (or just the code in it)",
    )
    login.add_argument(
        "--listen",
        action="store_true",
        help="serve the redirect URI's port and finish when the browser arrives",
    )
    login.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    # The atproto SDK's HTTP client logs every request at INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        cfg = config_module.load(args.config)
    except config_module.ConfigError as exc:
        parser.exit(2, f"error: {exc}\n")

    if args.command == "compose":
        return _compose(cfg, args.last)
    if args.command == "check":
        return _check(cfg, args.verbose)
    if args.command == "x-login":
        return _x_login(cfg, args.redirect_uri, tuple(args.scopes), args.redirected, args.listen)

    seen = SeenCounter.load(cfg.log_path, cfg.post)
    log.info("%d posted sightings of %d aircraft in the log so far", seen.total, seen.aircraft)
    sinks: list[Sink] = [seen.post, ImageDirectory(cfg.image_dir).post]
    record = JsonlLog(cfg.log_path).post
    if args.dry_run:
        mode = "dry run, posting nowhere"
    elif cfg.bluesky is None and cfg.threads is None and cfg.x is None:
        parser.exit(
            2,
            "error: no [bluesky], [threads] or [x] section in the config; add one or run with "
            "--dry-run\n",
        )
    else:
        bluesky = threads = x = None
        accounts = []
        if cfg.bluesky is not None:
            bluesky = BlueskyPoster(cfg.bluesky, cfg.bluesky_post)
            try:
                bluesky.login()
            except Exception as exc:
                parser.exit(2, f"error: Bluesky login as {cfg.bluesky.handle} failed: {exc}\n")
            accounts.append(f"Bluesky as {cfg.bluesky.handle}")
        if cfg.threads is not None:
            threads = ThreadsPoster(cfg.threads, cfg.threads_post)
            try:
                username = threads.login()
            except Exception as exc:
                parser.exit(2, f"error: Threads login failed: {exc}\n")
            accounts.append(f"Threads as {username}")
        if cfg.x is not None:
            if not (cfg.x.access_token and cfg.x.refresh_token):
                parser.exit(2, f"error: {NO_X_TOKENS}\n")
            x = XPoster(cfg.x, cfg.x_post)
            try:
                username = x.login()
            except Exception as exc:
                parser.exit(2, f"error: X login failed: {exc}\n")
            accounts.append(f"X as @{username}")
        sinks.append(_social(bluesky, threads, x))
        mode = "posting to " + " and ".join(accounts)
        for webhook in cfg.webhooks:
            sinks.append(WebhookPoster(webhook, cfg.post).post)
        if cfg.webhooks:
            mode += f" and {len(cfg.webhooks)} webhook(s): " + ", ".join(
                w.name for w in cfg.webhooks
            )
    if args.dry_run and cfg.webhooks:
        log.info("%d webhook(s) configured; off in a dry run", len(cfg.webhooks))

    tracker = Tracker(cfg.tracker)
    log.info(
        "%s: polling %s every %s s, logging sightings to %s, images to %s",
        mode,
        cfg.source.url,
        cfg.source.poll_interval_s,
        cfg.log_path,
        cfg.image_dir if cfg.render else "nowhere (rendering disabled)",
    )

    def fetch() -> readsb.Snapshot:
        return readsb.fetch(cfg.source.url, cfg.receiver, cfg.source.timeout_s)

    routes = _route_chain(cfg)
    needs_route = skip_rules_need_route(cfg.post)
    defer_paid = routes is not None and routes.paid_last and needs_route is None
    if routes is not None and routes.paid_names:
        if defer_paid:
            log.info(
                "%s asked only for sightings the skip rules let through",
                ", ".join(routes.paid_names),
            )
        elif needs_route is not None:
            log.info(
                "%s asked for every sighting: skip rule %s needs the route",
                ", ".join(routes.paid_names),
                needs_route,
            )
        else:
            log.info(
                "%s asked for every sighting: a free source comes after it in [routes] order",
                ", ".join(routes.paid_names),
            )
    enrich = _enrich(
        routes,
        None if cfg.airlines is None else AirlineDirectory.load(cfg.airlines),
        seen,
        paid=not defer_paid,
    )
    enrich_posted = _enrich_paid(routes) if defer_paid else None

    def skip(sighting: Sighting) -> str | None:
        return skipped_by(sighting, cfg.post)

    photos = None if cfg.photos is None else PhotoLookup(cfg.photos)
    find_photo = None if photos is None or cfg.post.photo == "none" else _find_photo(photos)
    try:
        if cfg.render is None:
            poll_loop(
                fetch,
                tracker,
                sinks,
                cfg.source.poll_interval_s,
                enrich=enrich,
                skip=skip,
                enrich_posted=enrich_posted,
                photo=find_photo,
                record=record,
            )
        else:
            with Tar1090Renderer(cfg.render, cfg.receiver) as renderer:
                poll_loop(
                    fetch,
                    tracker,
                    sinks,
                    cfg.source.poll_interval_s,
                    enrich=enrich,
                    skip=skip,
                    enrich_posted=enrich_posted,
                    render=lambda s: _render_or_none(renderer, s, photos),
                    photo=find_photo,
                    record=record,
                    when_idle=renderer.reload_if_stale,
                )
    except KeyboardInterrupt:
        log.info("stopped")
    return 0


def _social(
    bluesky: BlueskyPoster | None, threads: ThreadsPoster | None, x: XPoster | None = None
) -> Sink:
    """One sink for the social accounts, Bluesky first: Threads fetches its
    images from the copies the Bluesky post uploaded, so it goes second, and
    posts text only when Bluesky failed or is not configured. X uploads its
    own and goes last; one account failing does not stop the others. The
    manifest it returns has each account's post URL, and once every account
    has had the post it goes into the Bluesky account's repository as the
    sighting's record, when the config asks for one."""

    def sink(post: Post) -> Manifest:
        posts: Manifest = {}
        images: Sequence[HostedImage] = ()
        failed = False
        if bluesky is not None:
            try:
                published = bluesky.post(post)
                if published is not None:
                    images = published.images
                    posts["bluesky"] = bluesky.post_url(published.uri) or True
            except Exception:
                log.exception("Bluesky post failed")
                failed = True
                posts["bluesky"] = False
        if threads is not None:
            if failed and post.skipped_by is None and threads.config.images == "bluesky":
                log.warning("posting to Threads without images: the Bluesky post failed")
            try:
                posted = threads.post(post, images)
                if posted is not None:
                    posts["threads"] = _url_or_true(threads.permalink, posted, "Threads")
            except Exception:
                log.exception("Threads post failed")
                posts["threads"] = False
        if x is not None:
            try:
                posted = x.post(post)
                if posted is not None:
                    posts["x"] = x.post_url(posted)
            except Exception:
                log.exception("X post failed")
                posts["x"] = False
        if bluesky is not None and posts:
            try:
                bluesky.publish_manifest(post, posts)
            except Exception:
                log.exception("recording the sighting on Bluesky failed")
        return posts

    return sink


def _url_or_true(lookup: Callable[[str], str], post_id: str, network: str) -> str | bool:
    """The post's URL, or True when the network would not say: the post is
    there either way."""
    try:
        return lookup(post_id)
    except Exception as exc:
        log.warning("%s post %s is up, but its URL could not be fetched: %s", network, post_id, exc)
        return True


def _check(cfg: config_module.Config, verbose: bool = False) -> int:
    """Fail fast on anything the service would fail on: an unreachable receiver,
    a browser that will not launch or a bad login. Exit status 0 means
    run will start cleanly.
    Webhooks are not called: the config load validated them, and a display
    that happens to be busy or off should not keep the service down. With
    ``verbose``, each webhook's URL is shown for the last logged sighting."""
    try:
        snapshot = readsb.fetch(cfg.source.url, cfg.receiver, cfg.source.timeout_s)
    except Exception as exc:
        log.error("receiver: cannot read %s: %s", cfg.source.url, exc)
        return 1
    log.info("receiver: %d aircraft with positions at %s", len(snapshot.aircraft), cfg.source.url)
    # readsb omits dbFlags when zero, so its presence proves nothing; the
    # registration and type fields come from the same database and are common.
    has_database = any(a.registration or a.aircraft_type for a in snapshot.aircraft)
    if (
        snapshot.aircraft
        and not has_database
        and any(r.military is not None for r in cfg.post.rules)
    ):
        log.warning(
            "receiver: aircraft.json carries no registrations or types, so readsb has no "
            "aircraft database and rules on military cannot match; start it with --db-file "
            "(see deploy/README.md)"
        )
    if cfg.render is not None:
        browser = cfg.render.browser_channel or "the downloaded chromium"
        problem = browser_problem(cfg.render)
        if problem:
            log.error(
                "browser: %s does not launch: %s (browser_channel in [render] names an "
                'installed browser, or "" for the chromium `playwright install chromium` '
                "downloads)",
                browser,
                problem,
            )
            return 1
        log.info("browser: %s launches", browser)
    if cfg.bluesky is None and cfg.threads is None and cfg.x is None:
        log.info("accounts: none configured; run would need --dry-run")
    if cfg.bluesky is not None:
        try:
            BlueskyPoster(cfg.bluesky, cfg.bluesky_post).login()
        except Exception as exc:
            log.error("bluesky: login as %s failed: %s", cfg.bluesky.handle, exc)
            return 1
    if cfg.threads is not None:
        try:
            ThreadsPoster(cfg.threads, cfg.threads_post).login()
        except Exception as exc:
            log.error("threads: the token was not accepted: %s", exc)
            return 1
    if cfg.x is not None:
        if not (cfg.x.access_token and cfg.x.refresh_token):
            log.error("x: %s", NO_X_TOKENS)
            return 1
        try:
            XPoster(cfg.x, cfg.x_post).login()
        except Exception as exc:
            log.error("x: the tokens were not accepted: %s", exc)
            return 1
    if cfg.aeroapi is not None:
        try:
            usage = AeroApi(cfg.aeroapi).usage()
        except Exception as exc:
            log.error("aeroapi: the key was not accepted: %s", exc)
            return 1
        log.info(
            "aeroapi: key ok; this month %s calls, $%.2f; limit %d lookups a day",
            usage.get("total_calls", "?"),
            float(usage.get("total_cost") or 0.0),
            cfg.aeroapi.daily_limit,
        )
    if cfg.airlines is not None:
        airlines = AirlineDirectory.load(cfg.airlines)
        if not airlines:
            log.error("airlines: no list at %s and the download failed", cfg.airlines.path)
            return 1
        log.info("airlines: %d known, from %s", len(airlines), cfg.airlines.path)
    log.info(
        "config ok: alarm zone %.1f km / %.0f°, %d post rules, %d webhook(s), rendering %s, "
        "route sources: %s",
        cfg.tracker.distance_alarm_m / 1000,
        cfg.tracker.elevation_alarm_deg,
        len(cfg.post.rules),
        len(cfg.webhooks),
        "on" if cfg.render else "off",
        ", ".join(cfg.routes.order) if cfg.routes and cfg.routes.order else "none",
    )
    if verbose and cfg.webhooks and cfg.log_path.exists():
        last = list(read(cfg.log_path))[-1:]
        for sighting, _ in last:
            for webhook in cfg.webhooks:
                log.info(
                    "webhook %s would call %s",
                    webhook.name,
                    render_url(webhook, Post(sighting), cfg.post),
                )
    return 0


NO_X_TOKENS = "[x] has no access_token and refresh_token yet; run abovetustin x-login"


def _x_login(
    cfg: config_module.Config,
    redirect_uri: str,
    scopes: tuple[str, ...],
    redirected: str | None,
    listen: bool = False,
) -> int:
    """Walk through X's browser authorization. Without ``redirected``, start
    one: print the URL, then wait at the redirect URI for the browser
    (``listen``), ask for the address it landed on (at a terminal), or keep
    what the exchange will need for a second run. With ``redirected``,
    finish: trade the code for the tokens and print them as the [x] lines to
    paste. The code lives 30 seconds, so the two-run way wants a quick hand."""
    if cfg.x is None:
        print(
            "error: x-login needs an [x] section with client_id (and client_secret)",
            file=sys.stderr,
        )
        return 2
    store = x_module.LoginStore(cfg.x.token_path.with_name("x_login.json"))
    if redirected is None:
        verifier, challenge = x_module.pkce_pair()
        login = x_module.Login(verifier, secrets.token_urlsafe(16), redirect_uri, scopes)
        store.save(login)
        print(
            "Open this as the account the bot will post as, and approve:\n\n"
            f"  {x_module.authorize_url(cfg.x.client_id, login, challenge)}\n",
            flush=True,
        )
        if listen:
            print(f"Waiting at {redirect_uri} for the browser...", flush=True)
            try:
                redirected = x_module.receive_redirect(redirect_uri)
            except (x_module.XError, OSError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
        elif not sys.stdin.isatty():
            print(
                "The browser then lands on the redirect URI, which need not answer; within 30 "
                "seconds, run:  abovetustin x-login --redirected '<the address in its location "
                "bar>'"
            )
            return 0
        else:
            redirected = input(
                "The browser then lands on the redirect URI, which need not answer. Within 30 "
                "seconds, paste the address in its location bar here: "
            )
    else:
        login = store.load()
        if login is None:
            print("error: no login in progress; run abovetustin x-login first", file=sys.stderr)
            return 2
    try:
        code = x_module.code_from_redirect(redirected, login.state)
        reply = x_module.exchange_code(cfg.x, login, code, timeout_s=cfg.x.timeout_s)
    except x_module.XError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    store.clear()
    granted = str(reply.get("scope", "")).split()
    missing = sorted(set(login.scopes) - set(granted))
    print(
        "Put these in the [x] section of the config (replacing any there), then run "
        "abovetustin check:\n\n"
        f'access_token = "{reply["access_token"]}"\n'
        f'refresh_token = "{reply["refresh_token"]}"\n'
    )
    print(f"Scopes granted: {' '.join(granted) or 'not reported'}")
    if missing:
        print(f"warning: not granted: {' '.join(missing)}", file=sys.stderr)
    return 0


def _compose(cfg: config_module.Config, last: int) -> int:
    """Print what the last few logged sightings would post as, for tuning
    the template and rules without posting: the Bluesky text (the shared
    [post] without an account configured), then the Threads and X texts when
    they differ from it."""
    if not cfg.log_path.exists():
        print(f"no sighting log at {cfg.log_path}", file=sys.stderr)
        return 1
    records = list(read(cfg.log_path))[-last:]
    for sighting, image_name in records:
        post = Post(sighting)
        links = tracking_links(sighting, cfg.bluesky_post.links)
        text = compose(sighting, cfg.bluesky_post, MAX_LENGTH - footer_length(links))
        reason = skipped_by(sighting, cfg.post)
        note = "" if reason is None else f", not posted: matches {reason}"
        if reason is None and cfg.bluesky is not None:
            if not bluesky_module.tagged_for(post, cfg.bluesky_post, cfg.bluesky.only_tagged):
                note = ", not posted to Bluesky: no tag in only_tagged"
        linked = "".join(f", {link.label}: {link.url}" for link in links)
        print(f"{text}\n    [{len(text)} chars, image: {image_name or 'none'}{linked}{note}]")
        if cfg.threads is not None and cfg.threads_post != cfg.bluesky_post:
            poster = ThreadsPoster(cfg.threads, cfg.threads_post)
            text = threads_module.compose_text(post, cfg.threads_post)
            tag = poster.topic_tag_for(post, text)
            note = ""
            if reason is None and not bluesky_module.tagged_for(
                post, cfg.threads_post, cfg.threads.only_tagged
            ):
                note = ", not posted to Threads: no tag in only_tagged"
            shown = text.replace("\n", "\n    ")
            print(f"    threads: {shown}\n    [{len(text)} chars, topic: {tag or 'none'}{note}]")
        if cfg.x is not None:
            x_text = x_module.compose_text(post, cfg.x_post, cfg.x.links)
            note = ""
            if reason is None and not bluesky_module.tagged_for(
                post, cfg.x_post, cfg.x.only_tagged
            ):
                note = ", not posted to X: no tag in only_tagged"
            if x_text != text or note:
                shown = x_text.replace("\n", "\n    ")
                print(f"    x: {shown}\n    [{len(x_text)} chars{note}]")
    return 0


def _route_chain(cfg: config_module.Config) -> RouteChain | None:
    """The route sources the config lists, in its order; None when route
    lookup is off. The config has already checked that each named source
    is configured."""
    if cfg.routes is None:
        return None
    sources: list[RouteSource] = []
    for name in cfg.routes.order:
        if name == ROUTE_API:
            sources.append(RouteApiSource(cfg.routes))
        elif name == STANDING_DATA:
            sources.append(StandingDataSource(cfg.routes))
        elif name == FLIGHTAWARE and cfg.aeroapi is not None:
            sources.append(AeroApi(cfg.aeroapi))
        else:
            raise ValueError(f"unknown or unconfigured route source {name!r}")
    r = cfg.routes
    plausibility = Plausibility(
        r.max_off_route_m, r.max_past_end_m, r.low_altitude_m, r.terminal_radius_m
    )
    return RouteChain(sources, plausibility)


def _enrich(
    routes: RouteChain | None,
    airlines: AirlineDirectory | None,
    seen: SeenCounter | None = None,
    *,
    paid: bool = True,
) -> Enrich:
    """Attach what the callsign tells us: its route, from the first source in
    the chain with a believable answer, and the airline flying it; and what
    the log tells us, how many times this aircraft has been posted. With
    ``paid=False`` the paid route sources are left for ``_enrich_paid``."""

    def enrich(sighting: Sighting) -> Sighting:
        closest = sighting.closest
        if closest.is_anonymous:
            return sighting
        route = None if routes is None else routes.route_for(closest, paid=paid)
        operator = None if airlines is None else airlines.name(closest.flight)
        count = None if seen is None else seen.seen(closest.hex)
        return replace(sighting, route=route, operator=operator, seen=count)

    return enrich


def _enrich_paid(routes: RouteChain) -> Enrich:
    """The second step of enrichment, for a sighting that is going to be
    posted: ask the paid route sources, if the free ones found nothing."""

    def enrich(sighting: Sighting) -> Sighting:
        closest = sighting.closest
        if sighting.route is not None or closest.is_anonymous:
            return sighting
        return replace(sighting, route=routes.paid_route_for(closest))

    return enrich


def _find_photo(photos: PhotoLookup) -> FindPhoto:
    """The post's photo hook: the planespotters.net photo for the aircraft, cached
    by address, so the renderer's own lookup for the panel costs nothing more."""

    def find(sighting: Sighting) -> Photo | None:
        return photos.lookup(sighting.closest.hex)

    return find


def _render_or_none(
    renderer: Tar1090Renderer, sighting: Sighting, photos: PhotoLookup | None = None
) -> MapImage | None:
    closest = sighting.closest
    photo = None if photos is None else photos.lookup(closest.hex)
    try:
        return renderer.render(closest.hex, (closest.lat_deg, closest.lon_deg), photo)
    except RenderError as exc:
        log.warning("no image for %s: %s", sighting.closest.ident, exc)
        return None
