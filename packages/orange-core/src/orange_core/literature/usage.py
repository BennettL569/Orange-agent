"""Today's usage of every literature service, and what the services said about their limits (plan §5.9).

:class:`LiteratureUsageStore` persists, per UTC day and service, the requests Orange sent over the network
(every attempt, retries included), the 429 answers, the failures, the outcome of the latest request and
the limits a service reports in its headers (``x-ratelimit-*``, ``ratelimit-*`` / ``ratelimit-policy``,
Crossref's ``x-rate-limit-*``). The file is ``~/.orange/cache/literature_usage.json`` (file-locked, the
last 31 days kept). Cache hits are not written (a replay serves thousands of them).

:class:`~orange_core.literature.http.LiteratureHttp` writes one record per network attempt; the server's
``GET /apis`` reads today's record of every service (:mod:`orange_core.literature.status`). OpenAlex credits
stay in :class:`~orange_core.literature.http.OpenAlexUsageStore` (their ``x-ratelimit-*`` headers count
credits, not requests, so they are not parsed here). Writing never raises: a failure is logged.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import filelock
from pydantic import BaseModel, ValidationError

from orange_core.clock import utcnow
from orange_core.paths import home_paths

__all__ = [
    "OK",
    "LiteratureUsageStore",
    "ServiceDayUsage",
    "parse_rate_headers",
]

log = logging.getLogger(__name__)

#: ``last_outcome`` of a request that got an answer the service meant (2xx, or a 4xx such as 404 that
#: says "no such work").
OK = "ok"
_KEEP_DAYS = 31
#: Services whose ``x-ratelimit-*`` headers are not request limits (OpenAlex: daily credits).
_CREDIT_HEADER_SERVICES = frozenset({"openalex"})


class ServiceDayUsage(BaseModel):
    """One service's usage on one UTC day."""

    day: str
    service: str
    requests: int = 0
    """Requests sent over the network (each retry counts: it uses the service's limit)."""
    rate_limited: int = 0
    """Answers with HTTP 429."""
    errors: int = 0
    """Failed requests (network errors, 401 / 403, 429, 5xx)."""
    last_request_at: datetime | None = None
    last_status: int | None = None
    """HTTP status of the latest answer (``None`` after a network error)."""
    last_outcome: str | None = None
    """``ok`` or the error code (``literature.*``) of the latest request or event."""
    last_outcome_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    last_rate_limited_at: datetime | None = None
    backoff_until: datetime | None = None
    """End of the longest back-off a service asked for today (``Retry-After``, or after a 429)."""
    remaining: int | None = None
    """Requests left in the service's current window, as its headers said."""
    limit: int | None = None
    """Requests allowed per window, as its headers said."""
    window_s: float | None = None
    """Length of that window in seconds (``ratelimit-policy: 20;w=60`` → 60)."""
    reset_at: datetime | None = None
    """When the window resets, as its headers said."""


