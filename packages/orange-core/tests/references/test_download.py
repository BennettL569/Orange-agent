"""The guarded full-text downloader: public hosts only (every redirect checked before it is requested),
http(s) only, size caps, generic User-Agent, rate buckets. No network: ``httpx.MockTransport``."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from orange_core.references.download import (
    MAX_REDIRECTS,
    check_url,
    download,
    is_public_address,
    rate_bucket,
)
from orange_core.references.errors import FulltextDownloadFailed, FulltextTooLarge, HostRefused

from .conftest import PUBLIC_IP, Web, instant_limiters, public_resolver


async def _get(web: Web, url: str, dest: Path, *, limit: int = 1024) -> object:
    async with web.client() as client:
        return await download(
            client, url, dest, limit=limit, resolver=public_resolver, limiters=instant_limiters()
        )


@pytest.mark.parametrize(
    ("address", "public"),
    [
        (PUBLIC_IP, True),
        ("2606:4700::6810:84e5", True),
        ("127.0.0.1", False),
        ("10.1.2.3", False),
        ("172.16.0.1", False),
        ("192.168.1.1", False),
        ("169.254.169.254", False),  # cloud metadata
        ("100.64.0.1", False),  # carrier-grade NAT
        ("0.0.0.0", False),
        ("224.0.0.1", False),
        ("255.255.255.255", False),
        ("::1", False),
        ("fe80::1", False),
        ("fc00::1", False),
        ("::ffff:127.0.0.1", False),  # IPv4-mapped loopback
        ("::ffff:151.101.1.10", True),
        ("not an address", False),
    ],
)
def test_is_public_address(address: str, public: bool) -> None:
    assert is_public_address(address) is public


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("file:///etc/passwd", "scheme"),
        ("ftp://ftp.example.org/paper.pdf", "scheme"),
        ("javascript:alert(1)", "scheme"),
        ("https://user:secret@example.org/paper.pdf", "credentials"),
        ("http://localhost:8000/paper.pdf", "local_name"),
        ("http://printer.local/paper.pdf", "local_name"),
        ("http://127.0.0.1/paper.pdf", "not_public"),
        ("http://[::1]/paper.pdf", "not_public"),
        ("http://169.254.169.254/latest/meta-data", "not_public"),
        ("http://router.lan/paper.pdf", "not_public"),  # resolves to a private address
        ("https:///paper.pdf", "no_host"),
    ],
)
async def test_refused_urls(url: str, reason: str) -> None:
    with pytest.raises(HostRefused) as err:
        await check_url(url, public_resolver)
    assert err.value.details["reason"] == reason


async def test_public_hosts_pass_and_dns_failures_are_reported() -> None:
    assert await check_url("https://arxiv.org/e-print/2401.00002", public_resolver) == "arxiv.org"
    assert await check_url(f"http://{PUBLIC_IP}/a.pdf", public_resolver) == PUBLIC_IP

    async def broken(host: str) -> list[str]:
        raise OSError("no such host")

    with pytest.raises(FulltextDownloadFailed) as err:
        await check_url("https://nowhere.example/a.pdf", broken)
    assert err.value.details["error"] == "dns"

    async def mixed(host: str) -> list[str]:
        return [PUBLIC_IP, "10.0.0.5"]  # one private answer is enough to refuse

    with pytest.raises(HostRefused):
        await check_url("https://mixed.example/a.pdf", mixed)


async def test_download_follows_checked_redirects(tmp_path: Path, web: Web) -> None:
    web.routes["https://doi.example/10.1/x"] = httpx.Response(302, headers={"Location": "/landing"})
    web.routes["https://doi.example/landing"] = httpx.Response(
        301, headers={"Location": "https://cdn.example/files/x.pdf"}
    )
    seen_agents: list[str] = []

    def pdf(request: httpx.Request) -> httpx.Response:
        seen_agents.append(request.headers["User-Agent"])
        return httpx.Response(200, content=b"%PDF-1.4 body", headers={"Content-Type": "application/pdf"})

    web.routes["https://cdn.example/files/x.pdf"] = pdf
    got = await _get(web, "https://doi.example/10.1/x", tmp_path / "x.pdf")
    assert got.url == "https://cdn.example/files/x.pdf"  # type: ignore[attr-defined]
    assert got.bytes == len(b"%PDF-1.4 body") and got.content_type == "application/pdf"  # type: ignore[attr-defined]
    assert (tmp_path / "x.pdf").read_bytes() == b"%PDF-1.4 body"
    assert len(got.sha256) == 64  # type: ignore[attr-defined]
    assert "mailto" not in seen_agents[0] and "@" not in seen_agents[0]


async def test_a_redirect_to_the_local_network_is_refused_before_it_is_requested(
    tmp_path: Path, web: Web
) -> None:
    for target in ("http://127.0.0.1:8000/admin", "http://router.lan/", "file:///etc/passwd"):
        web.routes["https://oa.example/paper.pdf"] = httpx.Response(302, headers={"Location": target})
        with pytest.raises(HostRefused):
            await _get(web, "https://oa.example/paper.pdf", tmp_path / "p.pdf")
    assert all("127.0.0.1" not in u and "router.lan" not in u for u in web.seen)


async def test_too_many_redirects(tmp_path: Path, web: Web) -> None:
    for i in range(MAX_REDIRECTS + 1):
        web.routes[f"https://loop.example/{i}"] = httpx.Response(
            302, headers={"Location": f"https://loop.example/{i + 1}"}
        )
    web.routes[f"https://loop.example/{MAX_REDIRECTS + 1}"] = httpx.Response(200, content=b"%PDF-")
    with pytest.raises(FulltextDownloadFailed) as err:
        await _get(web, "https://loop.example/0", tmp_path / "p.pdf")
    assert err.value.details["error"] == "redirects"
    web.seen.clear()
    got = await _get(web, "https://loop.example/1", tmp_path / "p.pdf")  # exactly MAX_REDIRECTS hops
    assert got.url == f"https://loop.example/{MAX_REDIRECTS + 1}"  # type: ignore[attr-defined]


async def test_http_errors_and_size_caps(tmp_path: Path, web: Web) -> None:
    web.routes["https://oa.example/missing.pdf"] = httpx.Response(403, text="forbidden")
    with pytest.raises(FulltextDownloadFailed) as err:
        await _get(web, "https://oa.example/missing.pdf", tmp_path / "p.pdf")
    assert err.value.details == {"host": "oa.example", "status": 403, "error": "http"}

    web.routes["https://oa.example/declared.pdf"] = httpx.Response(
        200, content=b"%PDF-" + b"x" * 10, headers={"Content-Length": "999999"}
    )
    with pytest.raises(FulltextTooLarge):
        await _get(web, "https://oa.example/declared.pdf", tmp_path / "p.pdf", limit=100)

    async def stream():  # no Content-Length: the streamed size is counted
        for _ in range(10):
            yield b"x" * 50

    web.routes["https://oa.example/streamed.pdf"] = lambda request: httpx.Response(200, content=stream())
    with pytest.raises(FulltextTooLarge):
        await _get(web, "https://oa.example/streamed.pdf", tmp_path / "p.pdf", limit=100)

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    web.routes["https://oa.example/down.pdf"] = broken
    with pytest.raises(FulltextDownloadFailed) as err:
        await _get(web, "https://oa.example/down.pdf", tmp_path / "p.pdf")
    assert err.value.details["error"] == "ConnectError"


def test_rate_buckets() -> None:
    assert rate_bucket("arxiv.org") == "arxiv" and rate_bucket("export.arxiv.org") == "arxiv"
    assert rate_bucket("www.biorxiv.org") == "fulltext" and rate_bucket("notarxiv.org") == "fulltext"


async def test_a_long_back_off_of_the_bucket_refuses_the_download(web: Web, tmp_path: Path) -> None:
    """arXiv asked the literature requests to wait (Retry-After > 60 s, a back-off the bucket keeps): a
    download from arxiv.org fails at once instead of hanging until the back-off ends."""
    limiters = instant_limiters()
    limiters.get("arxiv").defer(3600)
    web.routes["https://arxiv.org/e-print/2401.00002"] = httpx.Response(200, content=b"x")
    async with web.client() as client:
        with pytest.raises(FulltextDownloadFailed) as err:
            await download(
                client,
                "https://arxiv.org/e-print/2401.00002",
                tmp_path / "x",
                limit=1024,
                resolver=public_resolver,
                limiters=limiters,
            )
    assert err.value.details["error"] == "rate_limited"
    assert err.value.details["retry_after"] > 60
    assert web.seen == []
    # other hosts use their own bucket
    web.routes["https://oa.example.org/p.pdf"] = httpx.Response(200, content=b"%PDF-1.4")
    async with web.client() as client:
        await download(
            client,
            "https://oa.example.org/p.pdf",
            tmp_path / "y",
            limit=1024,
            resolver=public_resolver,
            limiters=limiters,
        )


async def test_an_arxiv_retry_after_holds_the_shared_arxiv_bucket(web: Web, tmp_path: Path) -> None:
    limiters = instant_limiters()
    web.routes["https://arxiv.org/pdf/2401.00002"] = httpx.Response(429, headers={"Retry-After": "120"})
    async with web.client() as client:
        with pytest.raises(FulltextDownloadFailed):
            await download(
                client,
                "https://arxiv.org/pdf/2401.00002",
                tmp_path / "x",
                limit=1024,
                resolver=public_resolver,
                limiters=limiters,
            )
    assert limiters.backoff_remaining("arxiv") > 60
    assert limiters.backoff_remaining("fulltext") == 0
