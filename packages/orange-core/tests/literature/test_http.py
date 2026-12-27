from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_core import __version__
from orange_core.clock import frozen_clock
from orange_core.literature.errors import (
    CreditsExhausted,
    OfflineCacheMiss,
    SourceAuthFailed,
    SourceBlocked,
    SourceRateLimited,
    SourceUnavailable,
)
from orange_core.literature.http import (
    HttpResponse,
    LiteratureHttp,
    OpenAlexUsageStore,
    RateLimiter,
    RateLimiterRegistry,
    cache_key,
    default_cache_dir,
    global_rate_limiters,
    offline_scope,
    parse_retry_after,
    public_url,
    user_agent,
)
from orange_core.literature.testing import FakeTimer, make_test_http

OA = "https://api.openalex.org/works"
CR = "https://api.crossref.org/works/10.1000/x"
AX = "https://export.arxiv.org/api/query"
T0 = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def oa_headers(remaining: int, used: int = 10, limit: int = 1000) -> dict[str, str]:
    return {
        "x-ratelimit-credits-used": str(used),
        "x-ratelimit-remaining": str(remaining),
        "x-ratelimit-limit": str(limit),
        "x-ratelimit-cost-usd": str(used / 10000),
        "x-ratelimit-reset": "38390",
    }


# --- user agent -------------------------------------------------------------------------------


def test_user_agent_format() -> None:
    assert user_agent() == f"Orange-research-agent/{__version__} (+https://github.com/)"
    assert user_agent("me@uni.edu") == f"Orange-research-agent/{__version__} (+https://github.com/; mailto:me@uni.edu)"


@respx.mock
async def test_request_sends_ua_and_crossref_mailto(tmp_path: Path) -> None:
    route = respx.get(CR).mock(return_value=httpx.Response(200, json={"message": {}}))
    http = make_test_http(tmp_path, mailto="me@uni.edu")
    await http.request("crossref", CR)
    req = route.calls.last.request
    assert req.headers["user-agent"].endswith("; mailto:me@uni.edu)")
    # the UA puts Crossref requests in the polite pool; URLs (logged by httpx at INFO) never carry it
    assert "mailto" not in req.url.params
    assert http.bucket_for("crossref") == "crossref_polite"


