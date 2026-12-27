"""Shared HTTP layer of the literature connectors (plan §2 "literature APIs are tightening", §5.8).

:class:`LiteratureHttp` wraps **one** ``httpx.AsyncClient`` (injectable for tests) and adds:

* **User-Agent** ``Orange-research-agent/<version> (+https://github.com/; mailto:<mailto>)``. The
  ``mailto`` part appears only when the user configured a contact address (never invented), and only
  in requests to the services whose polite pool uses it (:data:`MAILTO_SERVICES`: Crossref, OpenAlex;
  Unpaywall gets it as its required ``email`` parameter). arXiv, dblp, Europe PMC, OpenReview,
  OpenCitations, DataCite, Semantic Scholar and doi.org never see it. Crossref puts such requests in its
  polite pool (a ``mailto`` in the UA is enough, api-notes §3), so the address is never added to URLs —
  URLs end up in httpx's INFO log, caches and error details.
* **Process-wide rate limiters** per bucket (:data:`RATE_INTERVALS`): arXiv 1 request / 3 s, Crossref
  polite 3/s (public 1/s), OpenAlex 5/s for singletons and lists, 1/s for keyword and semantic search,
  dblp SPARQL 1/s, OpenReview 1 / 3 s (its search allows 20 a minute), Europe PMC and DataCite 2/s,
  OpenCitations 1/s, Semantic Scholar 1/s with a key and 1 / 3 s without. Limiters space requests (no
  bursts) and are shared by every client in the process.
* **Back-off**: a 429 / 5xx answer (or a network error) pushes its bucket's next slot by the
  ``Retry-After`` (or the exponential back-off delay), so every concurrent request of that bucket waits
  too; while a back-off longer than ``max_retry_after`` is in force, requests of that bucket are refused
  locally, without being sent (:class:`~orange_core.literature.errors.SourceRateLimited` with
  ``details.local``).
* **Rest**: ``max_retries + 1`` consecutive HTTP 429 refusals across requests in one rate-limit bucket
  pause that kind of request for :data:`REST_SECONDS`, doubling up to :data:`MAX_REST_SECONDS`.
  Other buckets stay available. For example, OpenAlex ID lookups can continue while keyword search
  rests. A non-429 response breaks the streak, even if the request was already in flight.
* **Retries** on 429/5xx and request errors (network, broken encodings, redirect loops), honouring
  ``Retry-After`` (header or OpenAlex's
  ``retryAfter`` body field), at most ``max_retries`` times; a ``Retry-After`` longer than
  ``max_retry_after`` is not waited for (:class:`~orange_core.literature.errors.SourceRateLimited`).
  A request may set its own ``request_timeout`` and ``retry_timeouts=False``: then a timeout — the client's
  read / write / pool timeout (``httpx.TimeoutException`` other than ``ConnectTimeout``, which is a
  network failure and retried) or the server's (504, or a 429/5xx whose body says it timed out, as
  dblp's SPARQL endpoint answers "Operation timed out") — fails at once as
  :class:`~orange_core.literature.errors.SourceUnavailable`: retrying a query the server could not
  finish only multiplies the wait. Every timeout error carries ``details.timeout`` (also a retried
  504 / 5xx timeout that finally fails).
* **On-disk cache** (SQLite ``literature.sqlite`` under ``<workspace>/.orange-cache/http/`` or
  ``~/.orange/cache/http/``): key = method + URL + sorted query parameters (secrets such as ``api_key``
  and contact addresses excluded), TTL per service, 404s cached for a day, HTML pages never cached.
  Cache hits consume neither rate-limit slots nor OpenAlex credits.
* **HTML is never an answer**: no service answers with HTML, so a 2xx/404 HTML page (proxy, captive
  portal) raises :class:`~orange_core.literature.errors.SourceUnavailable` instead of being parsed;
  :meth:`HttpResponse.json_body` turns undecodable JSON into the same error.
* **Offline mode** (``offline=True`` or inside :func:`offline_scope`): cache only (stale entries are
  served), misses raise :class:`~orange_core.literature.errors.OfflineCacheMiss`.
* **OpenAlex credit accounting** from the ``x-ratelimit-*`` headers, persisted per UTC day and account
  (``anonymous`` / ``key``) in ``~/.orange/cache/openalex_usage.json``; requests whose expected cost
  exceeds the known remaining credits are refused locally (:class:`CreditsExhausted`).
* **Call counting** for cost reports (plan P1-4): inside :func:`count_literature_calls` every request
  sent over the network (each retry included) and every cache hit is counted per service in a
  :class:`LiteratureCalls`. Nothing is logged or stored here; the explore pipelines turn the counts of
  one lookup step into a single ``budget.literature_used`` event.
* **Today's usage and rate-limit state** per service (plan §5.9): every network attempt is written to
  :class:`~orange_core.literature.usage.LiteratureUsageStore` (status, failure, ``Retry-After``, the
  service's own rate-limit headers); :mod:`orange_core.literature.status` turns it, with the limiters'
  back-off state, into what the API settings show.
"""

from __future__ import annotations

import asyncio
import email.utils
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import filelock
import httpx
from pydantic import BaseModel

from orange_core import __version__
from orange_core.clock import utcnow
from orange_core.literature.errors import (
    CreditsExhausted,
    LiteratureError,
    OfflineCacheMiss,
    SourceAuthFailed,
    SourceBlocked,
    SourceRateLimited,
    SourceUnavailable,
)
from orange_core.literature.usage import LiteratureUsageStore
from orange_core.paths import ensure_private_dir, home_paths

