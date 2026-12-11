"""Send a sighting to anything that takes an HTTP request: a display, a
home-automation hub, a script.

A webhook is a URL template. ``${text}`` in it is the webhook's own
rendered template, URL-encoded; any post variable may appear as well. The
webhook may carry rules of its own that swap in another template when
their conditions hold, as the post rules do for the post. It fires for
sightings that are being posted, optionally only those that matched
certain rules' tags and only within certain hours, so a clock on the wall
can announce the helicopter and not the two hundred airliners.

The receiver may take its time (a scrolling display answers when the
scroll is done), and the poll loop runs every second, so each webhook
sends from its own background worker, one request at a time in order.
Failures are logged from there; the sink itself never raises.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import time
from string import Template
from urllib.parse import quote
from urllib.request import Request, urlopen

from abovetustin import __version__
from abovetustin.post import Manifest, Post
from abovetustin.post.template import (
    PostConfig,
    Rule,
    hours_within,
    matched_tags,
    variables,
)

log = logging.getLogger(__name__)

USER_AGENT = f"abovetustin/{__version__}"
METHODS = ("POST", "GET")

#: What a webhook's URL may use besides the post variables.
URL_ONLY_VARIABLES = {"text": "the webhook's template rendered and URL-encoded"}


@dataclass(frozen=True, slots=True)
class WebhookConfig:
    name: str
    #: A template; ``${text}`` and the post variables are URL-encoded into it.
    url: str
    #: What ``${text}`` renders; None means the post template.
    template: str | None = None
    #: Rules with a template of their own: the first whose conditions hold
    #: replaces ``template`` for that sighting (say the route, when it is known).
    rules: tuple[Rule, ...] = ()
    #: Fire only when a matched rule carries one of these tags; empty means always.
    only_tagged: frozenset[str] = frozenset()
    #: Local-time window, as for rules; None means always.
    hours: tuple[time, time] | None = None
    method: str = "POST"
    timeout_s: float = 30.0


#: Sends one request: (method, url, timeout_s) -> HTTP status.
Send = Callable[[str, str, float], int]


def render_url(webhook: WebhookConfig, post: Post, config: PostConfig) -> str:
    """The URL to call for ``post``, every variable URL-encoded. The text comes
    from the first of the webhook's rules that holds, else its template, else
    the post template."""
    values = variables(post.sighting, config.tz)
    local = post.sighting.closest.observed_at.astimezone(config.tz)
    template = next(
        (r.template for r in webhook.rules if r.template and r.matches(post.sighting, local)),
        webhook.template or config.template,
    )
    text = Template(template).substitute(values)
    encoded = {key: quote(value, safe="") for key, value in values.items()}
    encoded["text"] = quote(text, safe="")
    return Template(webhook.url).substitute(encoded)


def should_fire(webhook: WebhookConfig, post: Post, config: PostConfig) -> bool:
    """Whether ``webhook`` wants this post: it is being posted, it carries one
    of the wanted tags (if any are wanted), and the hour suits."""
    if post.skipped_by is not None:
        return False
    if webhook.only_tagged and not (webhook.only_tagged & set(matched_tags(post.sighting, config))):
        return False
    local = post.sighting.closest.observed_at.astimezone(config.tz)
    return hours_within(local.time(), webhook.hours)


class WebhookPoster:
    """A :data:`Sink`: queues matching posts for one background sender."""

    def __init__(
        self, webhook: WebhookConfig, post_config: PostConfig, send: Send | None = None
    ) -> None:
        self.webhook = webhook
        self.post_config = post_config
        self._send = send or send_request
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._worker = threading.Thread(
            target=self._run, name=f"webhook-{webhook.name}", daemon=True
        )
        self._worker.start()

    def post(self, post: Post) -> Manifest | None:
        """Queue the request; returns the webhook's entry for the manifest
        (its name, True) once it is queued, None when it did not fire."""
        if not should_fire(self.webhook, post, self.post_config):
            return None
        self._queue.put(render_url(self.webhook, post, self.post_config))
        return {self.webhook.name: True}

    def close(self, timeout_s: float | None = None) -> None:
        """Finish what is queued and stop the worker."""
        self._queue.put(None)
        self._worker.join(timeout_s)

    def _run(self) -> None:
        while True:
            url = self._queue.get()
            if url is None:
                return
            try:
                status = self._send(self.webhook.method, url, self.webhook.timeout_s)
            except Exception as exc:
                log.warning("webhook %s failed: %s", self.webhook.name, exc)
                continue
            if 200 <= status < 300:
                log.info("webhook %s: %d %s", self.webhook.name, status, _text_of(url))
            else:
                log.warning("webhook %s answered %d", self.webhook.name, status)


def _text_of(url: str) -> str:
    """The query part of the URL, decoded, for the log; never the host."""
    from urllib.parse import unquote

    _, _, query = url.partition("?")
    return unquote(query)[:120]


def send_request(method: str, url: str, timeout_s: float) -> int:
    request = Request(
        url,
        method=method,
        data=b"" if method == "POST" else None,
        headers={"User-Agent": USER_AGENT, "Content-Length": "0"}
        if method == "POST"
        else {"User-Agent": USER_AGENT},
    )
    with urlopen(request, timeout=timeout_s) as response:
        return int(response.status)