@respx.mock
async def test_mailto_never_appears_in_logs(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    respx.get(CR).mock(return_value=httpx.Response(200, json={"message": {}}))
    http = make_test_http(tmp_path, mailto="alice.private@example.edu")
    with caplog.at_level(logging.DEBUG):
        await http.request("crossref", CR, params={"query": "x"})
    assert caplog.records  # httpx logged the request ...
    assert not [r for r in caplog.records if "alice.private" in r.getMessage()]  # ... without the address


@respx.mock
async def test_no_mailto_when_not_configured(tmp_path: Path) -> None:
    route = respx.get(CR).mock(return_value=httpx.Response(200, json={}))
    http = make_test_http(tmp_path)
    await http.request("crossref", CR)
    req = route.calls.last.request
    assert "mailto" not in req.headers["user-agent"]
    assert "mailto" not in req.url.params
    assert http.bucket_for("crossref") == "crossref_public"


async def test_unknown_service_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        await make_test_http(tmp_path).request("scholar", "https://example.org")


# --- rate limiting ----------------------------------------------------------------------------


async def test_rate_limiter_spacing() -> None:
    timer = FakeTimer()
    limiter = RateLimiter(3.0, clock=timer)
    assert limiter.reserve() == 0
    assert limiter.reserve() == 3.0
    assert limiter.reserve() == 6.0
    timer.advance(100)
    assert limiter.reserve() == 0
    assert await limiter.acquire(timer.sleep) == 3.0
    assert timer.sleeps == [3.0]


def test_default_intervals() -> None:
    reg = RateLimiterRegistry()
    assert reg.interval("arxiv") == 3.0
    assert reg.interval("crossref_polite") == pytest.approx(1 / 3)
    assert reg.interval("crossref_public") == 1.0
    assert reg.interval("openalex_semantic") == 1.0
    assert reg.interval("openalex_search") == 1.0
    assert reg.interval("dblp") == 1.0
    assert reg.get("arxiv") is reg.get("arxiv")


def test_limiters_are_process_wide_by_default(tmp_path: Path) -> None:
    a = LiteratureHttp(cache_dir=tmp_path / "a")
    b = LiteratureHttp(cache_dir=tmp_path / "b")
    assert a.limiters is b.limiters is global_rate_limiters()


@respx.mock
async def test_shared_limiter_spaces_arxiv_requests_across_clients(tmp_path: Path) -> None:
    respx.get(AX).mock(return_value=httpx.Response(200, text="<feed/>"))
    timer = FakeTimer()
    registry = RateLimiterRegistry(clock=timer)
    one = LiteratureHttp(cache_dir=tmp_path / "1", limiters=registry, sleep=timer.sleep, use_cache=False)
    two = LiteratureHttp(cache_dir=tmp_path / "2", limiters=registry, sleep=timer.sleep, use_cache=False)
    await one.request("arxiv", AX, params={"id_list": "1"})
    await two.request("arxiv", AX, params={"id_list": "2"})
    await one.request("arxiv", AX, params={"id_list": "3"})
    assert timer.sleeps == [3.0, 3.0]


@respx.mock
async def test_polite_crossref_is_faster_than_public(tmp_path: Path) -> None:
    respx.get(CR).mock(return_value=httpx.Response(200, json={}))
    timer = FakeTimer()
    polite = make_test_http(tmp_path / "p", timer=timer, mailto="me@uni.edu")
    for _ in range(3):
        await polite.request("crossref", CR, cache=False)
    assert timer.sleeps == [pytest.approx(1 / 3), pytest.approx(1 / 3)]
    timer2 = FakeTimer()
    public = make_test_http(tmp_path / "q", timer=timer2)
    for _ in range(3):
        await public.request("crossref", CR, cache=False)
    assert timer2.sleeps == [1.0, 1.0]


# --- retries ----------------------------------------------------------------------------------


@respx.mock
async def test_retry_after_header_is_honoured(tmp_path: Path) -> None:
    route = respx.get(OA).mock(
        side_effect=[httpx.Response(429, headers={"retry-after": "2"}), httpx.Response(200, json={"results": []})]
    )
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer)
    resp = await http.request("openalex", OA, params={"search": "x"})
    assert resp.status == 200 and route.call_count == 2
    assert 2.0 in timer.sleeps


@respx.mock
async def test_retry_after_from_openalex_body(tmp_path: Path) -> None:
    body = json.loads((Path(__file__).parents[1] / "fixtures/literature/openalex.error.429.anonymous_search_load.json").read_text())
    route = respx.get(OA).mock(side_effect=[httpx.Response(429, json=body), httpx.Response(200, json={"results": []})])
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer)
    assert (await http.request("openalex", OA)).status == 200
    assert route.call_count == 2 and 39.0 in timer.sleeps


@respx.mock
async def test_too_long_retry_after_is_not_waited(tmp_path: Path) -> None:
    route = respx.get(OA).mock(return_value=httpx.Response(429, headers={"retry-after": "600"}))
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer)
    with pytest.raises(SourceRateLimited) as info:
        await http.request("openalex", OA)
    assert route.call_count == 1
    assert info.value.details["retry_after"] == 600.0
    assert 600.0 not in timer.sleeps


@respx.mock
async def test_retries_are_bounded(tmp_path: Path) -> None:
    route = respx.get(OA).mock(return_value=httpx.Response(503))
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer, max_retries=3)
    with pytest.raises(SourceUnavailable) as info:
        await http.request("openalex", OA)
    assert route.call_count == 4
    assert info.value.details["status"] == 503
    # exponential backoff 1, 2, 4 (plus limiter spacing)
    assert [s for s in timer.sleeps if s >= 1] == [1.0, 2.0, 4.0]


@respx.mock
async def test_persistent_429_raises_rate_limited(tmp_path: Path) -> None:
    respx.get(OA).mock(return_value=httpx.Response(429, headers={"retry-after": "1"}))
    with pytest.raises(SourceRateLimited):
        await make_test_http(tmp_path, max_retries=2).request("openalex", OA)