__all__ = [
    "ALL_SERVICES",
    "CORE_SOURCES",
    "DEFAULT_SOURCES",
    "DEFAULT_TTL",
    "HELPER_SERVICES",
    "MAILTO_SERVICES",
    "NEGATIVE_TTL",
    "RATE_INTERVALS",
    "SEARCH_SOURCES",
    "SECRET_PARAMS",
    "SERVICE_BUCKETS",
    "HttpCache",
    "HttpResponse",
    "LiteratureCalls",
    "LiteratureHttp",
    "OpenAlexDayUsage",
    "OpenAlexUsageStore",
    "RateLimiter",
    "RateLimiterRegistry",
    "cache_key",
    "count_literature_calls",
    "default_cache_dir",
    "global_rate_limiters",
    "offline_scope",
    "parse_retry_after",
    "record_literature_call",
    "user_agent",
]

log = logging.getLogger(__name__)

#: The four sources of the first build. The demo corpus, the in-memory test corpus
#: (:mod:`orange_core.literature.testing`) and the recorded eval fixtures use exactly these.
CORE_SOURCES: tuple[str, ...] = ("openalex", "crossref", "arxiv", "dblp")
#: Literature sources: the names ``[literature] sources`` may list. Each has keyword search, title
#: lookups for the citation gate and identifier lookups.
SEARCH_SOURCES: tuple[str, ...] = (
    "openalex",
    "crossref",
    "arxiv",
    "dblp",
    "openreview",
    "europepmc",
    "semantic_scholar",
)
#: ``[literature] sources`` of a new project (plan §5.8: the open sources). Semantic Scholar is never a
#: default: its API terms are non-commercial, so a project opts in by listing it.
DEFAULT_SOURCES: tuple[str, ...] = ("openalex", "crossref", "arxiv", "dblp", "openreview", "europepmc")
#: Services that only answer questions about public identifiers (never searched with keywords; not
#: listed in ``[literature] sources``; switched off app-wide with ``[apis.<id>] enabled = false``):
#: ``doi`` is the DOI Foundation's registration-agency lookup (``https://doi.org/ra/<doi>``), ``datacite``
#: the DataCite registry (DOIs doi.org names DataCite for), ``opencitations`` the CC0 citation graph (when
#: OpenAlex's is not available), ``unpaywall`` open-access copies of a DOI (only with a contact e-mail).
HELPER_SERVICES: tuple[str, ...] = ("doi", "datacite", "opencitations", "unpaywall")
#: Every service :class:`LiteratureHttp` talks to.
ALL_SERVICES: tuple[str, ...] = SEARCH_SOURCES + HELPER_SERVICES
#: Services that get the user's contact e-mail (when one is configured).
MAILTO_SERVICES: frozenset[str] = frozenset({"crossref", "openalex", "unpaywall"})

#: Minimum seconds between two requests of a bucket (process-wide).
RATE_INTERVALS: dict[str, float] = {
    "openalex": 0.2,  # singletons and list/filter calls: 5 req/s (limit 10/s keyless)
    "openalex_search": 1.0,  # keyword search: 1 req/s
    "openalex_semantic": 1.0,  # semantic search: 1 req/s, no bursts
    "crossref_polite": 1.0 / 3.0,  # polite pool (mailto): 3 req/s
    "crossref_public": 1.0,  # public pool: 1 req/s
    "arxiv": 3.0,  # ToU: one request every three seconds
    "dblp": 1.0,  # SPARQL endpoint: no published policy, be gentle
    "doi": 1.0,  # doi.org registration-agency lookups: rare, be gentle
    "openreview": 3.0,  # /notes/search: ratelimit-policy 20;w=60 (verified 2026-12-04)
    "europepmc": 0.5,  # no published per-second limit; a search takes seconds anyway
    "datacite": 0.5,  # REST API: 3000 requests / 5 min per IP (documented); stay far below
    "opencitations": 1.0,  # no published limit found; be gentle
    "semantic_scholar": 1.0,  # with an API key: 1 request / s
    "semantic_scholar_public": 3.0,  # keyless: a pool shared by every user, often 429
    "unpaywall": 1.0,  # 100,000 calls / day documented; no rate headers
    "fulltext": 1.0,  # open-access full-text downloads from publishers' hosts (orange ref fetch)
}
#: The rest a bucket gets when it only answers 429, and its upper limit.
REST_SECONDS: float = 120.0
MAX_REST_SECONDS: float = 900.0
#: The limiter buckets of each service that has more than one (the first is the one its status reports,
#: unless the caller names another); every other service has one bucket named like the service.
SERVICE_BUCKETS: dict[str, tuple[str, ...]] = {
    "openalex": ("openalex", "openalex_search", "openalex_semantic"),
    "crossref": ("crossref_polite", "crossref_public"),
    "semantic_scholar": ("semantic_scholar", "semantic_scholar_public"),
}

#: Freshness of cached successful responses per service.
DEFAULT_TTL: dict[str, timedelta] = {
    "openalex": timedelta(days=7),
    "crossref": timedelta(days=30),
    "arxiv": timedelta(days=7),
    "dblp": timedelta(days=30),
    "doi": timedelta(days=30),
    "openreview": timedelta(days=7),
    "europepmc": timedelta(days=7),
    "datacite": timedelta(days=30),
    "opencitations": timedelta(days=7),
    "semantic_scholar": timedelta(days=7),
    "unpaywall": timedelta(days=7),
}
#: Freshness of cached 404 ("no such work") responses.
NEGATIVE_TTL = timedelta(days=1)
#: Query parameters never used in cache keys, stored URLs, logs or errors.
SECRET_PARAMS = frozenset({"api_key", "mailto", "email"})
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_CACHEABLE_STATUSES = frozenset({200, 203, 404})
_USAGE_KEEP_DAYS = 31

