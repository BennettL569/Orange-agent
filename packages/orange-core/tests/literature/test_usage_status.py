"""Per-service usage of today, rate-limit headers, back-off and the status shown by Settings → APIs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.literature.errors import SourceRateLimited, SourceUnavailable
from orange_core.literature.http import (
    MAILTO_SERVICES,
    OpenAlexUsageStore,
    RateLimiterRegistry,
)
from orange_core.literature.sources.europepmc import EUROPEPMC_BASE
from orange_core.literature.status import api_status, service_bucket
from orange_core.literature.testing import FakeTimer, make_test_http
from orange_core.literature.usage import LiteratureUsageStore, parse_rate_headers

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)


def test_parse_rate_headers() -> None:
    xr = parse_rate_headers(
        {"x-ratelimit-limit": "100", "x-ratelimit-remaining": "7", "x-ratelimit-reset": "30"}, now=NOW
    )
    assert (xr.get("limit"), xr.get("remaining")) == (100, 7)
    assert xr.get("reset_at") == NOW + timedelta(seconds=30)
    ietf = parse_rate_headers({"ratelimit-policy": "20;w=60", "ratelimit-remaining": "18"}, now=NOW)
    assert (ietf.get("limit"), ietf.get("remaining"), ietf.get("window_s")) == (20, 18, 60.0)
    epoch = int((NOW + timedelta(minutes=5)).timestamp())
    absolute = parse_rate_headers({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(epoch)}, now=NOW)
    assert absolute.get("reset_at") == NOW + timedelta(minutes=5)  # an epoch reset is absolute
    assert parse_rate_headers({}, now=NOW) == {}


def test_usage_store_counts_today(tmp_path: Path) -> None:
    store = LiteratureUsageStore(tmp_path / "usage.json")
    store.record(
        "europepmc", status=200, headers={"ratelimit-policy": "20;w=60", "ratelimit-remaining": "19"}, now=NOW
    )
    store.record("europepmc", status=429, error="literature.rate_limited", retry_after=30, now=NOW)
    store.record("europepmc", status=503, error="literature.source_unavailable", now=NOW)
    day = store.today("europepmc", now=NOW)
    assert day is not None and day.requests == 3 and day.rate_limited == 1 and day.errors == 2  # 429 included
    assert day.backoff_until == NOW + timedelta(seconds=30)
    assert day.last_error == "literature.source_unavailable" and day.remaining == 19 and day.limit == 20
    # a bot wall found after the answer was counted: the latest outcome, not another request
    store.note_error("europepmc", "literature.blocked", now=NOW)
    day = store.today("europepmc", now=NOW)
    assert day is not None and day.requests == 3 and day.last_outcome == "literature.blocked"
    assert store.today("europepmc", now=NOW + timedelta(days=1)) is None  # a new UTC day
    assert set(store.all_today(now=NOW)) == {"europepmc"}


def test_usage_store_never_raises_on_a_broken_file(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    path.write_text("{not json", encoding="utf-8")
    store = LiteratureUsageStore(path)
    assert store.today("arxiv", now=NOW) is None
    store.record("arxiv", status=200, now=NOW)  # rewritten, not raised
    assert store.today("arxiv", now=NOW) is not None


@respx.mock
async def test_http_logs_every_attempt_and_refuses_locally_during_a_long_backoff(tmp_path: Path) -> None:
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer, max_retries=1, max_retry_after=60)
    route = respx.get(f"{EUROPEPMC_BASE}/search").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(
                200, json={"hitCount": 0}, headers={"ratelimit-remaining": "5", "ratelimit-limit": "20"}
            ),
            httpx.Response(429, headers={"Retry-After": "600"}),
        ]
    )
    await http.request("europepmc", f"{EUROPEPMC_BASE}/search", params={"query": "a"})
    assert 2.0 in timer.sleeps  # the Retry-After was waited for
    usage = http.service_usage.today("europepmc")
    assert usage is not None and usage.requests == 2 and usage.rate_limited == 1 and usage.remaining == 5
    with pytest.raises(SourceRateLimited):
        await http.request("europepmc", f"{EUROPEPMC_BASE}/search", params={"query": "b"})
    assert route.call_count == 3
    # the 600 s back-off is remembered: the next request is refused without being sent
    with pytest.raises(SourceRateLimited) as refused:
        await http.request("europepmc", f"{EUROPEPMC_BASE}/search", params={"query": "c"})
    assert refused.value.details["local"] is True and route.call_count == 3
    status = api_status("europepmc", limiters=http.limiters, usage=http.service_usage)
    assert status.state == "backing_off" and status.retry_after_s is not None and status.retry_after_s > 500
    await http.aclose()


@respx.mock
async def test_contact_email_only_to_the_services_that_use_it(tmp_path: Path) -> None:
    http = make_test_http(tmp_path, mailto="me@example.org")
    assert MAILTO_SERVICES == {"crossref", "openalex", "unpaywall"}
    assert "mailto:me@example.org" in http.user_agent_for("crossref")
    for service in (
        "europepmc",
        "openreview",
        "datacite",
        "opencitations",
        "semantic_scholar",
        "arxiv",
        "dblp",
    ):
        assert "me@example.org" not in http.user_agent_for(service), service
    route = respx.get(f"{EUROPEPMC_BASE}/search").mock(return_value=httpx.Response(200, json={"hitCount": 0}))
    await http.request("europepmc", f"{EUROPEPMC_BASE}/search", params={"query": "a"})
    assert "me@example.org" not in route.calls.last.request.headers["user-agent"]
    await http.aclose()


def test_api_status_states(tmp_path: Path) -> None:
    limiters = RateLimiterRegistry(clock=FakeTimer())
    usage = LiteratureUsageStore(tmp_path / "usage.json")
    credits = OpenAlexUsageStore(tmp_path / "openalex_usage.json")

    def status(service: str, **kw: object):  # type: ignore[no-untyped-def]
        return api_status(service, now=NOW, limiters=limiters, usage=usage, openalex_usage=credits, **kw)  # type: ignore[arg-type]

    idle = status("arxiv")
    assert idle.state == "idle" and idle.requests_today == 0 and idle.interval_s == 3.0
    assert status("arxiv", enabled=False).state == "off"
    usage.record("arxiv", status=200, now=NOW)
    assert status("arxiv").state == "ok"
    usage.record("openreview", status=403, error="literature.blocked", now=NOW)
    assert status("openreview").state == "blocked"
    usage.record("crossref", status=503, error="literature.source_unavailable", now=NOW - timedelta(hours=2))
    assert status("crossref").state == "ok"  # an old failure is history, not the current state
    usage.record(
        "datacite", status=503, error="literature.source_unavailable", now=NOW - timedelta(minutes=1)
    )
    assert status("datacite").state == "unavailable"
    usage.record("opencitations", status=401, error="literature.auth_failed", now=NOW)
    assert status("opencitations").state == "auth_failed"
    usage.record("europepmc", status=429, error="literature.rate_limited", now=NOW - timedelta(minutes=5))
    usage.record("europepmc", status=200, now=NOW - timedelta(minutes=4))
    assert status("europepmc").state == "rate_limited"  # limited within the last 15 minutes
    # OpenAlex: requests and credits are reported separately; no credits left → exhausted
    credits.record(
        {"x-ratelimit-limit": "100000", "x-ratelimit-remaining": "0", "x-ratelimit-credits-used": "10"},
        account="anonymous",
        now=NOW,
    )
    openalex = status("openalex")
    assert (
        openalex.state == "exhausted" and openalex.credits_remaining == 0 and openalex.credits_limit == 100000
    )
    assert status("openalex", openalex_keyed=True).state == "idle"  # the keyed account is another budget


def test_a_window_that_has_ended_is_not_shown(tmp_path: Path) -> None:
    limiters = RateLimiterRegistry(clock=FakeTimer())
    usage = LiteratureUsageStore(tmp_path / "usage.json")
    at = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)
    headers = {"ratelimit-policy": "20;w=60", "ratelimit-remaining": "0", "ratelimit-reset": "60"}
    usage.record("openreview", status=200, headers=headers, now=at)
    during = api_status("openreview", now=at + timedelta(seconds=30), limiters=limiters, usage=usage)
    assert (during.remaining, during.limit, during.reset_at) == (0, 20, at + timedelta(seconds=60))
    # ten hours later "0 of 20 left" says nothing about the current window: dropped, the policy stays
    later = api_status("openreview", now=at + timedelta(hours=10), limiters=limiters, usage=usage)
    assert (later.remaining, later.reset_at, later.limit, later.window_s) == (None, None, 20, 60.0)
    assert later.state == "ok"


@respx.mock
async def test_orange_s_own_back_off_is_not_recorded_as_the_service_s_request(tmp_path: Path) -> None:
    http = make_test_http(tmp_path, max_retries=1)
    url = f"{EUROPEPMC_BASE}/search"
    route = respx.get(url).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(SourceUnavailable):
        await http.request("europepmc", url, params={"query": "a"})
    day = http.service_usage.today("europepmc")
    assert day is not None and day.requests == 2 and day.backoff_until is None
    assert day.last_outcome == SourceUnavailable.code
    # while this process still holds its own back-off: "not answering", with the wait — not "the
    # service asked Orange to slow down"
    http.limiters.get("europepmc").defer(5)
    status = api_status("europepmc", limiters=http.limiters, usage=http.service_usage)
    assert status.state == "unavailable" and status.retry_after_s is not None and status.until is not None
    # a 5xx without Retry-After: Orange's back-off too; a 429 is the service asking (recorded)
    route.side_effect = [httpx.Response(503), httpx.Response(200, json={"hitCount": 0})]
    await http.request("europepmc", url, params={"query": "b"})
    day = http.service_usage.today("europepmc")
    assert day is not None and day.backoff_until is None
    route.side_effect = [httpx.Response(429), httpx.Response(200, json={"hitCount": 0})]
    await http.request("europepmc", url, params={"query": "c"})
    day = http.service_usage.today("europepmc")
    assert day is not None and day.backoff_until is not None
    await http.aclose()


def test_service_buckets() -> None:
    assert service_bucket("crossref", mailto=True) == "crossref_polite"
    assert service_bucket("crossref") == "crossref_public"
    assert service_bucket("semantic_scholar") == "semantic_scholar_public"
    assert service_bucket("semantic_scholar", keyed=True) == "semantic_scholar"
    assert service_bucket("europepmc") == "europepmc"
