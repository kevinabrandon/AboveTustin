"""Post sightings to X through the X API v2.

The post is the Bluesky one cut to X's 280 characters, with the same images
uploaded again and given the same alt text. Requests carry an OAuth 2.0
user access token for the posting account, which lasts two hours; the bot
trades the refresh token for a new pair before each one runs out and keeps
the current pair in a small file under the data directory, since X retires
a refresh token once it has been used. The pair in the config is only the
first; a new pair there starts over. (OAuth 1.0a, with its tokens that
never expired, is closed to new apps and retires in March 2027.)

X charges for the API per request, and the prices shape the defaults here.
A plain post costs about a cent and a half, but a post that carries a URL
costs about thirteen times as much, so the tracking links are left off
unless the config asks for them (and with them the photo credit, which is a
link, so the aircraft photo too). Setting the alt text is a separate
request at a third of a cent per image, which can be turned off. Only
sightings with certain tags need go to X at all: see only_tagged. The
prices are from X's pricing page in December 2026 and change without
notice; the Developer Console has the current ones and takes a spending cap.
"""

from __future__ import annotations

import json
import logging
import secrets
from base64 import b64encode, urlsafe_b64encode
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from abovetustin import __version__
from abovetustin.post import Post
from abovetustin.post.bluesky import credit, post_images, tagged_for
from abovetustin.post.links import Link, tracking_links
from abovetustin.post.template import PostConfig, compose

log = logging.getLogger(__name__)

#: X allows 280 characters of text on an account without Premium.
MAX_LENGTH = 280
#: Every URL in a post counts as a t.co link of this many characters.
URL_LENGTH = 23
#: X allows 1,000 characters of alt text per image.
MAX_ALT_LENGTH = 1000
API = "https://api.x.com/2"
TOKEN_URL = f"{API}/oauth2/token"
AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
#: What the bot needs: read and write posts, read its own user, upload
#: media, and a refresh token.
SCOPES = ("tweet.read", "tweet.write", "users.read", "media", "offline.access")
#: Where the browser lands after the account approves the app: x-login
#: listens there itself, or the address it shows is pasted back within the
#: 30 seconds the code lives.
DEFAULT_REDIRECT_URI = "http://localhost:8765/callback"
#: How long x-login waits at the redirect URI for the browser.
LISTEN_TIMEOUT_S = 600.0
USER_AGENT = f"abovetustin/{__version__}"
#: Refresh the access token when it has less than this of its two hours left.
REFRESH_WHEN_LEFT = timedelta(minutes=10)

#: One HTTP request: (method, url, headers, body, timeout_s) -> the JSON reply.
Transport = Callable[[str, str, dict[str, str], bytes | None, float], dict]


class XError(Exception):
    """X refused or could not be reached; the message says why."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class XConfig:
    #: The app's OAuth 2.0 client id and secret.
    client_id: str
    client_secret: str
    #: The posting account's first access token and refresh token, with the
    #: SCOPES; from ``abovetustin x-login``. Empty until then.
    access_token: str
    refresh_token: str
    #: Where the current token pair is kept once the first has been refreshed.
    token_path: Path
    #: Write the tracking links (and the photo credit, so the photo) under the
    #: text. Off by default: a post with a URL costs far more.
    links: bool = False
    #: Give each image its alt text, one more request per image.
    alt_text: bool = True
    timeout_s: float = 30.0
    #: Post only sightings that matched a rule with one of these tags; empty means all.
    only_tagged: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TokenState:
    """The token pair in use. ``source`` is the config's refresh token it
    descends from, so a new pair in the config starts over."""

    source: str
    access_token: str
    refresh_token: str
    #: Unknown for the pair straight from the config.
    expires_at: datetime | None = None


class TokenStore:
    """``TokenState`` as a JSON file, readable by its owner only."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self, access_token: str, refresh_token: str) -> TokenState:
        fresh = TokenState(refresh_token, access_token, refresh_token)
        try:
            data = json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            return fresh
        if not isinstance(data, dict) or data.get("source") != refresh_token:
            return fresh
        try:
            expires = data.get("expires_at")
            return TokenState(
                refresh_token,
                data["access_token"],
                data["refresh_token"],
                None if expires is None else datetime.fromisoformat(expires),
            )
        except (KeyError, TypeError, ValueError):
            return fresh

    def save(self, state: TokenState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "source": state.source,
                    "access_token": state.access_token,
                    "refresh_token": state.refresh_token,
                    "expires_at": None
                    if state.expires_at is None
                    else state.expires_at.isoformat(),
                },
                indent=2,
            )
            + "\n"
        )
        tmp.chmod(0o600)
        tmp.replace(self.path)