Sleep = Callable[[float], Awaitable[None]]


def user_agent(mailto: str | None = None) -> str:
    """``Orange-research-agent/<version> (+https://github.com/[; mailto:<mailto>])``."""
    contact = f"; mailto:{mailto}" if mailto else ""
    return f"Orange-research-agent/{__version__} (+https://github.com/{contact})"


# ============================================================================================
# offline scope
# ============================================================================================

_FORCE_OFFLINE: ContextVar[bool] = ContextVar("orange_literature_offline", default=False)


@contextmanager
def offline_scope(enabled: bool = True) -> Iterator[None]:
    """Within the block (and tasks started from it) every :class:`LiteratureHttp` is cache-only."""
    token = _FORCE_OFFLINE.set(enabled or _FORCE_OFFLINE.get())
    try:
        yield
    finally:
        _FORCE_OFFLINE.reset(token)


# ============================================================================================
# call counting
# ============================================================================================


@dataclass
class LiteratureCalls:
    """Literature requests counted inside one :func:`count_literature_calls` block.

    ``requests`` = requests sent over the network per service (every retry counts: each one uses the
    service's rate limit or credits); ``cache_hits`` = answers served from the HTTP cache (free).
    Offline connectors over a fixed corpus (demo mode, tests) count their lookups as ``requests``.
    """

    requests: dict[str, int] = field(default_factory=dict)
    cache_hits: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add(self, service: str, *, cached: bool = False) -> None:
        with self._lock:
            table = self.cache_hits if cached else self.requests
            table[service] = table.get(service, 0) + 1

    @property
    def total_requests(self) -> int:
        return sum(self.requests.values())

    @property
    def empty(self) -> bool:
        return not self.requests and not self.cache_hits

    def as_json(self) -> dict[str, dict[str, int]]:
        """``{"requests": {service: n}, "cache_hits": {service: n}}`` with sorted keys."""
        with self._lock:
            return {
                "requests": dict(sorted(self.requests.items())),
                "cache_hits": dict(sorted(self.cache_hits.items())),
            }


_METERS: ContextVar[tuple[LiteratureCalls, ...]] = ContextVar("orange_literature_meters", default=())


@contextmanager
def count_literature_calls() -> Iterator[LiteratureCalls]:
    """Count the literature requests made inside the block (and in tasks started from it).

    Blocks nest: a request is counted by every active block. The counter is a plain object, so
    concurrent tasks started inside the block (``asyncio.gather``) add to the same counts."""
    meter = LiteratureCalls()
    token = _METERS.set((*_METERS.get(), meter))
    try:
        yield meter
    finally:
        _METERS.reset(token)


def record_literature_call(service: str, *, cached: bool = False) -> None:
    """Count one request (or cache hit) of ``service`` in every active :func:`count_literature_calls`."""
    for meter in _METERS.get():
        meter.add(service, cached=cached)


# ============================================================================================
# rate limiting
# ============================================================================================


class RateLimiter:
    """At most one request per ``interval`` seconds (spacing, no bursts).

    Slot reservation happens under a ``threading.Lock`` and the wait outside it, so one limiter can be
    shared by several event loops and threads. :meth:`defer` (a ``Retry-After`` or back-off) pushes the
    next slot and is remembered until it ends (:meth:`backoff_remaining`).
    """

    def __init__(
        self, interval: float, clock: Callable[[], float] = time.monotonic, *, backoff_enabled: bool = True
    ) -> None:
        self.interval = max(0.0, float(interval))
        self._clock = clock
        self._backoff_enabled = backoff_enabled
        self._lock = threading.Lock()
        self._next = float("-inf")
        self._backoff_until = float("-inf")
        self._rest_until = float("-inf")
        self._refused = 0  # answers 429 in a row
        self._rests = 0  # doublings, capped once the rest reaches MAX_REST_SECONDS

    def refused(self, limit: int) -> float:
        """Count a 429 in this bucket. Return the rest length on the ``limit``-th consecutive refusal,
        or zero if no rest started."""
        if not self._backoff_enabled:
            return 0.0
        with self._lock:
            now = self._clock()
            if now < self._rest_until:
                return 0.0  # sent before the rest started
            self._refused += 1
            if self._refused < limit:
                return 0.0
            seconds = min(MAX_REST_SECONDS, REST_SECONDS * 2**self._rests)
            self._refused = 0
            if seconds < MAX_REST_SECONDS:
                self._rests += 1
            # A response already in flight can end this rest without cancelling spacing or Retry-After.
            self._rest_until = now + seconds
            return seconds

    def resting(self) -> bool:
        with self._lock:
            return self._clock() < self._rest_until

    def answered(self) -> None:
        """A non-429 response ends this bucket's rest and resets its refusal count."""
        with self._lock:
            self._refused = self._rests = 0
            self._rest_until = float("-inf")

    def defer(self, seconds: float) -> None:
        """No request before ``seconds`` from now (the service asked to wait, or Orange backs off)."""
        if not self._backoff_enabled or seconds <= 0:
            return
        with self._lock:
            until = self._clock() + float(seconds)
            self._next = max(self._next, until)
            self._backoff_until = max(self._backoff_until, until)

    def backoff_remaining(self) -> float:
        """Seconds until the current back-off ends (0 when none is in force)."""
        with self._lock:
            return max(0.0, max(self._backoff_until, self._rest_until) - self._clock())

    def reserve(self, *, wait_for_rest: bool = True) -> float | None:
        """Reserve the next slot and return its delay, or None if declining to wait out a rest."""
        with self._lock:
            now = self._clock()
            if not wait_for_rest and now < self._rest_until:
                return None
            start = max(now, self._next, self._rest_until)
            self._next = start + self.interval
            return start - now

    async def acquire(self, sleep: Sleep = asyncio.sleep, *, wait_for_rest: bool = True) -> float | None:
        delay = self.reserve(wait_for_rest=wait_for_rest)
        if delay is not None and delay > 0:
            await sleep(delay)
        return delay