@respx.mock
async def test_a_bucket_that_keeps_refusing_gets_a_rest(tmp_path: Path) -> None:
    """Repeated 429s in the arXiv bucket lengthen each rest until a request succeeds."""
    route = respx.get(AX).mock(return_value=httpx.Response(429, headers={"retry-after": "1"}))
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer, max_retries=3, use_cache=False)

    async def refused(sent: int) -> dict[str, Any]:
        before = route.call_count
        with pytest.raises(SourceRateLimited) as info:
            await http.request("arxiv", AX, params={"id_list": "1"})
        assert route.call_count - before == sent
        return info.value.details

    await refused(4)
    slept = len(timer.sleeps)
    assert (await refused(0))["local"] is True  # not sent, and not waited for
    timer.advance(110)
    await refused(0)  # also near the end of the rest
    assert len(timer.sleeps) == slept
    timer.advance(11)
    await refused(4)
    timer.advance(121)
    await refused(0)  # the second rest is longer
    timer.advance(120)

    route.mock(return_value=httpx.Response(200, text="<feed/>"))
    assert (await http.request("arxiv", AX, params={"id_list": "1"})).status == 200
    route.mock(return_value=httpx.Response(429, headers={"retry-after": "1"}))
    await refused(4)
    timer.advance(121)
    await refused(4)  # after an answer the rest is short again


@respx.mock
async def test_503_breaks_a_streak_of_429s(tmp_path: Path) -> None:
    route = respx.get(AX).mock(side_effect=[httpx.Response(s) for s in (429, 503, 429, 200)])
    http = make_test_http(tmp_path, max_retries=1, use_cache=False)
    with pytest.raises(SourceUnavailable):
        await http.request("arxiv", AX)
    assert (await http.request("arxiv", AX)).status == 200
    assert route.call_count == 4


@respx.mock
@pytest.mark.parametrize("retry_after", [1, 10])
async def test_in_flight_success_ends_rest_but_keeps_spacing_and_retry_after(
    tmp_path: Path, retry_after: int
) -> None:
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer, max_retries=0, use_cache=False)
    limiter = http.limiters.get("arxiv")

    async def in_flight(request: httpx.Request) -> httpx.Response:
        with pytest.raises(SourceRateLimited):
            await http.request("arxiv", AX, params={"id_list": "busy"})
        assert limiter.resting()
        return httpx.Response(200)

    respx.get(AX, params={"id_list": "first"}).mock(side_effect=in_flight)
    respx.get(AX, params={"id_list": "busy"}).mock(
        return_value=httpx.Response(429, headers={"Retry-After": str(retry_after)})
    )
    respx.get(AX, params={"id_list": "next"}).mock(return_value=httpx.Response(200))
    await http.request("arxiv", AX, params={"id_list": "first"})
    assert not limiter.resting()
    assert limiter.backoff_remaining() == retry_after
    assert (await http.request("arxiv", AX, params={"id_list": "next"})).status == 200
    assert timer.sleeps == [3.0, max(3.0, retry_after)]


@respx.mock
async def test_rest_starting_at_reservation_refuses_without_sleep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer)
    limiter = http.limiters.get("arxiv")
    reserve = limiter.reserve

    def reserve_during_rest(**kwargs: Any) -> float | None:
        limiter.refused(1)  # another request got a 429 just after the preflight check
        return reserve(**kwargs)

    monkeypatch.setattr(limiter, "reserve", reserve_during_rest)
    route = respx.get(AX).mock(return_value=httpx.Response(200))
    with pytest.raises(SourceRateLimited) as info:
        await http.request("arxiv", AX)
    assert info.value.details["local"] is True
    assert info.value.details["retry_after"] == 120
    assert not timer.sleeps and not route.called


@respx.mock
async def test_openalex_rest_only_affects_the_refusing_bucket(tmp_path: Path) -> None:
    http = make_test_http(tmp_path, max_retries=0, use_cache=False)
    route = respx.get(OA).mock(side_effect=[httpx.Response(s) for s in (429, 200, 200)])
    with pytest.raises(SourceRateLimited):
        await http.request("openalex", OA, bucket="openalex_search")
    assert (await http.request("openalex", OA, bucket="openalex_semantic")).status == 200
    assert (await http.request("openalex", OA)).status == 200
    with pytest.raises(SourceRateLimited) as info:
        await http.request("openalex", OA, bucket="openalex_search")
    assert info.value.details["local"] is True and route.call_count == 3


