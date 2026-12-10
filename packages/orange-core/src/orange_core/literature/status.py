"""Rate-limit and usage status of one literature service, as the API settings show it (plan §5.9, §7).

:func:`api_status` combines three things:

* today's record of :class:`~orange_core.literature.usage.LiteratureUsageStore` (requests, 429s, the
  latest outcome, the limits the service reported);
* the limiters of this process (:class:`~orange_core.literature.http.RateLimiterRegistry`): a back-off in
  force, and Orange's own pacing of the service;
* for OpenAlex, today's credits (:class:`~orange_core.literature.http.OpenAlexUsageStore`).

States, first match wins: ``off`` (the caller says the service is disabled or not opted in),
``exhausted`` (OpenAlex has no credits left today), ``unavailable`` while Orange backs off on its own
after a recent server or network failure (``until`` set; the service asked for nothing),
``backing_off`` (a back-off the service asked for — ``Retry-After`` or "too many requests" — is in
force: ``until``), ``auth_failed`` / ``blocked`` (the latest outcome today was a 401 / a 403 or bot wall),
``unavailable`` (the latest outcome, less than :data:`RECENT` ago, was a server or network failure),
``rate_limited`` (a 429 less than :data:`RECENT` ago), ``ok`` (used today, latest outcome fine), ``idle``
(no request today).

The window the service reported (``remaining`` of ``limit`` until ``reset_at``) is dropped once
``reset_at`` has passed (``limit`` and ``window_s`` stay).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from orange_core.clock import utcnow
from orange_core.literature.errors import (
    CreditsExhausted,
    SourceAuthFailed,
    SourceBlocked,
    SourceUnavailable,
)
from orange_core.literature.http import (
    SERVICE_BUCKETS,
    OpenAlexUsageStore,
    RateLimiterRegistry,
    global_rate_limiters,
)
from orange_core.literature.usage import LiteratureUsageStore

__all__ = ["RECENT", "ApiRateState", "ApiRateStatus", "api_status", "service_bucket"]

#: How long a 429 or a failure counts as the current state.
RECENT = timedelta(minutes=15)

ApiRateState = Literal[
    "ok", "idle", "backing_off", "rate_limited", "exhausted", "auth_failed", "blocked", "unavailable", "off"
]


class ApiRateStatus(BaseModel):
    """Usage and rate-limit status of one service today (UTC)."""

    service: str
    state: ApiRateState
    requests_today: int = 0
    """Requests sent over the network today (every retry counts)."""
    rate_limited_today: int = 0
    errors_today: int = 0
    interval_s: float | None = None
    """Orange's own pacing: at most one request every ``interval_s`` seconds."""
    until: datetime | None = None
    """End of the back-off in force (``backing_off``)."""
    retry_after_s: float | None = None
    """Seconds left of that back-off."""
    last_request_at: datetime | None = None
    last_limited_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    remaining: int | None = None
    """Requests left in the service's current window, as its headers said."""
    limit: int | None = None
    window_s: float | None = None
    reset_at: datetime | None = None
    credits_used: int | None = None
    """OpenAlex only: credits used today (a search costs 10, a list call 1)."""
    credits_remaining: int | None = None
    credits_limit: int | None = None


def service_bucket(service: str, *, mailto: bool = False, keyed: bool = False) -> str:
    """The limiter bucket whose pacing a service's status reports: Crossref's polite pool with a contact
    e-mail, Semantic Scholar's keyed bucket with a key, else the service's first bucket."""
    if service == "crossref":
        return "crossref_polite" if mailto else "crossref_public"
    if service == "semantic_scholar":
        return "semantic_scholar" if keyed else "semantic_scholar_public"
    return SERVICE_BUCKETS.get(service, (service,))[0]


def api_status(
    service: str,
    *,
    enabled: bool = True,
    bucket: str | None = None,
    now: datetime | None = None,
    limiters: RateLimiterRegistry | None = None,
    usage: LiteratureUsageStore | None = None,
    openalex_usage: OpenAlexUsageStore | None = None,
    openalex_keyed: bool = False,
) -> ApiRateStatus:
    """The status of ``service`` (module docstring). ``enabled=False`` gives ``off`` (with today's
    counts). ``bucket`` names the limiter whose pacing is reported (default :func:`service_bucket`)."""
    now = now or utcnow()
    limiters = limiters or global_rate_limiters()
    usage = usage or LiteratureUsageStore()
    record = usage.today(service, now=now)
    main = bucket or service_bucket(service)
    out = ApiRateStatus(service=service, state="idle", interval_s=round(limiters.interval(main), 3))
    if record is not None:
        out.requests_today = record.requests
        out.rate_limited_today = record.rate_limited
        out.errors_today = record.errors
        out.last_request_at = record.last_request_at
        out.last_limited_at = record.last_rate_limited_at
        out.last_error, out.last_error_at = record.last_error, record.last_error_at
        out.remaining, out.limit, out.window_s, out.reset_at = (
            record.remaining,
            record.limit,
            record.window_s,
            record.reset_at,
        )
        if out.reset_at is not None and out.reset_at <= now:
            # that window is over: what was left in it says nothing about the current one
            out.remaining, out.reset_at = None, None
    exhausted = False
    if service == "openalex":
        day = (openalex_usage or OpenAlexUsageStore()).today(
            account="key" if openalex_keyed else "anonymous", now=now
        )
        if day is not None:
            out.credits_used, out.credits_remaining, out.credits_limit = (
                day.credits_used,
                day.remaining,
                day.limit,
            )
            exhausted = day.remaining is not None and day.remaining <= 0
    # the longest back-off in force: this process's limiters, or a Retry-After recorded today
    waits = [limiters.backoff_remaining(b) for b in SERVICE_BUCKETS.get(service, (service,))]
    wait = max(waits, default=0.0)
    asked = 0.0  # the part of it the service asked for (recorded with the request)
    if record is not None and record.backoff_until is not None and record.backoff_until > now:
        asked = (record.backoff_until - now).total_seconds()
        wait = max(wait, asked)
    if wait > 0:
        out.until = now + timedelta(seconds=wait)
        out.retry_after_s = round(wait, 1)
    outcome = record.last_outcome if record is not None else None
    outcome_at = record.last_outcome_at if record is not None else None
    recent = outcome_at is not None and now - outcome_at <= RECENT
    limited_recently = out.last_limited_at is not None and now - out.last_limited_at <= RECENT
    failed_recently = outcome == SourceUnavailable.code and recent
    if not enabled:
        out.state = "off"
    elif exhausted or outcome == CreditsExhausted.code:
        out.state = "exhausted"
    elif wait > 0 and asked <= 0 and failed_recently:
        # Orange's own back-off after a network or server failure: the service asked for nothing
        out.state = "unavailable"
    elif wait > 0:
        out.state = "backing_off"
    elif outcome == SourceAuthFailed.code:
        out.state = "auth_failed"
    elif outcome == SourceBlocked.code:
        out.state = "blocked"
    elif failed_recently:
        out.state = "unavailable"
    elif limited_recently:
        out.state = "rate_limited"
    elif out.requests_today > 0:
        out.state = "ok"
    return out
