"""HTTP fetching for the ranking-list downloads (CCF, DOAJ, OpenAlex lists, ccf-deadlines).

A download names the hosts it contacts before it starts (``orange venue download``, the Settings
buttons). :func:`fetch` keeps that promise: every request — redirects included, which it follows itself
— must go to one of the ``hosts`` it is given, or it fails with
:class:`~orange_core.venues.errors.VenueImportError` before anything is sent to the other host. Bodies
are streamed with a size cap.

The literature User-Agent carries the user's contact e-mail only for the polite pools that ask for it
(:data:`CONTACT_HOSTS`); every other host gets the plain User-Agent (:func:`headers_for`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from orange_core.venues.errors import VenueHostRefused, VenueImportError

__all__ = ["CONTACT_HOSTS", "MAX_REDIRECTS", "Fetched", "check_host", "fetch", "headers_for"]

#: hosts whose polite pool asks for a contact e-mail in the User-Agent
CONTACT_HOSTS = frozenset({"api.openalex.org", "api.crossref.org"})
MAX_REDIRECTS = 5
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


@dataclass
class Fetched:
    """A finished response: status, final URL, headers and the (size-capped) body."""

    status: int
    url: str
    content: bytes
    headers: Mapping[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        import json

        return json.loads(self.content)


def check_host(url: str, hosts: Iterable[str]) -> str:
    """The host of ``url``; raises :class:`~orange_core.venues.errors.VenueHostRefused` when it is not one
    of ``hosts`` or the URL is not ``https`` (``http`` only for ``localhost`` / ``127.0.0.1``)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    allowed = {h.lower() for h in hosts}
    secure = parsed.scheme == "https" or (parsed.scheme == "http" and host in ("localhost", "127.0.0.1"))
    if host not in allowed or not secure:
        raise VenueHostRefused(
            f"refused to contact {host or url!r}: not one of the hosts this download names",
            details={"host": host, "allowed": sorted(allowed), "reason": "host_not_allowed"},
        )
    return host


def headers_for(url: str, mailto: str | None) -> dict[str, str]:
    """Request headers for ``url``: the literature User-Agent, with ``mailto`` only for
    :data:`CONTACT_HOSTS`."""
    from orange_core.literature.http import user_agent

    host = (urlparse(url).hostname or "").lower()
    return {"User-Agent": user_agent(mailto if host in CONTACT_HOSTS else None)}


async def fetch(
    client: httpx.AsyncClient,
    url: str,
    *,
    hosts: Iterable[str],
    limit: int,
    params: Mapping[str, Any] | None = None,
    mailto: str | None = None,
) -> Fetched:
    """GET ``url`` (redirects followed here, each target checked against ``hosts``), reading at most
    ``limit`` bytes. A 4xx / 5xx response is returned, not raised; network errors, a refused host, too
    many redirects and an oversized body raise :class:`VenueImportError`."""
    allowed = tuple(hosts)
    current = url
    query = params
    for _ in range(MAX_REDIRECTS + 1):
        check_host(current, allowed)
        try:
            async with client.stream(
                "GET", current, params=query, headers=headers_for(current, mailto), follow_redirects=False
            ) as response:
                if response.status_code in _REDIRECT_CODES and response.headers.get("Location"):
                    current = urljoin(str(response.url), response.headers["Location"])
                    query = None  # the Location carries its own query
                    continue
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > limit:
                    raise VenueImportError(
                        f"{current} is larger than {limit} bytes", details={"url": current}
                    )
                buf = bytearray()
                async for part in response.aiter_bytes():
                    buf.extend(part)
                    if len(buf) > limit:
                        raise VenueImportError(
                            f"{current} is larger than {limit} bytes", details={"url": current}
                        )
                return Fetched(
                    status=response.status_code,
                    url=str(response.url),
                    content=bytes(buf),
                    headers=dict(response.headers),
                )
        except httpx.HTTPError as exc:
            raise VenueImportError(f"request to {current} failed: {exc}", details={"url": current}) from exc
    raise VenueImportError(f"too many redirects from {url}", details={"url": url})