@respx.mock
async def test_requests_in_line_are_dropped_when_the_rest_starts(tmp_path: Path) -> None:
    class YieldingTimer(FakeTimer):
        async def sleep(self, seconds: float) -> None:
            await super().sleep(seconds)
            await asyncio.sleep(0)  # let other requests run before this one retries

    route = respx.get(AX).mock(return_value=httpx.Response(429, headers={"retry-after": "1"}))
    timer = YieldingTimer()
    http = make_test_http(tmp_path, timer=timer, max_retries=3, use_cache=False)
    results = await asyncio.gather(
        *(http.request("arxiv", AX, params={"id_list": str(i)}) for i in range(10)), return_exceptions=True
    )
    assert all(isinstance(r, SourceRateLimited) for r in results)
    assert route.call_count == 4  # four refusals across the bucket
    assert len({call.request.url.params["id_list"] for call in route.calls}) == 4
    assert http.limiters.get("arxiv").backoff_remaining() == pytest.approx(120.0, abs=1.0)  # one rest


@respx.mock
async def test_single_refusals_between_answers_never_add_up_to_a_rest(tmp_path: Path) -> None:
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer, max_retries=3, use_cache=False)
    busy, ok = httpx.Response(429, headers={"retry-after": "1"}), httpx.Response(200, text="<feed/>")
    respx.get(AX).mock(side_effect=[busy, ok] * 6)
    for i in range(6):
        assert (await http.request("arxiv", AX, params={"id_list": str(i)})).status == 200


def test_the_rest_has_an_upper_limit() -> None:
    timer = FakeTimer()
    limiter = RateLimiter(3.0, clock=timer)
    rests = []
    for _ in range(6):
        assert limiter.refused(2) == 0.0
        rests.append(limiter.refused(2))
        timer.advance(rests[-1] + 1)
    assert rests == [120.0, 240.0, 480.0, 900.0, 900.0, 900.0]
    for _ in range(1100):  # an unbounded exponent eventually overflows even with the cap
        assert limiter.refused(1) == 900.0
        timer.advance(900.0)


@respx.mock
async def test_transport_errors_are_retried(tmp_path: Path) -> None:
    route = respx.get(OA).mock(side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json={})])
    assert (await make_test_http(tmp_path).request("openalex", OA)).status == 200
    assert route.call_count == 2
    respx.get(AX).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(SourceUnavailable) as info:
        await make_test_http(tmp_path / "b", max_retries=1).request("arxiv", AX)
    assert info.value.details["error"] == "ReadTimeout"


@pytest.mark.parametrize(
    ("response", "retried"),
    [
        (httpx.Response(504), False),  # gateway timeout
        (httpx.Response(503, text="<html>Query timed out</html>"), False),
        (httpx.Response(429, json={"exception": "Operation timed out."}), False),
        (httpx.Response(503, text="maintenance"), True),  # not a timeout: retried as before
        (httpx.Response(429, headers={"retry-after": "1"}, text="time out"), True),  # a real rate limit
    ],
)
@respx.mock
async def test_retry_timeouts_false_never_retries_server_timeouts(
    tmp_path: Path, response: httpx.Response, retried: bool
) -> None:
    route = respx.get(OA).mock(return_value=response)
    with pytest.raises((SourceUnavailable, SourceRateLimited)):
        await make_test_http(tmp_path, max_retries=2).request("openalex", OA, retry_timeouts=False)
    assert route.call_count == (3 if retried else 1)


@respx.mock
async def test_retry_timeouts_false_fails_client_timeouts_at_once(tmp_path: Path) -> None:
    route = respx.get(AX).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(SourceUnavailable) as info:
        await make_test_http(tmp_path, max_retries=3).request("arxiv", AX, retry_timeouts=False, request_timeout=2.5)
    assert route.call_count == 1
    assert info.value.details["timeout"] is True and info.value.details["error"] == "ReadTimeout"
    assert route.calls.last.request.extensions["timeout"]["read"] == 2.5
    # default: timeouts are retried like any transport error
    again = respx.get(CR).mock(side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json={})])
    assert (await make_test_http(tmp_path / "b").request("crossref", CR)).status == 200
    assert again.call_count == 2