def _number(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip().lower().removesuffix("s")
    try:
        return float(text)
    except ValueError:
        return None


def _int(value: str | None) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def parse_rate_headers(headers: Mapping[str, str], *, now: datetime | None = None) -> dict[str, Any]:
    """``remaining`` / ``limit`` / ``window_s`` / ``reset_at`` from a response's rate-limit headers
    (only the keys that are present): ``x-ratelimit-remaining|limit|reset`` (reset: epoch seconds or
    seconds from now), ``ratelimit-remaining|limit|reset`` (IETF draft, reset in seconds),
    ``ratelimit-policy: 20;w=60``, Crossref's ``x-rate-limit-limit`` + ``x-rate-limit-interval: 1s``."""
    h = {k.lower(): v for k, v in headers.items()}
    now = now or utcnow()
    out: dict[str, Any] = {}
    remaining = _int(h.get("x-ratelimit-remaining") or h.get("ratelimit-remaining"))
    if remaining is not None:
        out["remaining"] = remaining
    limit = _int(h.get("x-ratelimit-limit") or h.get("ratelimit-limit") or h.get("x-rate-limit-limit"))
    if limit is not None:
        out["limit"] = limit
    policy = h.get("ratelimit-policy")
    if policy:
        first = policy.split(",", 1)[0]
        quota, *params = [p.strip() for p in first.split(";")]
        if (q := _int(quota)) is not None:
            out.setdefault("limit", q)
        for param in params:
            name, _, value = param.partition("=")
            if name.strip() == "w" and (w := _number(value)) is not None:
                out["window_s"] = w
    if "window_s" not in out and (interval := _number(h.get("x-rate-limit-interval"))) is not None:
        out["window_s"] = interval
    reset = _number(h.get("ratelimit-reset"))
    if reset is not None:
        out["reset_at"] = now + timedelta(seconds=max(0.0, reset))
    else:
        reset = _number(h.get("x-ratelimit-reset"))
        if reset is not None:
            if reset > 1_000_000_000:  # epoch seconds
                out["reset_at"] = datetime.fromtimestamp(reset, tz=UTC)
            else:
                out["reset_at"] = now + timedelta(seconds=max(0.0, reset))
    return out


class LiteratureUsageStore:
    """Per-day, per-service usage in ``~/.orange/cache/literature_usage.json`` (module docstring)."""

    FILE_NAME = "literature_usage.json"

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._thread_lock = threading.Lock()

    @property
    def path(self) -> Path:
        if self._path is None:
            hp = home_paths()
            hp.ensure(hp.cache)
            self._path = hp.cache / self.FILE_NAME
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
        fd, tmp = tempfile.mkstemp(prefix=".literature_usage.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _update(
        self, service: str, now: datetime, fn: Callable[[ServiceDayUsage], None]
    ) -> ServiceDayUsage | None:
        day = now.astimezone(UTC).date().isoformat()
        try:
            with self._thread_lock, self._lock():
                data = self._read()
                days: dict[str, Any] = data["days"]
                raw = (days.get(day) or {}).get(service)
                try:
                    usage = (
                        ServiceDayUsage.model_validate(raw)
                        if isinstance(raw, dict)
                        else ServiceDayUsage(day=day, service=service)
                    )
                except ValidationError:
                    usage = ServiceDayUsage(day=day, service=service)
                fn(usage)
                days.setdefault(day, {})[service] = usage.model_dump(mode="json", exclude_none=True)
                for old in sorted(days)[:-_KEEP_DAYS]:
                    days.pop(old, None)
                self._write(data)
        except (OSError, filelock.Timeout) as exc:  # usage is informational: never fail a request
            log.warning("could not record literature usage of %s: %s", service, exc)
            return None
        return usage

    def record(
        self,
        service: str,
        *,
        status: int | None,
        headers: Mapping[str, str] | None = None,
        error: str | None = None,
        retry_after: float | None = None,
        now: datetime | None = None,
    ) -> ServiceDayUsage | None:
        """One request sent over the network: its HTTP ``status`` (``None`` after a network error),
        the response ``headers``, the ``error`` code when it failed, and ``retry_after``: the seconds of
        a back-off the service asked for (its ``Retry-After``, or Orange's delay after a 429) — not
        Orange's own back-off after a network or server failure."""
        now = now or utcnow()
        limits = (
            parse_rate_headers(headers, now=now)
            if headers is not None and service not in _CREDIT_HEADER_SERVICES
            else {}
        )

        def apply(u: ServiceDayUsage) -> None:
            u.requests += 1
            u.last_request_at = now
            u.last_status = status
            if status == 429:
                u.rate_limited += 1
                u.last_rate_limited_at = now
            if retry_after is not None and retry_after > 0:
                until = now + timedelta(seconds=retry_after)
                if u.backoff_until is None or until > u.backoff_until:
                    u.backoff_until = until
            if error:
                u.errors += 1
                u.last_error, u.last_error_at = error, now
                u.last_outcome, u.last_outcome_at = error, now
            else:
                u.last_outcome, u.last_outcome_at = OK, now
            for key, value in limits.items():
                setattr(u, key, value)

        return self._update(service, now, apply)

    def note_error(self, service: str, error: str, *, now: datetime | None = None) -> ServiceDayUsage | None:
        """An error found after the answer was counted (a bot-wall page, a daily budget): it becomes the
        latest outcome without counting another request."""
        now = now or utcnow()

        def apply(u: ServiceDayUsage) -> None:
            u.last_error, u.last_error_at = error, now
            u.last_outcome, u.last_outcome_at = error, now

        return self._update(service, now, apply)

    def today(self, service: str, *, now: datetime | None = None) -> ServiceDayUsage | None:
        day = (now or utcnow()).astimezone(UTC).date().isoformat()
        raw = (self._read()["days"].get(day) or {}).get(service)
        try:
            return ServiceDayUsage.model_validate(raw) if isinstance(raw, dict) else None
        except ValidationError:
            return None

    def all_today(self, *, now: datetime | None = None) -> dict[str, ServiceDayUsage]:
        day = (now or utcnow()).astimezone(UTC).date().isoformat()
        out: dict[str, ServiceDayUsage] = {}
        for service, raw in (self._read()["days"].get(day) or {}).items():
            if isinstance(raw, dict):
                try:
                    out[service] = ServiceDayUsage.model_validate(raw)
                except ValidationError:
                    continue
        return out