class RateLimiterRegistry:
    """Named limiters (one per bucket). The process-wide default is :func:`global_rate_limiters`.

    Offline replay can disable both 429 rests and Retry-After delays with ``backoff_enabled=False``.
    """

    def __init__(
        self,
        intervals: Mapping[str, float] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        backoff_enabled: bool = True,
    ) -> None:
        self._intervals = dict(RATE_INTERVALS if intervals is None else intervals)
        self._clock = clock
        self._backoff_enabled = backoff_enabled
        self._limiters: dict[str, RateLimiter] = {}
        self._lock = threading.Lock()

    def get(self, bucket: str) -> RateLimiter:
        with self._lock:
            limiter = self._limiters.get(bucket)
            if limiter is None:
                interval = self._intervals.get(bucket, 1.0)
                limiter = self._limiters[bucket] = RateLimiter(
                    interval, clock=self._clock, backoff_enabled=self._backoff_enabled
                )
            return limiter

    def interval(self, bucket: str) -> float:
        return self._intervals.get(bucket, 1.0)

    def peek(self, bucket: str) -> RateLimiter | None:
        """The bucket's limiter if a request ever used it (``None`` otherwise; nothing is created)."""
        with self._lock:
            return self._limiters.get(bucket)

    def backoff_remaining(self, bucket: str) -> float:
        """Seconds left of the bucket's back-off (0 when none, or when the bucket was never used)."""
        limiter = self.peek(bucket)
        return limiter.backoff_remaining() if limiter is not None else 0.0


_GLOBAL_LIMITERS = RateLimiterRegistry()


def global_rate_limiters() -> RateLimiterRegistry:
    """The registry shared by every :class:`LiteratureHttp` that was not given its own."""
    return _GLOBAL_LIMITERS


# ============================================================================================
# responses and cache
# ============================================================================================


@dataclass(frozen=True)
class HttpResponse:
    """A response (live or cached). ``url`` never contains secret parameters."""

    status: int
    content: bytes
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    from_cache: bool = False
    fetched_at: datetime = field(default_factory=utcnow)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content)

    def json_or_none(self) -> Any:
        try:
            return self.json()
        except (ValueError, UnicodeDecodeError):
            return None

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "")

    def json_body(self, source: str) -> Any:
        """Decoded JSON body; :class:`SourceUnavailable` (not a raw ``JSONDecodeError``) when the body
        is not JSON (truncated reply, proxy page)."""
        try:
            return self.json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise SourceUnavailable(
                f"{source} returned a response that is not valid JSON",
                details={
                    "source": source,
                    "url": self.url,
                    "status": self.status,
                    "content_type": self.content_type,
                },
            ) from exc


def _public_params(params: Mapping[str, Any] | None) -> list[tuple[str, str]]:
    return sorted(
        (str(k), str(v)) for k, v in (params or {}).items() if k not in SECRET_PARAMS and v is not None
    )


def public_url(url: str, params: Mapping[str, Any] | None = None) -> str:
    """``url`` plus its non-secret parameters (sorted) — what is cached, logged and shown."""
    query = urlencode(_public_params(params))
    return f"{url}?{query}" if query else url


def cache_key(
    method: str, url: str, params: Mapping[str, Any] | None = None, body: bytes | None = None
) -> str:
    """Stable cache key: SHA-256 of method, URL, sorted non-secret params and the body hash."""
    h = hashlib.sha256()
    h.update(method.upper().encode())
    h.update(b"\n")
    h.update(public_url(url, params).encode())
    if body:
        h.update(b"\n")
        h.update(hashlib.sha256(body).digest())
    return h.hexdigest()


def default_cache_dir(workspace_http_cache: Path | None = None) -> Path:
    """``<workspace>/.orange-cache/http`` when a workspace is given, else ``~/.orange/cache/http``."""
    if workspace_http_cache is not None:
        return workspace_http_cache
    return home_paths().cache / "http"