@pytest.mark.parametrize(
    "response",
    [httpx.Response(504), httpx.Response(503, text="upstream request timed out"), httpx.Response(500, text="Timeout")],
)
@respx.mock
async def test_every_server_timeout_error_says_timeout(tmp_path: Path, response: httpx.Response) -> None:
    respx.get(OA).mock(return_value=response)
    for retry in (False, True):
        with pytest.raises(SourceUnavailable) as info:
            await make_test_http(tmp_path / str(retry), max_retries=0).request("openalex", OA, retry_timeouts=retry)
        assert info.value.details["timeout"] is True and info.value.details["status"] == response.status_code
    respx.get(CR).mock(return_value=httpx.Response(502, text="Bad gateway"))
    with pytest.raises(SourceUnavailable) as plain:
        await make_test_http(tmp_path / "c", max_retries=0).request("crossref", CR, retry_timeouts=False)
    assert "timeout" not in plain.value.details


@respx.mock
async def test_connect_timeouts_are_retried_even_without_timeout_retries(tmp_path: Path) -> None:
    """A connect timeout is a network failure, not a query the server could not finish."""
    route = respx.get(AX).mock(side_effect=[httpx.ConnectTimeout("no route"), httpx.Response(200, text="<feed/>")])
    resp = await make_test_http(tmp_path, max_retries=2).request("arxiv", AX, retry_timeouts=False)
    assert resp.status == 200 and route.call_count == 2


@respx.mock
async def test_doi_registration_agency_lookups_are_a_helper_service(tmp_path: Path) -> None:
    route = respx.get("https://doi.org/ra/10.5555/x").mock(return_value=httpx.Response(200, json=[{"RA": "JaLC"}]))
    resp = await make_test_http(tmp_path).request("doi", "https://doi.org/ra/10.5555/x")
    assert resp.json() == [{"RA": "JaLC"}] and route.call_count == 1
    with pytest.raises(ValueError):
        await make_test_http(tmp_path).request("unknown-service", "https://example.org/")


@respx.mock
async def test_server_timeout_429_is_unavailable_not_rate_limited(tmp_path: Path) -> None:
    respx.get(OA).mock(return_value=httpx.Response(429, json={"exception": "Operation timed out"}))
    with pytest.raises(SourceUnavailable) as info:
        await make_test_http(tmp_path, max_retries=0).request("openalex", OA)
    assert info.value.details["timeout"] is True


@pytest.mark.parametrize(
    ("status", "headers", "body", "exc"),
    [
        (401, {"content-type": "application/json"}, b'{"error": "Invalid or missing API key"}', SourceAuthFailed),
        (403, {}, b"Forbidden", SourceBlocked),
        (202, {"content-type": "text/html"}, b"<html>Protected by Anubis. Making sure you're not a bot!</html>", SourceBlocked),
    ],
)
@respx.mock
async def test_errors_are_mapped(tmp_path: Path, status: int, headers: dict, body: bytes, exc: type) -> None:
    route = respx.get(OA).mock(return_value=httpx.Response(status, headers=headers, content=body))
    with pytest.raises(exc):
        await make_test_http(tmp_path).request("openalex", OA)
    assert route.call_count == 1  # never retried


@respx.mock
async def test_client_errors_are_returned(tmp_path: Path) -> None:
    respx.get(OA).mock(return_value=httpx.Response(400, json={"error": "bad"}))
    respx.get(CR).mock(return_value=httpx.Response(404, text="Resource not found."))
    http = make_test_http(tmp_path)
    assert (await http.request("openalex", OA)).status == 400
    resp = await http.request("crossref", CR)
    assert resp.status == 404 and resp.text == "Resource not found." and resp.json_or_none() is None


# --- cache ------------------------------------------------------------------------------------


def test_cache_key_ignores_order_and_secrets() -> None:
    a = cache_key("GET", OA, {"search": "x", "per_page": 5, "api_key": "SECRET", "mailto": "me@x.org"})
    b = cache_key("get", OA, {"per_page": "5", "search": "x"})
    assert a == b
    assert cache_key("GET", OA, {"search": "y"}) != b
    assert cache_key("POST", OA, {"search": "x", "per_page": 5}) != b
    assert "SECRET" not in public_url(OA, {"api_key": "SECRET", "q": "1"})
    assert public_url(OA, {"b": 2, "a": 1}) == f"{OA}?a=1&b=2"