def footer(links: list[Link]) -> str:
    """The links under the text, one per line, each with its label."""
    return "".join(f"\n{link.label}: {link.url}" for link in links)


def footer_length(links: list[Link]) -> int:
    """How much of the 280 characters the footer takes, as X counts it."""
    return sum(len(f"\n{link.label}: ") + URL_LENGTH for link in links)


def post_links(post: Post, post_config: PostConfig, links: bool) -> list[Link]:
    """The links the post carries: none unless the config asks for them."""
    if not links:
        return []
    out = tracking_links(post.sighting, post_config.links)
    photo = post.photo if post_config.photo != "none" else None
    if photo is not None and photo.link:
        out.append(credit(photo))
    return out


def compose_text(post: Post, post_config: PostConfig, links: bool = False) -> str:
    """The post's text, with the links written out under it when they are on,
    within X's limit."""
    out = post_links(post, post_config, links)
    text = compose(post.sighting, post_config, MAX_LENGTH - footer_length(out))
    return text + footer(out)


def images_for(post: Post, post_config: PostConfig, links: bool) -> list[tuple[bytes, str]]:
    """The images to upload, each with its alt text: the map, and the aircraft
    photo only when the links are on, since its credit is a link."""
    config = post_config if links else replace(post_config, photo="none")
    return [(data, alt) for data, alt, _width, _height in post_images(post, config)]


