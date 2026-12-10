"""The library's retraction re-check and PubMed's ``Retracted Publication`` flag (Europe PMC): an entry
PubMed flags stays retracted and uncitable when Crossref and OpenAlex do not know of the retraction, a
re-check that cannot ask Europe PMC keeps it, and entries with only a PubMed id are checked
(``docs/dev/REFERENCES.md`` §3)."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import respx
from orange_core.config import AppConfig, LiteratureSection
from orange_core.literature.service import LiteratureService
from orange_core.literature.sources.europepmc import EUROPEPMC_BASE
from orange_core.literature.testing import make_test_http
from orange_core.references.retractions import entry_pmid, needs_retraction_check
from orange_core.references.service import ReferenceService

from .conftest import USER

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
PMID = "9500320"


def _med(*, doi: bool = True) -> dict[str, Any]:
    data = json.loads((FIXTURES / "europepmc.article.med_retracted.json").read_text(encoding="utf-8"))
    if not doi:
        data = copy.deepcopy(data)
        data["result"].pop("doi", None)
    return data


def _literature(tmp_path: Path, sources: list[str]) -> LiteratureService:
    section = LiteratureSection(sources=sources, external_search="keywords_only")  # type: ignore[arg-type]
    return LiteratureService(make_test_http(tmp_path, max_retries=0), section, app_config=AppConfig())


def _registries_not_retracted() -> None:
    rec = _med()["result"]
    doi, title = rec["doi"], rec["title"].rstrip(".")
    message = {
        "status": "ok",
        "message-type": "work",
        "message": {
            "DOI": doi,
            "title": [title],
            "author": [{"given": "A. J.", "family": "Wakefield", "sequence": "first"}],
            "issued": {"date-parts": [[1998]]},
            "published": {"date-parts": [[1998]]},
            "type": "journal-article",
            "container-title": ["Lancet"],
        },
    }
    respx.get(url__regex=r"https://api\.crossref\.org/works/.+").mock(return_value=httpx.Response(200, json=message))
    respx.get(url__regex=r"https://api\.openalex\.org/works/.+").mock(return_value=httpx.Response(404, json={}))
    respx.get(url__regex=r"https://doi\.org/ra/.+").mock(
        return_value=httpx.Response(200, json=[{"DOI": doi, "RA": "Crossref"}])
    )


@respx.mock
async def test_a_pubmed_retraction_is_not_undone_by_crossref_and_openalex(
    tmp_path: Path, make_refs: Callable[..., ReferenceService]
) -> None:
    respx.get(f"{EUROPEPMC_BASE}/article/MED/{PMID}").mock(return_value=httpx.Response(200, json=_med()))
    _registries_not_retracted()
    refs = make_refs(_literature(tmp_path / "all", ["crossref", "openalex", "europepmc"]))
    added = await refs.add(text=f"PMID: {PMID}", actor=USER, allow_unverified=True)
    key = added["entry"].citekey
    entry = refs.get(key)
    assert entry.retracted is True and not entry.citable and entry_pmid(entry) == PMID

    report = await refs.recheck_retractions(older_than=None, actor=USER)
    entry = refs.get(key)
    assert report.retracted == [key] and report.unretracted == [] and report.errors == []
    assert entry.retracted is True and not entry.verified and not entry.citable
    assert entry.retraction is not None and entry.retraction["status"] == "retracted"

    # Europe PMC removed from the project: the re-check cannot ask PubMed, the stored status stays
    refs = make_refs(_literature(tmp_path / "no-epmc", ["crossref", "openalex"]))
    report = await refs.recheck_retractions(older_than=None, actor=USER)
    entry = refs.get(key)
    assert report.unretracted == [] and report.errors == [{"citekey": key, "code": "literature.lookup_unsupported"}]
    assert entry.retracted is True and not entry.citable


@respx.mock
async def test_entries_with_only_a_pubmed_id_are_checked(
    tmp_path: Path, make_refs: Callable[..., ReferenceService]
) -> None:
    route = respx.get(f"{EUROPEPMC_BASE}/article/MED/{PMID}").mock(
        return_value=httpx.Response(200, json=_med(doi=False))
    )
    refs = make_refs(_literature(tmp_path, ["crossref", "openalex", "europepmc"]))
    added = await refs.add(text=f"PMID: {PMID}", actor=USER, allow_unverified=True)
    key = added["entry"].citekey
    entry = refs.get(key)
    assert entry.csl.get("DOI") is None and needs_retraction_check(entry)

    calls = route.call_count
    report = await refs.recheck_retractions(older_than=None, actor=USER)
    assert report.no_doi == [] and report.checked == [key] and report.retracted == [key]
    assert route.call_count == calls + 1
    assert refs.get(key).retracted is True