@respx.mock
async def test_cache_hit_skips_network_limiter_and_credits(tmp_path: Path) -> None:
    route = respx.get(OA).mock(return_value=httpx.Response(200, json={"results": [1]}, headers=oa_headers(990)))
    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer)
    first = await http.request("openalex", OA, params={"search": "x", "per_page": 5})
    sleeps_after_first = list(timer.sleeps)
    second = await http.request("openalex", OA, params={"per_page": 5, "search": "x"})
    assert route.call_count == 1
    assert not first.from_cache and second.from_cache
    assert second.json() == {"results": [1]}
    assert timer.sleeps == sleeps_after_first
    usage = http.openalex_usage()
    assert usage is not None and usage.requests == 1 and usage.credits_used == 10


@respx.mock
async def test_cached_url_has_no_secrets(tmp_path: Path) -> None:
    respx.get(CR).mock(return_value=httpx.Response(200, json={}))
    http = make_test_http(tmp_path, mailto="me@uni.edu")
    resp = await http.request("crossref", CR, params={"api_key": "SECRET"})
    assert "SECRET" not in resp.url and "me@uni.edu" not in resp.url
    raw = (tmp_path / "http" / "literature.sqlite").read_bytes()
    assert b"SECRET" not in raw and b"me@uni.edu" not in raw


@respx.mock
async def test_cache_ttl_and_negative_cache(tmp_path: Path) -> None:
    ok = respx.get(OA).mock(return_value=httpx.Response(200, json={}))
    missing = respx.get(CR).mock(return_value=httpx.Response(404, text="Resource not found."))
    with frozen_clock(T0) as clock:
        http = make_test_http(tmp_path)
        await http.request("openalex", OA)
        await http.request("crossref", CR)
        clock.advance(timedelta(hours=23))
        await http.request("openalex", OA)
        await http.request("crossref", CR)
        assert (ok.call_count, missing.call_count) == (1, 1)
        clock.advance(timedelta(hours=2))  # 404s live one day
        await http.request("crossref", CR)
        assert missing.call_count == 2
        clock.advance(timedelta(days=7))  # OpenAlex responses live seven days
        await http.request("openalex", OA)
        assert ok.call_count == 2
        await http.request("openalex", OA, params={"short": 1}, ttl=timedelta(minutes=5))
        clock.advance(timedelta(minutes=4))
        await http.request("openalex", OA, params={"short": 1})
        assert ok.call_count == 3
        clock.advance(timedelta(minutes=2))
        await http.request("openalex", OA, params={"short": 1})
        assert ok.call_count == 4


@respx.mock
async def test_max_age_refuses_old_entries(tmp_path: Path) -> None:
    route = respx.get(CR).mock(return_value=httpx.Response(200, json={}))
    with frozen_clock(T0) as clock:
        http = make_test_http(tmp_path)
        await http.request("crossref", CR)
        clock.advance(timedelta(hours=30))
        await http.request("crossref", CR)  # within the 30-day TTL
        assert route.call_count == 1
        await http.request("crossref", CR, max_age=timedelta(days=1))
        assert route.call_count == 2


@respx.mock
async def test_offline_mode(tmp_path: Path) -> None:
    route = respx.get(OA).mock(return_value=httpx.Response(200, json={"a": 1}))
    with frozen_clock(T0) as clock:
        online = make_test_http(tmp_path)
        await online.request("openalex", OA, params={"q": "cached"})
        clock.advance(timedelta(days=60))  # stale, but offline still serves it
        offline = make_test_http(tmp_path, offline=True)
        assert (await offline.request("openalex", OA, params={"q": "cached"})).json() == {"a": 1}
        with pytest.raises(OfflineCacheMiss):
            await offline.request("openalex", OA, params={"q": "other"})
        with offline_scope(), pytest.raises(OfflineCacheMiss):
            await online.request("openalex", OA, params={"q": "other"})
    assert route.call_count == 1