class HttpCache:
    """SQLite response cache (WAL). Timestamps come from :func:`orange_core.clock.utcnow`."""

    FILE_NAME = "literature.sqlite"

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.path = directory / self.FILE_NAME
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            if not self.directory.is_dir():
                ensure_private_dir(self.directory)
            conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30.0)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, service TEXT NOT NULL,"
                " method TEXT NOT NULL, url TEXT NOT NULL, status INTEGER NOT NULL, headers TEXT NOT NULL,"
                " body BLOB NOT NULL, fetched_at REAL NOT NULL, expires_at REAL NOT NULL)"
            )
            conn.commit()
            self._conn = conn
        return self._conn

    def get(
        self, key: str, *, allow_stale: bool = False, max_age: timedelta | None = None
    ) -> HttpResponse | None:
        """Cached response for ``key``; expired entries only with ``allow_stale``; entries older than
        ``max_age`` never (unless ``allow_stale``)."""
        with self._lock:
            row = (
                self._db()
                .execute(
                    "SELECT url, status, headers, body, fetched_at, expires_at FROM responses WHERE key = ?",
                    (key,),
                )
                .fetchone()
            )
        if row is None:
            return None
        url, status, headers, body, fetched_at, expires_at = row
        now = utcnow().timestamp()
        if not allow_stale:
            if expires_at <= now:
                return None
            if max_age is not None and fetched_at < now - max_age.total_seconds():
                return None
        return HttpResponse(
            status=status,
            content=bytes(body),
            url=url,
            headers=json.loads(headers),
            from_cache=True,
            fetched_at=datetime.fromtimestamp(fetched_at, tz=UTC),
        )

    def put(self, key: str, *, service: str, method: str, response: HttpResponse, ttl: timedelta) -> None:
        now = utcnow().timestamp()
        headers = {k: v for k, v in response.headers.items() if k == "content-type"}
        with self._lock:
            db = self._db()
            db.execute(
                "INSERT OR REPLACE INTO responses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    service,
                    method.upper(),
                    response.url,
                    response.status,
                    json.dumps(headers),
                    response.content,
                    now,
                    now + ttl.total_seconds(),
                ),
            )
            db.commit()

    def clear(self, service: str | None = None) -> int:
        """Delete cached responses (of one service, or all); returns the number removed."""
        with self._lock:
            db = self._db()
            cur = db.execute(
                "DELETE FROM responses" + (" WHERE service = ?" if service else ""),
                (service,) if service else (),
            )
            db.commit()
            return cur.rowcount

    def purge_expired(self) -> int:
        with self._lock:
            db = self._db()
            cur = db.execute("DELETE FROM responses WHERE expires_at <= ?", (utcnow().timestamp(),))
            db.commit()
            return cur.rowcount

    def count(self) -> int:
        with self._lock:
            return int(self._db().execute("SELECT COUNT(*) FROM responses").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


# ============================================================================================
# OpenAlex credits
# ============================================================================================


class OpenAlexDayUsage(BaseModel):
    """OpenAlex usage of one UTC day for one account (``anonymous`` = shared per-IP budget, ``key``)."""

    day: str
    account: str
    requests: int = 0
    credits_used: int = 0
    cost_usd: float = 0.0
    remaining: int | None = None
    """Credits left today according to the last response (``x-ratelimit-remaining``)."""
    limit: int | None = None
    """Daily credit budget (``x-ratelimit-limit``): 1000 keyless, 10000 with a free key."""
    updated_at: datetime | None = None


def _int_header(headers: Mapping[str, str], name: str) -> int | None:
    value = headers.get(name)
    if value is None:
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


class OpenAlexUsageStore:
    """Per-day OpenAlex credit usage persisted in ``~/.orange/cache/openalex_usage.json`` (file-locked)."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        if self._path is None:
            hp = home_paths()
            hp.ensure(hp.cache)
            self._path = hp.cache / "openalex_usage.json"
        return self._path

    def _lock(self) -> filelock.FileLock:
        return filelock.FileLock(str(self.path) + ".lock", timeout=10)

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, UnicodeDecodeError):
            return {"version": 1, "days": {}}
        if not isinstance(data, dict) or not isinstance(data.get("days"), dict):
            return {"version": 1, "days": {}}
        return data

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".openalex_usage.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _update(
        self, account: str, now: datetime, fn: Callable[[OpenAlexDayUsage], None]
    ) -> OpenAlexDayUsage:
        day = now.astimezone(UTC).date().isoformat()
        with self._lock():
            data = self._read()
            days: dict[str, Any] = data["days"]
            raw = (days.get(day) or {}).get(account)
            usage = (
                OpenAlexDayUsage.model_validate(raw)
                if isinstance(raw, dict)
                else OpenAlexDayUsage(day=day, account=account)
            )
            fn(usage)
            usage.updated_at = now
            days.setdefault(day, {})[account] = usage.model_dump(mode="json")
            for old in sorted(days)[:-_USAGE_KEEP_DAYS]:
                days.pop(old, None)
            self._write(data)
        return usage

    def record(
        self, headers: Mapping[str, str], *, account: str, now: datetime | None = None
    ) -> OpenAlexDayUsage:
        """Add one request's ``x-ratelimit-*`` headers to today's usage."""

        def apply(u: OpenAlexDayUsage) -> None:
            u.requests += 1
            u.credits_used += _int_header(headers, "x-ratelimit-credits-used") or 0
            try:
                u.cost_usd = round(u.cost_usd + float(headers.get("x-ratelimit-cost-usd") or 0.0), 6)
            except ValueError:
                pass
            remaining = _int_header(headers, "x-ratelimit-remaining")
            if remaining is not None:
                u.remaining = remaining
            limit = _int_header(headers, "x-ratelimit-limit")
            if limit is not None:
                u.limit = limit

        return self._update(account, now or utcnow(), apply)

    def mark_exhausted(self, *, account: str, now: datetime | None = None) -> OpenAlexDayUsage:
        def apply(u: OpenAlexDayUsage) -> None:
            u.remaining = 0

        return self._update(account, now or utcnow(), apply)

    def today(self, *, account: str, now: datetime | None = None) -> OpenAlexDayUsage | None:
        day = (now or utcnow()).astimezone(UTC).date().isoformat()
        raw = (self._read()["days"].get(day) or {}).get(account)
        return OpenAlexDayUsage.model_validate(raw) if isinstance(raw, dict) else None

    def remaining(self, *, account: str, now: datetime | None = None) -> int | None:
        """Credits left today (``None`` until today's first OpenAlex response was seen)."""
        usage = self.today(account=account, now=now)
        return usage.remaining if usage else None

    def history(self) -> list[OpenAlexDayUsage]:
        out = []
        for _day, accounts in sorted(self._read()["days"].items()):
            for raw in (accounts or {}).values():
                if isinstance(raw, dict):
                    out.append(OpenAlexDayUsage.model_validate(raw))
        return out


# ============================================================================================
# client
# ============================================================================================


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Seconds to wait from a ``Retry-After`` value (delta-seconds or HTTP date); ``None`` if absent/invalid."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or utcnow())).total_seconds())


def _retry_after_of(resp: httpx.Response) -> float | None:
    seconds = parse_retry_after(resp.headers.get("retry-after"))
    if seconds is not None:
        return seconds
    if "json" in resp.headers.get("content-type", ""):
        try:
            body = resp.json()
        except ValueError:
            return None
        if isinstance(body, dict) and isinstance(body.get("retryAfter"), int | float):
            return max(0.0, float(body["retryAfter"]))
    return None


def _is_daily_budget(resp: httpx.Response) -> bool:
    if resp.status_code != 429:
        return False
    if resp.headers.get("x-ratelimit-remaining") == "0":
        return True
    try:
        body = resp.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("reason") == "daily_budget"


def _attempt_error(resp: httpx.Response) -> str | None:
    """Error code of one answer for the usage record (``None``: the service answered)."""
    status = resp.status_code
    if status == 401:
        return SourceAuthFailed.code
    if status == 403:
        return SourceBlocked.code
    if status == 429:
        return SourceRateLimited.code
    if status >= 500:
        return SourceUnavailable.code
    return None


def _error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:300]
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or body)[:300]
    return str(body)[:300]


