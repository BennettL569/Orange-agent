"""Live smoke tests against the real services (one request each, keyless, no contact address).

Deselected by default (``-m 'not live'``); run with::

    ORANGE_LIVE_TESTS=1 uv run pytest packages/orange-core/tests/literature/test_live.py -m live
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from orange_core.config import LiteratureSection
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.service import LiteratureService, VerificationMethod
from orange_core.literature.sources import ArxivSource, CrossrefSource, DblpSource, OpenAlexSource

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("ORANGE_LIVE_TESTS") != "1", reason="set ORANGE_LIVE_TESTS=1 to hit real APIs"),
]


def _http(tmp_path: Path) -> LiteratureHttp:
    return LiteratureHttp(cache_dir=tmp_path / "http", timeout=60.0)


async def test_live_openalex_singleton_is_free(tmp_path: Path) -> None:
    async with _http(tmp_path) as http:
        work = await OpenAlexSource(http).get(KeyScheme.DOI, "10.1038/nature14539")
    assert work is not None and work.title.lower() == "deep learning" and work.year == 2015


async def test_live_crossref_retraction(tmp_path: Path) -> None:
    async with _http(tmp_path) as http:
        status = await CrossrefSource(http).retraction_status("10.1016/S0140-6736(97)11096-0")
    assert status is not None and status.retracted is True
    assert status.notices[0].notice_doi == "10.1016/s0140-6736(10)60175-4"


async def test_live_arxiv_lookup(tmp_path: Path) -> None:
    async with _http(tmp_path) as http:
        works = await ArxivSource(http).get_many(["1706.03762", "1706.99999"])  # well-formed but unknown
    assert works[0] is not None and works[0].title == "Attention Is All You Need"
    assert works[1] is None


async def test_live_dblp_sparql_title_lookup_with_authors(tmp_path: Path) -> None:
    async with _http(tmp_path) as http:
        works = await DblpSource(http).lookup_title("Attention is all you need", year=2017)
    nips = next(w for w in works if w.ids.dblp == "conf/nips/VaswaniSPUJGKP17")
    assert nips.title == "Attention is All you Need"
    assert nips.authors and nips.authors[0].family == "Vaswani"


async def test_live_dblp_keyword_search(tmp_path: Path) -> None:
    async with _http(tmp_path) as http:
        res = await DblpSource(http).search("retrieval-augmented benchmark", limit=5, year_from=2024)
    assert res.works and all(w.year and w.year >= 2024 for w in res.works)
    assert all("retrieval-augmented" in w.title.lower() for w in res.works)
    assert any(w.authors for w in res.works)


async def test_live_verify_reference_by_title(tmp_path: Path) -> None:
    async with _http(tmp_path) as http:
        svc = LiteratureService(http, LiteratureSection(sources=["dblp"]))
        result = await svc.verify_reference(title="Attention Is All You Need", authors=["Vaswani, A."], year=2017)
    assert result.verified and result.method is VerificationMethod.DBLP