@respx.mock
async def test_cache_can_be_disabled(tmp_path: Path) -> None:
    route = respx.get(OA).mock(return_value=httpx.Response(200, json={}))
    http = make_test_http(tmp_path, use_cache=False)
    await http.request("openalex", OA)
    await http.request("openalex", OA)
    http2 = make_test_http(tmp_path / "c")
    await http2.request("openalex", OA, cache=False)
    await http2.request("openalex", OA, cache=False)
    assert route.call_count == 4
    assert http2.cache is not None and http2.cache.count() == 0


@respx.mock
@pytest.mark.parametrize("status", [200, 203, 404])
async def test_html_pages_are_errors_and_never_cached(tmp_path: Path, status: int) -> None:
    """A captive portal or proxy page is neither data nor "no such work": SourceUnavailable, and it must
    not poison the cache for weeks."""
    route = respx.get("https://sparql.dblp.org/sparql").mock(
        side_effect=[
            httpx.Response(status, text="<html>Please log in to the Wi-Fi</html>", headers={"content-type": "text/html"}),
            httpx.Response(200, json={"results": {"bindings": []}}),
        ]
    )
    http = make_test_http(tmp_path)
    with pytest.raises(SourceUnavailable) as err:
        await http.request("dblp", "https://sparql.dblp.org/sparql", params={"query": "q"})
    assert err.value.details["status"] == status and "html" in err.value.details["content_type"]
    second = await http.request("dblp", "https://sparql.dblp.org/sparql", params={"query": "q"})
    assert not second.from_cache and second.json() == {"results": {"bindings": []}}
    third = await http.request("dblp", "https://sparql.dblp.org/sparql", params={"query": "q"})
    assert third.from_cache and route.call_count == 2


def test_json_body_maps_bad_json_to_source_unavailable() -> None:
    resp = HttpResponse(status=200, content=b'{"status":"ok","message":{', url="https://api.crossref.org/works/x",
                        headers={"content-type": "application/json"})
    with pytest.raises(SourceUnavailable) as err:
        resp.json_body("crossref")
    assert err.value.details == {"source": "crossref", "url": "https://api.crossref.org/works/x", "status": 200,
                                 "content_type": "application/json"}
    assert HttpResponse(status=200, content=b'{"a": 1}', url="u").json_body("openalex") == {"a": 1}


@pytest.mark.parametrize(
    ("make_response", "expected_calls"),
    [
        # broken gzip from a proxy: httpx.DecodingError (not a TransportError)
        (lambda: httpx.Response(200, stream=httpx.ByteStream(b"not gzip"), headers={"content-encoding": "gzip"}), 2),
        (lambda: httpx.Response(301, headers={"location": "https://api.openalex.org/works"}), 2),
    ],
)
@respx.mock
async def test_request_errors_become_source_unavailable(tmp_path: Path, make_response: Any, expected_calls: int) -> None:
    route = respx.get(OA).mock(side_effect=lambda request: make_response())
    http = make_test_http(tmp_path, max_retries=1)
    with pytest.raises(SourceUnavailable) as err:
        await http.request("openalex", OA)
    assert err.value.details["source"] == "openalex"
    assert route.call_count >= expected_calls  # retried (bounded)


@respx.mock
async def test_cache_clear_and_purge(tmp_path: Path) -> None:
    respx.get(OA).mock(return_value=httpx.Response(200, json={}))
    respx.get(CR).mock(return_value=httpx.Response(200, json={}))
    with frozen_clock(T0) as clock:
        http = make_test_http(tmp_path)
        await http.request("openalex", OA)
        await http.request("crossref", CR)
        assert http.cache is not None and http.cache.count() == 2
        clock.advance(timedelta(days=8))
        assert http.cache.purge_expired() == 1
        assert http.cache.clear("crossref") == 1
        assert http.cache.count() == 0
    await http.aclose()


def test_default_cache_dirs(orange_home: Path, workspace) -> None:  # type: ignore[no-untyped-def]
    assert default_cache_dir() == orange_home / "cache" / "http"
    assert default_cache_dir(workspace.paths.http_cache) == workspace.root / ".orange-cache" / "http"


# --- OpenAlex credits -------------------------------------------------------------------------


