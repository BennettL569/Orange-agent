"""The release feed: which Orange versions exist, on which channel, and where their files are.

The feed is GitHub's "list releases" answer (``GET /repos/{owner}/{repo}/releases``): a JSON array of
objects with ``tag_name``, ``draft``, ``prerelease``, ``published_at``, ``html_url`` and ``assets: [{name,
browser_download_url}]``. Only these keys are read, so a self-hosted copy (for users who cannot reach
GitHub, and for tests) can be written by hand in the same shape.

Where it comes from (:func:`resolve_feed`): ``ORANGE_UPDATE_FEED`` > ``[updates] feed_url`` >
:data:`DEFAULT_FEED_URL`. Accepted are ``https://`` URLs and local files (``file://`` URL or absolute
path). Plain ``http://`` is refused: the feed decides which installer runs. A request carries no
identifiers: a generic User-Agent, no version, no cookies, no authorization header.

A release is *installable* when its assets include ``SHA256SUMS`` (made by ``scripts/build_release.sh``);
its files are then in the folder of that asset (:attr:`Release.source`), which is what
``packaging/install.sh --source`` takes. Drafts and tags that are not versions are skipped.

Channels: ``stable`` offers releases that are neither marked as pre-releases on GitHub nor pre-release
versions; ``beta`` offers every release (the newest wins, stable or not).

Demo mode (``ORANGE_RUNTIME=demo``) never touches the network: there a release list or release folder is
read only from a local file (:func:`ensure_feed_allowed`; the CLI and the server apply the same rule).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict

from orange_core.updates.errors import (
    FeedLocationInvalid,
    UpdateFeedInvalid,
    UpdateFeedNotFound,
    UpdateFeedUnavailable,
    UpdatesOffline,
)
from orange_core.updates.versions import Version, parse_version

__all__ = [
    "DEFAULT_FEED_URL",
    "DEFAULT_REPOSITORY",
    "ENV_RUNTIME",
    "ENV_UPDATE_FEED",
    "Channel",
    "Release",
    "check_feed_location",
    "demo_runtime",
    "ensure_feed_allowed",
    "feed_host",
    "fetch_feed",
    "fetch_release_file",
    "local_path",
    "parse_feed",
    "resolve_feed",
    "select_release",
]

Channel = Literal["stable", "beta"]

#: The GitHub repository of Orange. ``packaging/install.sh`` (``ORANGE_REPO_URL``) names the same one; a
#: test keeps the two in step.
DEFAULT_REPOSITORY = "BennettL569/Orange-agent"
DEFAULT_FEED_URL = f"https://api.github.com/repos/{DEFAULT_REPOSITORY}/releases?per_page=30"
ENV_UPDATE_FEED = "ORANGE_UPDATE_FEED"
#: ``ORANGE_RUNTIME=demo`` selects the demo runtime (the same test as ``orange_server.settings``).
ENV_RUNTIME = "ORANGE_RUNTIME"
FEED_TIMEOUT_S = 10.0
#: The release list of a few dozen releases is far below this; anything larger is not a feed.
MAX_FEED_BYTES = 4 * 1024 * 1024
#: Release files fetched by ``orange self update`` before it runs anything (``SHA256SUMS``, ``install.sh``).
MAX_RELEASE_FILE_BYTES = 2 * 1024 * 1024
#: GitHub answers a release download with one redirect (to its file storage).
MAX_REDIRECTS = 5
USER_AGENT = "orange-update-check"
_UNSAFE_URL_CHARS = frozenset(" \"'\\<>`\n\r\t")


def check_feed_location(value: str) -> str:
    """Validate a feed location; returns it normalized (``~`` expanded). Raises ``ValueError``."""
    text = value.strip()
    if not text:
        raise ValueError("the feed location is empty")
    if "\x00" in text:
        raise ValueError("the feed location contains a NUL character")
    if text.startswith("~"):
        text = str(Path(text).expanduser())
    if text.startswith("/"):
        return text
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme == "file":
        if parts.netloc not in ("", "localhost") or not unquote(parts.path).startswith("/"):
            raise ValueError(f"not a local file URL: {text!r}")
        return text
    if scheme == "https":
        if not parts.hostname:
            raise ValueError(f"no host in {text!r}")
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise ValueError("a feed URL must not contain a user name or password")
        if any(ch in _UNSAFE_URL_CHARS for ch in text):
            raise ValueError(f"the feed URL contains spaces or quotes: {text!r}")
        return text
    if scheme == "http":
        raise ValueError("plain http:// is not accepted for the release feed; use https://")
    raise ValueError(
        f"the release feed must be an https:// URL, a file:// URL or an absolute path, not {text!r}"
    )


def local_path(location: str) -> Path | None:
    """The file of a local feed location (``file://`` URL or absolute path); ``None`` for a URL."""
    if location.startswith("/"):
        return Path(location)
    parts = urlsplit(location)
    if parts.scheme.lower() == "file":
        return Path(unquote(parts.path))
    return None


def resolve_feed(config_feed: str | None = None, *, environ: Mapping[str, str] | None = None) -> str:
    """The feed to read: ``ORANGE_UPDATE_FEED`` > ``config_feed`` (``[updates] feed_url``) > the default."""
    env = (os.environ if environ is None else environ).get(ENV_UPDATE_FEED, "").strip()
    raw, origin = (
        (env, "env") if env else ((config_feed, "config") if config_feed else (DEFAULT_FEED_URL, "default"))
    )
    try:
        return check_feed_location(raw)
    except ValueError as exc:
        raise FeedLocationInvalid(str(exc), details={"origin": origin, "variable": ENV_UPDATE_FEED}) from exc


def feed_host(location: str) -> str | None:
    """The host a check contacts (``api.github.com``); ``None`` for a local feed."""
    if local_path(location) is not None:
        return None
    return urlsplit(location).hostname


def demo_runtime(environ: Mapping[str, str] | None = None) -> bool:
    """``ORANGE_RUNTIME=demo`` is set (demo mode, which never touches the network)."""
    return (os.environ if environ is None else environ).get(ENV_RUNTIME, "").strip().lower() == "demo"


def ensure_feed_allowed(location: str, *, demo: bool) -> None:
    """Demo mode never touches the network: there a release list (or a release folder) is read only from a
    local file. Raises :class:`UpdatesOffline` for any other location in demo mode."""
    if demo and local_path(location) is None:
        raise UpdatesOffline(
            f"demo mode never touches the network, so {feed_host(location) or location} is not contacted",
            details={"feed": location},
        )


class Release(BaseModel):
    """One release of the feed."""

    model_config = ConfigDict(frozen=True)

    version: str
    """Normalized version (``0.2.0b1``)."""
    tag: str
    """The tag as published (``v0.2.0b1``)."""
    prerelease: bool = False
    """Marked as a pre-release in the feed."""
    published_at: str | None = None
    url: str | None = None
    """The release page (https only)."""
    source: str | None = None
    """Folder of the release files (https URL without trailing slash, or a local path); ``None``: the
    release has no ``SHA256SUMS`` and cannot be installed by ``orange self update``."""
    has_installer: bool = False
    """``install.sh`` is one of the release files."""

    @property
    def parsed(self) -> Version:
        version = parse_version(self.version)
        assert version is not None  # validated by parse_feed
        return version

    @property
    def is_beta(self) -> bool:
        """Offered on the beta channel only."""
        return self.prerelease or self.parsed.is_prerelease

    @property
    def installable(self) -> bool:
        return self.source is not None and self.has_installer


def _asset_folder(url: object, base_dir: Path | None) -> str | None:
    """Folder of a release file: the https URL without its last segment, or the local file's folder."""
    if not isinstance(url, str) or not url.strip():
        return None
    url = url.strip()
    if url.startswith("https://"):
        try:
            check_feed_location(url)
        except ValueError:
            return None
        return url.rsplit("/", 1)[0]
    path = local_path(url)
    if path is None and base_dir is not None and "://" not in url:
        path = base_dir / url  # a local feed may name its files relative to itself
    if path is None:
        return None  # http:// and other schemes are never used
    return str(path.parent)


def parse_feed(data: Any, *, feed: str) -> list[Release]:
    """Releases of a feed answer, newest first. Raises :class:`UpdateFeedInvalid` for a wrong shape."""
    if not isinstance(data, list):
        raise UpdateFeedInvalid("the release feed is not a list of releases", details={"feed": feed})
    local = local_path(feed)
    base_dir = local.parent if local is not None else None
    releases: dict[Version, Release] = {}
    for item in data:
        if not isinstance(item, dict) or item.get("draft") is True:
            continue
        tag = item.get("tag_name")
        version = parse_version(tag)
        if version is None or not isinstance(tag, str):
            continue
        assets: dict[str, object] = {}
        for asset in item.get("assets") or []:
            if isinstance(asset, dict) and isinstance(asset.get("name"), str):
                assets[asset["name"]] = asset.get("browser_download_url")
        page = item.get("html_url")
        published = item.get("published_at")
        release = Release(
            version=version.public,
            tag=tag,
            prerelease=item.get("prerelease") is True,
            published_at=published if isinstance(published, str) else None,
            url=page if isinstance(page, str) and page.startswith("https://") else None,
            source=_asset_folder(assets.get("SHA256SUMS"), base_dir),
            has_installer="install.sh" in assets,
        )
        releases.setdefault(version, release)  # the same version twice: the first (newest listed) wins
    return [releases[v] for v in sorted(releases, reverse=True)]


def select_release(
    releases: list[Release], channel: Channel, *, version: str | None = None
) -> Release | None:
    """The newest release of ``channel``; with ``version``: exactly that version (any channel)."""
    if version is not None:
        wanted = parse_version(version)
        return next((r for r in releases if wanted is not None and r.parsed == wanted), None)
    candidates = releases if channel == "beta" else [r for r in releases if not r.is_beta]
    return max(candidates, key=lambda r: r.parsed, default=None)


def _read_local(path: Path, *, limit: int, feed: str) -> bytes:
    try:
        if path.stat().st_size > limit:
            raise UpdateFeedUnavailable(f"{path} is too large", details={"feed": feed, "reason": "too_large"})
        return path.read_bytes()
    except FileNotFoundError as exc:
        raise UpdateFeedNotFound(f"{path} does not exist", details={"feed": feed}) from exc
    except OSError as exc:
        raise UpdateFeedUnavailable(
            f"{path} cannot be read: {exc.strerror or exc}",
            details={"feed": feed, "error": type(exc).__name__},
        ) from exc


def _get(url: str, *, client: httpx.Client | None, limit: int, feed: str, accept: str) -> bytes:
    own = client is None
    http = client or httpx.Client(timeout=FEED_TIMEOUT_S, follow_redirects=False)
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    try:
        target = httpx.URL(url)
        for _ in range(MAX_REDIRECTS + 1):
            # redirects are followed by hand: a non-https address is refused before it is requested
            with http.stream("GET", target, headers=headers, follow_redirects=False) as response:
                if response.is_redirect:
                    target = response.url.join(response.headers.get("location", ""))
                    if target.scheme != "https":
                        raise UpdateFeedUnavailable(
                            f"{url} redirected to a non-https address",
                            details={"feed": feed, "reason": "redirect"},
                        )
                    continue
                return _read_body(response, url=url, limit=limit, feed=feed)
        raise UpdateFeedUnavailable(f"{url} redirected too often", details={"feed": feed, "reason": "redirect"})
    except httpx.HTTPError as exc:
        raise UpdateFeedUnavailable(
            f"{url} could not be read ({type(exc).__name__})",
            details={"feed": feed, "error": type(exc).__name__},
        ) from exc
    finally:
        if own:
            http.close()


def _read_body(response: httpx.Response, *, url: str, limit: int, feed: str) -> bytes:
    if response.status_code == 404:
        raise UpdateFeedNotFound(f"{url} answered 404", details={"feed": feed, "status": 404})
    if response.status_code >= 400:
        raise UpdateFeedUnavailable(
            f"{url} answered HTTP {response.status_code}",
            details={"feed": feed, "status": response.status_code},
        )
    body = bytearray()
    for chunk in response.iter_bytes():
        body += chunk
        if len(body) > limit:
            raise UpdateFeedUnavailable(f"{url} is too large", details={"feed": feed, "reason": "too_large"})
    return bytes(body)


def fetch_feed(feed: str, *, client: httpx.Client | None = None) -> list[Release]:
    """Read and parse the feed (network for a URL). Raises ``UpdateFeed*`` errors."""
    path = local_path(feed)
    if path is not None:
        raw = _read_local(path, limit=MAX_FEED_BYTES, feed=feed)
    else:
        raw = _get(feed, client=client, limit=MAX_FEED_BYTES, feed=feed, accept="application/vnd.github+json")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateFeedInvalid("the release feed is not JSON", details={"feed": feed}) from exc
    return parse_feed(data, feed=feed)


def fetch_release_file(source: str, name: str, *, client: httpx.Client | None = None) -> bytes:
    """One file of a release folder (``SHA256SUMS``, ``install.sh``): https download or local read."""
    if "/" in name or name.startswith("."):
        raise ValueError(f"unexpected release file name {name!r}")
    path = local_path(source)
    if path is not None:
        return _read_local(path / name, limit=MAX_RELEASE_FILE_BYTES, feed=source)
    return _get(f"{source}/{name}", client=client, limit=MAX_RELEASE_FILE_BYTES, feed=source, accept="*/*")