_TIMEOUT_WORDS = ("timed out", "timeout", "time out", "time-out")


def _is_server_timeout(resp: httpx.Response) -> bool:
    """The server gave up on the request: 504, or a 429/5xx whose body says so (dblp/QLever answers an
    over-long SPARQL query with 429 "Operation timed out"). A 429 with ``Retry-After`` is a rate limit."""
    if resp.status_code == 504:
        return True
    if resp.status_code not in _RETRY_STATUSES or resp.headers.get("retry-after"):
        return False
    try:
        text = resp.text[:2000].lower()
    except (UnicodeDecodeError, LookupError):
        return False
    return any(w in text for w in _TIMEOUT_WORDS)


def _is_anubis(resp: httpx.Response) -> bool:
    if "html" not in resp.headers.get("content-type", ""):
        return False
    return "anubis" in resp.text[:20000].lower() or "not a bot" in resp.text[:20000].lower()


class LiteratureHttp:
    """Shared, polite HTTP client for all literature services (see the module docstring)."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        mailto: str | None = None,
        cache_dir: Path | None = None,
        use_cache: bool = True,
        offline: bool = False,
        ttl: Mapping[str, timedelta] | None = None,
        limiters: RateLimiterRegistry | None = None,
        sleep: Sleep | None = None,
        max_retries: int = 3,
        max_retry_after: float = 60.0,
        backoff_base: float = 1.0,
        usage_store: OpenAlexUsageStore | None = None,
        service_usage: LiteratureUsageStore | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self._timeout = timeout
        self.mailto = mailto or None
        self.offline = offline
        self.cache: HttpCache | None = HttpCache(cache_dir or default_cache_dir()) if use_cache else None
        self.ttl = {**DEFAULT_TTL, **(ttl or {})}
        self.limiters = limiters or global_rate_limiters()
        self._sleep: Sleep = sleep or asyncio.sleep
        self.max_retries = max(0, max_retries)
        self.max_retry_after = max_retry_after
        self.backoff_base = backoff_base
        self.usage = usage_store or OpenAlexUsageStore()
        self.service_usage = service_usage or LiteratureUsageStore()

    # --- lifecycle ----------------------------------------------------------------------------
    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, follow_redirects=True)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None
        if self.cache is not None:
            self.cache.close()

    async def __aenter__(self) -> LiteratureHttp:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # --- properties ---------------------------------------------------------------------------
    @property
    def user_agent(self) -> str:
        """The User-Agent of the services that get the contact e-mail (:data:`MAILTO_SERVICES`)."""
        return user_agent(self.mailto)

    def user_agent_for(self, service: str) -> str:
        """The User-Agent sent to ``service``: the contact e-mail only for :data:`MAILTO_SERVICES`."""
        return user_agent(self.mailto if service in MAILTO_SERVICES else None)

    @property
    def is_offline(self) -> bool:
        return self.offline or _FORCE_OFFLINE.get()

    def bucket_for(self, service: str) -> str:
        if service == "crossref":
            return "crossref_polite" if self.mailto else "crossref_public"
        return service

    def openalex_remaining_credits(self, *, keyed: bool = False) -> int | None:
        """Credits left today for the anonymous (per-IP) or keyed budget; ``None`` if unknown."""
        return self.usage.remaining(account="key" if keyed else "anonymous")

    def openalex_usage(self, *, keyed: bool = False) -> OpenAlexDayUsage | None:
        return self.usage.today(account="key" if keyed else "anonymous")

    # --- requests -----------------------------------------------------------------------------
    async def request(
        self,
        service: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        method: str = "GET",
        bucket: str | None = None,
        ttl: timedelta | None = None,
        max_age: timedelta | None = None,
        cache: bool = True,
        expected_credits: int = 0,
        request_timeout: float | None = None,
        retry_timeouts: bool = True,
        negative: Callable[[HttpResponse], bool] | None = None,
    ) -> HttpResponse:
        """Send (or serve from cache) one request.

        Returns 2xx and other 4xx responses (callers interpret 400/404). Raises
        :class:`SourceAuthFailed` (401), :class:`SourceBlocked` (403, bot walls),
        :class:`SourceRateLimited` / :class:`CreditsExhausted` (429 after retries, daily budget, or —
        without sending — while the bucket rests or backs off longer than ``max_retry_after``) and
        :class:`SourceUnavailable` (5xx / network errors after retries), :class:`OfflineCacheMiss`.

        ``ttl`` sets the freshness of the stored response (default per service); ``max_age`` refuses
        cached entries older than that (e.g. retraction checks want answers from the last day).
        ``request_timeout`` (seconds) overrides the client's timeout for this request; ``retry_timeouts=False``
        fails client and server timeouts at once instead of retrying them (module docstring).
        ``negative``: says whether a successful answer means "unknown" (doi.org answers 200 for a DOI that
        does not exist); such an answer is cached like a 404, for :data:`NEGATIVE_TTL` only.
        """
        if service not in ALL_SERVICES:
            raise ValueError(f"unknown literature service {service!r}")
        query: dict[str, Any] = {k: v for k, v in (params or {}).items() if v is not None}
        shown = public_url(url, query)
        key = cache_key(method, url, query)
        offline = self.is_offline
        if cache and self.cache is not None:
            hit = self.cache.get(key, allow_stale=offline, max_age=max_age)
            if hit is not None:
                log.debug("literature cache hit: %s", shown)
                record_literature_call(service, cached=True)
                return hit
        if offline:
            raise OfflineCacheMiss(
                f"offline and not cached: {shown}", details={"source": service, "url": shown}
            )
        send_headers = {"User-Agent": self.user_agent_for(service), **(headers or {})}
        account = "key" if any(h.lower() == "authorization" for h in send_headers) else "anonymous"
        if service == "openalex" and expected_credits > 0:
            remaining = self.usage.remaining(account=account)
            if remaining is not None and remaining < expected_credits:
                raise CreditsExhausted(
                    "OpenAlex daily credits are used up",
                    details={"source": service, "remaining": remaining, "needed": expected_credits},
                )
        limiter = self.limiters.get(bucket or self.bucket_for(service))
        resp = await self._send(
            service,
            method,
            url,
            query,
            send_headers,
            limiter,
            account,
            shown,
            request_timeout=request_timeout,
            retry_timeouts=retry_timeouts,
        )
        result = HttpResponse(
            status=resp.status_code,
            content=resp.content,
            url=shown,
            headers={k.lower(): v for k, v in resp.headers.items()},
        )
        try:
            self._raise_for_status(service, resp, shown)
        except LiteratureError as exc:
            if _attempt_error(resp) is None:  # a bot wall or an HTML page answered "successfully"
                self.service_usage.note_error(service, exc.code)
            raise
        if cache and self.cache is not None and resp.status_code in _CACHEABLE_STATUSES:
            unknown = resp.status_code == 404 or (negative is not None and negative(result))
            life = NEGATIVE_TTL if unknown else (ttl or self.ttl.get(service, timedelta(days=1)))
            self.cache.put(key, service=service, method=method, response=result, ttl=life)
        return result

    async def _send(
        self,
        service: str,
        method: str,
        url: str,
        params: dict[str, Any],
        headers: dict[str, str],
        limiter: RateLimiter,
        account: str,
        shown: str,
        *,
        request_timeout: float | None = None,
        retry_timeouts: bool = True,
    ) -> httpx.Response:
        attempt = 0
        extra: dict[str, Any] = {"timeout": request_timeout} if request_timeout is not None else {}
        while True:
            self._refuse_during_long_backoff(service, limiter, shown)
            delay = await limiter.acquire(self._sleep, wait_for_rest=False)
            # A rest may have started either at reservation or while waiting for the slot.
            self._refuse_during_long_backoff(service, limiter, shown, reservation_refused=delay is None)
            record_literature_call(service)
            try:
                log.debug("literature request %s %s", method, shown)
                resp = await self.client.request(method, url, params=params, headers=headers, **extra)
            except httpx.RequestError as exc:  # transport, decoding (broken gzip), too many redirects
                # a connect timeout is a transient network failure, not a query the server could not
                # finish: it is retried like any transport error
                if (
                    not retry_timeouts
                    and isinstance(exc, httpx.TimeoutException)
                    and not isinstance(exc, httpx.ConnectTimeout)
                ):
                    self._log(service, status=None, error=SourceUnavailable.code)
                    raise SourceUnavailable(
                        f"{service} timed out: {type(exc).__name__}",
                        details={
                            "source": service,
                            "url": shown,
                            "error": type(exc).__name__,
                            "timeout": True,
                        },
                    ) from exc
                if attempt >= self.max_retries:
                    self._log(service, status=None, error=SourceUnavailable.code)
                    raise SourceUnavailable(
                        f"{service} unreachable: {type(exc).__name__}",
                        details={"source": service, "url": shown, "error": type(exc).__name__},
                    ) from exc
                delay = self._backoff(attempt)
                # Orange's own back-off, not the service's request: held by this process's limiter but not
                # recorded as a back-off the service asked for (the status shows "not answering")
                self._log(service, status=None, error=SourceUnavailable.code)
                limiter.defer(delay)
                attempt += 1
                await self._sleep(delay)
                continue
            if service == "openalex" and any(k.startswith("x-ratelimit-") for k in resp.headers):
                self.usage.record(resp.headers, account=account)
            if service == "openalex" and _is_daily_budget(resp):
                self.usage.mark_exhausted(account=account)
                self._log(service, status=resp.status_code, headers=resp.headers, error=CreditsExhausted.code)
                raise CreditsExhausted(
                    "OpenAlex daily credits are used up",
                    details={"source": service, "url": shown, "account": account},
                )
            error = _attempt_error(resp)
            if resp.status_code != 429:
                limiter.answered()
            if resp.status_code not in _RETRY_STATUSES:
                self._log(service, status=resp.status_code, headers=resp.headers, error=error)
                return resp
            if not retry_timeouts and _is_server_timeout(resp):
                log.info("%s answered %s (server timeout); not retrying", service, resp.status_code)
                self._log(service, status=resp.status_code, headers=resp.headers, error=error)
                return resp
            retry_after = _retry_after_of(resp)
            rest = 0.0
            if resp.status_code == 429 and not _is_server_timeout(resp):
                rest = limiter.refused(self.max_retries + 1)
                if rest:
                    log.info("Pausing this kind of %s request for %.0fs after repeated 429s", service, rest)
            if (
                rest
                or attempt >= self.max_retries
                or (retry_after is not None and retry_after > self.max_retry_after)
            ):
                if retry_after is not None:  # remembered: later requests wait, or are refused locally
                    limiter.defer(retry_after)
                self._log(
                    service,
                    status=resp.status_code,
                    headers=resp.headers,
                    error=error,
                    retry_after=retry_after,
                )
                return resp
            delay = retry_after if retry_after is not None else self._backoff(attempt)
            log.info("%s answered %s; retrying in %.1fs", service, resp.status_code, delay)
            limiter.defer(delay)  # every request of the bucket waits, not only this one
            # recorded as the service's request only when it asked: a Retry-After, or "too many requests"
            asked = retry_after is not None or resp.status_code == 429
            self._log(
                service,
                status=resp.status_code,
                headers=resp.headers,
                error=error,
                retry_after=delay if asked else None,
            )
            attempt += 1
            await self._sleep(delay)

    def _refuse_during_long_backoff(
        self, service: str, limiter: RateLimiter, shown: str, *, reservation_refused: bool = False
    ) -> None:
        wait = limiter.backoff_remaining()
        if reservation_refused or wait > self.max_retry_after or limiter.resting():
            raise SourceRateLimited(
                f"{service} asked Orange to wait; {wait:.0f} s left",
                details={"source": service, "url": shown, "retry_after": round(wait, 1), "local": True},
            )

    def _log(
        self,
        service: str,
        *,
        status: int | None,
        headers: Mapping[str, str] | None = None,
        error: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        """One network attempt into today's usage record (never raises)."""
        self.service_usage.record(
            service,
            status=status,
            headers={k.lower(): v for k, v in headers.items()} if headers is not None else None,
            error=error,
            retry_after=retry_after,
        )

    def _backoff(self, attempt: int) -> float:
        return min(self.backoff_base * (2**attempt), 30.0)

    @staticmethod
    def _raise_for_status(service: str, resp: httpx.Response, shown: str) -> None:
        status = resp.status_code
        details: dict[str, Any] = {"source": service, "url": shown, "status": status}
        if status == 202 and _is_anubis(resp):
            raise SourceBlocked(f"{service} answered with a bot challenge", details=details)
        if status == 401:
            raise SourceAuthFailed(
                f"{service} rejected the credentials: {_error_message(resp)}", details=details
            )
        if status == 403:
            raise SourceBlocked(f"{service} refused the request: {_error_message(resp)}", details=details)
        if status == 429:
            retry_after = _retry_after_of(resp)
            if retry_after is not None:
                details["retry_after"] = retry_after
            if retry_after is None and _is_server_timeout(resp):
                # dblp's SPARQL endpoint reports a query it could not finish as 429 "Operation timed out"
                details["timeout"] = True
                raise SourceUnavailable(f"{service} timed out: {_error_message(resp)}", details=details)
            raise SourceRateLimited(f"{service} rate limit: {_error_message(resp)}", details=details)
        if status >= 500:
            retry_after = _retry_after_of(resp)
            if retry_after is not None:
                details["retry_after"] = retry_after
            if _is_server_timeout(resp):
                details["timeout"] = True
                raise SourceUnavailable(f"{service} timed out: {_error_message(resp)}", details=details)
            raise SourceUnavailable(f"{service} server error {status}", details=details)
        content_type = resp.headers.get("content-type", "").lower()
        if "html" in content_type and (200 <= status < 300 or status == 404):
            # No service answers with HTML: this is a proxy / captive portal page, not data (and not
            # a "no such work" answer either). Never parsed, never cached.
            details["content_type"] = content_type
            raise SourceUnavailable(f"{service} returned an HTML page instead of data", details=details)
