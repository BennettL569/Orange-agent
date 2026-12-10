"""Guarded downloads of open-access full texts (``docs/dev/REFERENCES.md`` §4.2).

The URL of an open-access PDF comes from a literature service's metadata, i.e. from a third party, so
every request — redirects included, which :func:`download` follows itself — is checked first:

* ``http`` / ``https`` only, no credentials in the URL, not ``localhost``;
* every address the host resolves to (or the IP literal) must be a public internet address
  (:func:`is_public_address`): a link can never make Orange talk to the user's router, a service on the
  local network or on this computer;
* the body is streamed to a file with a byte cap (``Content-Length`` checked first);
* requests are spaced by the process-wide literature rate limiters: bucket ``arxiv`` for arxiv.org (one
  request every three seconds, its terms of use), bucket ``fulltext`` (one per second) for other hosts;
  a back-off in force on the bucket (a service asked Orange to wait, e.g. arXiv's ``Retry-After`` on a
  literature request) is waited for up to :data:`MAX_WAIT_S` and refuses the download when longer, and
  a ``Retry-After`` arxiv.org sends a download holds the ``arxiv`` bucket for the literature requests too;
* the User-Agent is Orange's generic one, without the contact e-mail.

The address check resolves the name once and httpx resolves it again when it connects; a host that
changes its answer in between (DNS rebinding) is not caught. Orange runs for one user on their own
computer, and the URLs come from bibliographic metadata, not from a web page Orange is browsing.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import os
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from orange_core.literature.http import (
    RateLimiterRegistry,
    global_rate_limiters,
    parse_retry_after,
    user_agent,
)
from orange_core.references.errors import FulltextDownloadFailed, FulltextTooLarge, HostRefused

__all__ = [
    "MAX_REDIRECTS",
    "MAX_WAIT_S",
    "Downloaded",
    "Resolver",
    "check_url",
    "default_resolver",
    "download",
    "is_public_address",
    "rate_bucket",
]

MAX_REDIRECTS = 5
TIMEOUT_S = 60.0
MAX_WAIT_S = 60.0
"""A longer back-off of the host's rate bucket fails the download at once (as the literature requests
do: ``LiteratureHttp.max_retry_after``)."""
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

Resolver = Callable[[str], Awaitable[list[str]]]
"""Host name → its IP addresses (tests inject a fake; the default asks the system resolver)."""


async def default_resolver(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def is_public_address(value: str) -> bool:
    """``True`` for a global unicast address (not private, loopback, link-local, multicast, reserved,
    shared, documentation …); an IPv4-mapped IPv6 address is judged by its IPv4 address."""
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not (
        ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_private
    )


def _refuse(host: str, reason: str) -> HostRefused:
    return HostRefused(
        f"refused to download from {host or '?'}: {reason}", details={"host": host, "reason": reason}
    )


async def check_url(url: str, resolver: Resolver) -> str:
    """The host of ``url`` if Orange may download from it; raises :class:`HostRefused` otherwise."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in ("http", "https"):
        raise _refuse(host, "scheme")
    if not host:
        raise _refuse(host, "no_host")
    if parsed.username is not None or parsed.password is not None:
        raise _refuse(host, "credentials")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
        raise _refuse(host, "local_name")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if not is_public_address(str(literal)):
            raise _refuse(host, "not_public")
        return host
    try:
        addresses = await resolver(host)
    except (OSError, UnicodeError) as exc:
        raise FulltextDownloadFailed(
            f"cannot resolve {host}: {exc}", details={"host": host, "status": None, "error": "dns"}
        ) from exc
    if not addresses:
        raise FulltextDownloadFailed(
            f"cannot resolve {host}", details={"host": host, "status": None, "error": "dns"}
        )
    if not all(is_public_address(a) for a in addresses):
        raise _refuse(host, "not_public")
    return host


def rate_bucket(host: str) -> str:
    return "arxiv" if host == "arxiv.org" or host.endswith(".arxiv.org") else "fulltext"


@dataclass
class Downloaded:
    """A body saved to ``path``: the final URL (after redirects), its size, SHA-256 and content type."""

    url: str
    path: Path
    bytes: int
    sha256: str
    content_type: str


async def download(
    client: httpx.AsyncClient,
    url: str,
    dest: Path,
    *,
    limit: int,
    resolver: Resolver | None = None,
    limiters: RateLimiterRegistry | None = None,
) -> Downloaded:
    """GET ``url`` into ``dest`` (a new file Orange created; overwritten), checking every hop
    (:func:`check_url`) and the size. Raises :class:`HostRefused`, :class:`FulltextTooLarge` or
    :class:`FulltextDownloadFailed` (network error, HTTP status ≥ 400, too many redirects); ``dest`` is
    then left empty or partial for the caller to delete."""
    resolve = resolver or default_resolver
    registry = limiters or global_rate_limiters()
    current = url
    headers = {"User-Agent": user_agent(None), "Accept": "*/*"}
    for _ in range(MAX_REDIRECTS + 1):
        host = await check_url(current, resolve)
        bucket = rate_bucket(host)
        limiter = registry.get(bucket)
        wait = limiter.backoff_remaining()
        if wait > MAX_WAIT_S:
            raise FulltextDownloadFailed(
                f"{host} asked Orange to wait; {wait:.0f} s left",
                details={
                    "host": host,
                    "status": None,
                    "error": "rate_limited",
                    "retry_after": round(wait, 1),
                },
            )
        await limiter.acquire()
        try:
            async with client.stream(
                "GET", current, headers=headers, follow_redirects=False, timeout=TIMEOUT_S
            ) as response:
                if response.status_code in _REDIRECT_CODES and response.headers.get("Location"):
                    current = urljoin(str(response.url), response.headers["Location"])
                    continue
                if response.status_code >= 400:
                    retry_after = parse_retry_after(response.headers.get("Retry-After"))
                    if bucket == "arxiv" and retry_after and response.status_code in (429, 503):
                        limiter.defer(retry_after)  # arXiv asked: its API requests wait as well
                    raise FulltextDownloadFailed(
                        f"{host} answered {response.status_code}",
                        details={"host": host, "status": response.status_code, "error": "http"},
                    )
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > limit:
                    raise FulltextTooLarge(
                        f"{current} is larger than {limit} bytes", details={"host": host, "limit": limit}
                    )
                digest = hashlib.sha256()
                size = 0
                with open(dest, "wb") as fh:  # noqa: ASYNC230 - local file, small chunked writes
                    async for part in response.aiter_bytes():
                        size += len(part)
                        if size > limit:
                            raise FulltextTooLarge(
                                f"{current} is larger than {limit} bytes",
                                details={"host": host, "limit": limit},
                            )
                        digest.update(part)
                        fh.write(part)
                    fh.flush()
                    os.fsync(fh.fileno())
                return Downloaded(
                    url=str(response.url),
                    path=dest,
                    bytes=size,
                    sha256=digest.hexdigest(),
                    content_type=response.headers.get("Content-Type", ""),
                )
        except httpx.HTTPError as exc:
            raise FulltextDownloadFailed(
                f"request to {host} failed: {type(exc).__name__}",
                details={"host": host, "status": None, "error": type(exc).__name__},
            ) from exc
    raise FulltextDownloadFailed(
        f"too many redirects from {url}",
        details={"host": urlparse(url).hostname or "", "status": None, "error": "redirects"},
    )