@respx.mock
async def test_credit_accounting_persisted_per_day(tmp_path: Path) -> None:
    respx.get(OA).mock(
        side_effect=[
            httpx.Response(200, json={}, headers=oa_headers(990)),
            httpx.Response(200, json={}, headers=oa_headers(980)),
            httpx.Response(200, json={}, headers=oa_headers(990)),
        ]
    )
    with frozen_clock(T0) as clock:
        http = make_test_http(tmp_path)
        await http.request("openalex", OA, params={"q": 1})
        await http.request("openalex", OA, params={"q": 2})
        assert http.openalex_remaining_credits() == 980
        usage = http.openalex_usage()
        assert usage is not None and (usage.requests, usage.credits_used, usage.limit) == (2, 20, 1000)
        assert usage.cost_usd == pytest.approx(0.002)
        data = json.loads((tmp_path / "openalex_usage.json").read_text())
        assert data["days"]["2026-11-27"]["anonymous"]["remaining"] == 980
        clock.advance(timedelta(days=1))
        assert http.openalex_remaining_credits() is None  # new UTC day, budget reset
        await http.request("openalex", OA, params={"q": 3})
        assert http.openalex_remaining_credits() == 990
        assert len(http.usage.history()) == 2


@respx.mock
async def test_keyed_account_is_separate(tmp_path: Path) -> None:
    respx.get(OA).mock(return_value=httpx.Response(200, json={}, headers=oa_headers(9990, limit=10000)))
    http = make_test_http(tmp_path)
    await http.request("openalex", OA, headers={"Authorization": "Bearer k"})
    assert http.openalex_remaining_credits(keyed=True) == 9990
    assert http.openalex_remaining_credits() is None


@respx.mock
async def test_preflight_refuses_when_credits_are_short(tmp_path: Path) -> None:
    route = respx.get(OA).mock(return_value=httpx.Response(200, json={}, headers=oa_headers(5)))
    http = make_test_http(tmp_path)
    await http.request("openalex", OA, params={"q": "first"}, expected_credits=10)
    with pytest.raises(CreditsExhausted) as info:
        await http.request("openalex", OA, params={"q": "second"}, expected_credits=10)
    assert info.value.details == {"source": "openalex", "remaining": 5, "needed": 10}
    assert route.call_count == 1
    # free singletons (expected cost 0) still go through
    single = respx.get(f"{OA}/W1").mock(return_value=httpx.Response(200, json={}))
    await http.request("openalex", f"{OA}/W1")
    assert single.call_count == 1


@respx.mock
async def test_daily_budget_429(tmp_path: Path) -> None:
    route = respx.get(OA).mock(
        return_value=httpx.Response(429, json={"error": "Rate limit exceeded", "reason": "daily_budget"})
    )
    http = make_test_http(tmp_path)
    with pytest.raises(CreditsExhausted):
        await http.request("openalex", OA)
    assert route.call_count == 1  # not retried
    assert http.openalex_remaining_credits() == 0


def test_usage_store_tolerates_garbage(tmp_path: Path) -> None:
    path = tmp_path / "u.json"
    path.write_text("not json")
    store = OpenAlexUsageStore(path)
    assert store.remaining(account="anonymous") is None
    store.record({"x-ratelimit-remaining": "7", "x-ratelimit-cost-usd": "nan?"}, account="anonymous", now=T0)
    assert store.remaining(account="anonymous", now=T0) == 7


def test_usage_store_default_path(orange_home: Path) -> None:
    store = OpenAlexUsageStore()
    assert store.path == orange_home / "cache" / "openalex_usage.json"


# --- misc -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("39", 39.0),
        ("0", 0.0),
        ("-5", 0.0),
        ("Fri, 27 Nov 2026 12:01:00 GMT", 60.0),
        ("Fri, 27 Nov 2026 11:00:00 GMT", 0.0),
        ("soon", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_retry_after(value: str | None, expected: float | None) -> None:
    assert parse_retry_after(value, now=T0) == expected


async def test_owned_client_is_closed(tmp_path: Path) -> None:
    async with make_test_http(tmp_path) as http:
        client = http.client
        assert http.user_agent.startswith("Orange-research-agent/")
    assert client.is_closed


async def test_injected_client_is_not_closed(tmp_path: Path) -> None:
    client = httpx.AsyncClient()
    http = LiteratureHttp(client=client, cache_dir=tmp_path)
    assert http.client is client
    await http.aclose()
    assert not client.is_closed
    await client.aclose()