class XPoster:
    def __init__(
        self,
        config: XConfig,
        post_config: PostConfig,
        transport: Transport | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.post_config = post_config
        self._transport = transport or _urllib_transport
        self._clock = clock or (lambda: datetime.now(UTC))
        self._store = TokenStore(config.token_path)
        self._state: TokenState | None = None
        self.username: str | None = None

    @property
    def state(self) -> TokenState:
        """The token pair in use: the config's, or the one that replaced it."""
        if self._state is None:
            self._state = self._store.load(self.config.access_token, self.config.refresh_token)
        return self._state

    def login(self) -> str:
        """Check the tokens against the account they belong to, refreshing
        them if need be; returns the username. Raises XError when X does not
        accept them. (One read of the bot's own user, billed at a fraction of
        a cent.)"""
        self._state = self._store.load(self.config.access_token, self.config.refresh_token)
        self._store.save(self._state)
        me = self._request("GET", f"{API}/users/me")["data"]
        self.username = str(me.get("username") or me["id"])
        log.info("logged in to X as @%s", self.username)
        return self.username

    def post(self, post: Post) -> str | None:
        """Send the post with its images; returns the post id, or None when a
        skip rule held, or the post has none of the tags this account is
        limited to, and nothing was sent."""
        if post.skipped_by is not None:
            return None
        if not tagged_for(post, self.post_config, self.config.only_tagged):
            log.debug("not posted to X: no tag in %s", sorted(self.config.only_tagged))
            return None
        text = compose_text(post, self.post_config, self.config.links)
        media_ids = [
            self._upload(data, alt)
            for data, alt in images_for(post, self.post_config, self.config.links)
        ]
        body: dict = {"text": text}
        if media_ids:
            body["media"] = {"media_ids": media_ids}
        reply = self._request("POST", f"{API}/tweets", json_body=body)
        log.info("posted to X: %s", text.replace("\n", " / "))
        return str(reply["data"]["id"])

    def post_url(self, post_id: str) -> str:
        """Where the post with this id is read. X redirects ``i/status`` to the
        right account, for when the username is not known."""
        return f"https://x.com/{self.username or 'i'}/status/{post_id}"

    def _upload(self, data: bytes, alt: str) -> str:
        """Upload one image and, when asked, set its alt text; returns the media id."""
        media_type = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
        body, content_type = multipart({"media_category": "tweet_image"}, "media", media_type, data)
        reply = self._request("POST", f"{API}/media/upload", body=body, content_type=content_type)
        media_id = str(reply["data"]["id"])
        if self.config.alt_text and alt:
            self._request(
                "POST",
                f"{API}/media/metadata",
                json_body={
                    "id": media_id,
                    "metadata": {"alt_text": {"text": alt[:MAX_ALT_LENGTH]}},
                },
            )
        return media_id

    def _request(
        self,
        method: str,
        url: str,
        json_body: dict | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> dict:
        """One request as the account, refreshing the access token first when
        it is about to expire, and once more if X turns it down anyway."""
        if json_body is not None:
            body = json.dumps(json_body).encode()
            content_type = "application/json"
        if self.state.expires_at is not None and (
            self.state.expires_at - self._clock() <= REFRESH_WHEN_LEFT
        ):
            self._refresh()
        try:
            return self._send(method, url, body, content_type)
        except XError as exc:
            if exc.status != 401:
                raise
            log.info("X turned the access token down; refreshing it")
            self._refresh()
            return self._send(method, url, body, content_type)

    def _send(self, method: str, url: str, body: bytes | None, content_type: str | None) -> dict:
        headers = {
            "Authorization": f"Bearer {self.state.access_token}",
            "User-Agent": USER_AGENT,
        }
        if content_type is not None:
            headers["Content-Type"] = content_type
        return self._transport(method, url, headers, body, self.config.timeout_s)

    def _refresh(self) -> None:
        """Trade the refresh token for a new access token and refresh token
        and keep them. X retires the old refresh token, so a failure here
        that is X's refusal means a new pair is needed in the config."""
        state = self.state
        headers = {
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        form = {"grant_type": "refresh_token", "refresh_token": state.refresh_token}
        if self.config.client_secret:
            basic = b64encode(f"{self.config.client_id}:{self.config.client_secret}".encode())
            headers["Authorization"] = f"Basic {basic.decode()}"
        else:
            form["client_id"] = self.config.client_id
        try:
            data = self._transport(
                "POST", TOKEN_URL, headers, urlencode(form).encode(), self.config.timeout_s
            )
            access = str(data["access_token"])
            refresh = str(data.get("refresh_token") or state.refresh_token)
            expires_at = self._clock() + timedelta(seconds=int(data["expires_in"]))
        except XError as exc:
            raise XError(
                f"X token refresh failed: {exc}; if the refresh token was used elsewhere, put a "
                "new access_token and refresh_token in the config",
                exc.status,
            ) from None
        except (KeyError, TypeError, ValueError) as exc:
            raise XError(f"X token refresh failed: unexpected reply ({exc!r})") from None
        self._state = replace(
            state, access_token=access, refresh_token=refresh, expires_at=expires_at
        )
        self._store.save(self._state)
        log.info("refreshed the X tokens; the access token expires %s", expires_at.isoformat())


def multipart(
    fields: dict[str, str], file_field: str, media_type: str, data: bytes
) -> tuple[bytes, str]:
    """A multipart/form-data body with these fields and one file; returns the
    body and its Content-Type with the boundary."""
    boundary = "abovetustin" + secrets.token_hex(12)
    extension = media_type.split("/", 1)[1]
    lines: list[bytes] = []
    for name, value in fields.items():
        lines += [
            f"--{boundary}".encode(),
            f'Content-Disposition: form-data; name="{name}"'.encode(),
            b"",
            value.encode(),
        ]
    disposition = (
        f'Content-Disposition: form-data; name="{file_field}"; filename="image.{extension}"'
    )
    lines += [
        f"--{boundary}".encode(),
        disposition.encode(),
        f"Content-Type: {media_type}".encode(),
        b"",
        data,
        f"--{boundary}--".encode(),
        b"",
    ]
    return b"\r\n".join(lines), f"multipart/form-data; boundary={boundary}"


def _urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float
) -> dict:
    """One request to the X API; the tokens travel in the Authorization header,
    never in a log line. Errors come back as XError with X's message."""
    request = Request(url, data=body, method=method, headers=headers)
    try:
        with urlopen(request, timeout=timeout_s) as response:
            return json.loads(response.read().decode())
    except HTTPError as exc:
        text = exc.read().decode(errors="replace")
        raise XError(describe_error(exc.code, text), exc.code) from None
    except URLError as exc:
        raise XError(f"cannot reach X: {exc.reason}") from None
    except TimeoutError:
        raise XError(f"X did not answer in {timeout_s:.0f} s") from None


def describe_error(status: int, body: str) -> str:
    """X's title and detail out of an error reply (or the messages of its
    older errors list, or an OAuth error), or the bare status."""
    try:
        reply = json.loads(body)
    except ValueError:
        return f"HTTP {status}"
    if not isinstance(reply, dict):
        return f"HTTP {status}"
    title = reply.get("title") or reply.get("error")
    detail = reply.get("detail") or reply.get("error_description")
    if title or detail:
        if title and detail and title != detail:
            return f"HTTP {status}: {title}: {detail}"
        return f"HTTP {status}: {title or detail}"
    messages = [
        str(e.get("message") or e.get("detail"))
        for e in reply.get("errors", [])
        if isinstance(e, dict) and (e.get("message") or e.get("detail"))
    ]
    if messages:
        return f"HTTP {status}: {'; '.join(messages)}"
    return f"HTTP {status}"


# -- Getting the first token pair: Authorization Code with PKCE --------------
#
# The Developer Console hands out a token pair for the app's own account, but
# without the media scope, so an image upload gets a bare 403. The pair the
# bot needs comes from the browser flow instead: the account approves the app
# at an authorize URL and lands on the redirect URI with a code, which is
# traded for the tokens. ``abovetustin x-login`` drives it.


@dataclass(frozen=True, slots=True)
class Login:
    """A browser authorization in progress: what the code exchange will need."""

    verifier: str
    state: str
    redirect_uri: str
    scopes: tuple[str, ...]


def pkce_pair(verifier: str | None = None) -> tuple[str, str]:
    """A PKCE code verifier and its S256 challenge."""
    verifier = verifier or secrets.token_urlsafe(64)
    digest = sha256(verifier.encode("ascii")).digest()
    return verifier, urlsafe_b64encode(digest).decode().rstrip("=")


def authorize_url(client_id: str, login: Login, challenge: str) -> str:
    """Where the account's owner approves the app in a browser."""
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": login.redirect_uri,
        "scope": " ".join(login.scopes),
        "state": login.state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


def code_from_redirect(text: str, state: str) -> str:
    """The authorization code out of the URL the browser landed on (or the bare
    code, pasted on its own). Raises XError when X refused or the state is wrong."""
    text = text.strip()
    if "?" not in text and "=" not in text:
        return text
    params = {k: v[0] for k, v in parse_qs(urlsplit(text).query).items()}
    if "error" in params:
        raise XError(
            f"X refused: {params['error']}: {params.get('error_description', '')}".rstrip(": ")
        )
    if params.get("state") != state:
        raise XError("the state in the URL is not the one this login started with; start over")
    try:
        return params["code"]
    except KeyError:
        raise XError("no code in the URL; paste the whole address the browser landed on") from None


def exchange_code(
    config: XConfig,
    login: Login,
    code: str,
    transport: Transport | None = None,
    timeout_s: float = 30.0,
) -> dict:
    """Trade the authorization code for the token reply: access_token,
    refresh_token, expires_in and the scope granted."""
    headers = {"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"}
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": login.redirect_uri,
        "code_verifier": login.verifier,
        "client_id": config.client_id,
    }
    if config.client_secret:
        basic = b64encode(f"{config.client_id}:{config.client_secret}".encode()).decode()
        headers["Authorization"] = f"Basic {basic}"
    reply = (transport or _urllib_transport)(
        "POST", TOKEN_URL, headers, urlencode(form).encode(), timeout_s
    )
    if "access_token" not in reply or "refresh_token" not in reply:
        raise XError(f"unexpected token reply: {sorted(reply)}")
    return reply


class LoginStore:
    """The ``Login`` in progress as a JSON file beside the token file, so the
    command can be run twice: once to print the URL, once with the result."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Login | None:
        try:
            data = json.loads(self.path.read_text())
            return Login(
                data["verifier"], data["state"], data["redirect_uri"], tuple(data["scopes"])
            )
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return None

    def save(self, login: Login) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "verifier": login.verifier,
            "state": login.state,
            "redirect_uri": login.redirect_uri,
            "scopes": list(login.scopes),
        }
        self.path.write_text(json.dumps(data) + "\n")
        self.path.chmod(0o600)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def receive_redirect(redirect_uri: str, timeout_s: float = LISTEN_TIMEOUT_S) -> str:
    """Serve the redirect URI's host and port for one request, the browser
    arriving from X, and return the address it asked for. The browser gets a
    line saying it can be closed."""
    parts = urlsplit(redirect_uri)
    landed: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            landed["path"] = self.path
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"abovetustin has the code; this tab can be closed.\n")

        def log_message(self, format: str, *args: object) -> None:
            pass

    with HTTPServer((parts.hostname or "localhost", parts.port or 80), Handler) as server:
        server.timeout = timeout_s
        server.handle_request()
    if "path" not in landed:
        raise XError(f"no browser arrived at {redirect_uri} within {timeout_s:.0f} s")
    return f"{parts.scheme}://{parts.netloc}{landed['path']}"
