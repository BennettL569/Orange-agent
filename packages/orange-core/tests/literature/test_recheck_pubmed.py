"""The retraction re-check asks Europe PMC for PubMed's ``Retracted Publication`` flag, like verification
does (``LiteratureService.recheck_retraction``; ``docs/dev/REFERENCES.md`` §3): any service saying
"retracted" wins, works with only a PubMed id are checkable, and a stored "retracted" is not undone by a
check that could not ask Europe PMC."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import httpx
import respx
from orange_core.literature.service import IssueCode
from orange_core.literature.sources.europepmc import EUROPEPMC_BASE

from .test_service_sources import CR_ONE, OA_ONE, crossref_message, make

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
PMID = "9500320"
MED_URL = f"{EUROPEPMC_BASE}/article/MED/{PMID}"


def _med(*, retracted: bool = True) -> dict[str, Any]:
    data = json.loads((FIXTURES / "europepmc.article.med_retracted.json").read_text(encoding="utf-8"))
    if not retracted:
        data = copy.deepcopy(data)
        types = data["result"]["pubTypeList"]["pubType"]
        data["result"]["pubTypeList"]["pubType"] = [t for t in types if t != "Retracted Publication"]
    return data


def _doi_and_title() -> tuple[str, str]:
    rec = _med()["result"]
    return rec["doi"], rec["title"].rstrip(".")


def _registries_not_retracted() -> None:
    """Crossref holds the DOI without a retraction update; OpenAlex does not know it."""
    doi, title = _doi_and_title()
    respx.get(url__regex=CR_ONE).mock(
        return_value=httpx.Response(200, json=crossref_message(doi, title, "Wakefield", 1998))
    )
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404, json={}))
    respx.get(url__regex=r"https://doi\.org/ra/.+").mock(
        return_value=httpx.Response(200, json=[{"DOI": doi, "RA": "Crossref"}])
    )


@respx.mock
async def test_pubmed_flag_counts_in_the_recheck_as_in_verification(tmp_path: Path) -> None:
    respx.get(MED_URL).mock(return_value=httpx.Response(200, json=_med()))
    _registries_not_retracted()
    doi, _ = _doi_and_title()
    svc = make(tmp_path, ["crossref", "openalex", "europepmc"])

    verified = await svc.verify_reference(pmid=PMID)
    assert any(i.code is IssueCode.RETRACTED and i.blocking for i in verified.issues)

    status, issues = await svc.recheck_retraction(doi, pmid=PMID)
    assert status.retracted is True and status.pmid == PMID
    assert any(n.source == "pubmed" for n in status.notices)
    assert [(i.code, i.blocking) for i in issues] == [(IssueCode.RETRACTED, True)]

    # a work with only a PubMed id is checked through Europe PMC alone
    status, issues = await svc.recheck_retraction(None, pmid=PMID)
    assert status.retracted is True and status.checked_via == "europepmc" and status.doi == ""
    assert [i.code for i in issues] == [IssueCode.RETRACTED]


@respx.mock
async def test_pmid_only_without_the_flag_is_not_retracted(tmp_path: Path) -> None:
    med = respx.get(MED_URL).mock(return_value=httpx.Response(200, json=_med(retracted=False)))
    svc = make(tmp_path, ["crossref", "openalex", "europepmc"])
    status, issues = await svc.recheck_retraction(None, pmid=PMID)
    assert status.retracted is False and status.checked_via == "europepmc" and issues == []
    assert med.call_count == 1


@respx.mock
async def test_a_stored_retraction_needs_europe_pmc_to_be_undone(tmp_path: Path) -> None:
    """Crossref and OpenAlex say "not retracted"; whether PubMed still flags it decides."""
    _registries_not_retracted()
    doi, _ = _doi_and_title()

    # Europe PMC is not enabled: the check fails, the stored status must stay
    svc = make(tmp_path / "a", ["crossref", "openalex"])
    status, issues = await svc.recheck_retraction(doi, pmid=PMID, retracted=True)
    assert status.retracted is None and status.error == "literature.lookup_unsupported"
    assert [(i.code, i.blocking) for i in issues] == [(IssueCode.RETRACTION_UNCHECKED, True)]
    # ... but a work not stored as retracted is answered by Crossref and OpenAlex as before
    status, issues = await svc.recheck_retraction(doi, pmid=PMID)
    assert status.retracted is False and issues == []

    # Europe PMC fails: same
    route = respx.get(MED_URL).mock(return_value=httpx.Response(503))
    svc = make(tmp_path / "b", ["crossref", "openalex", "europepmc"])
    status, _ = await svc.recheck_retraction(doi, pmid=PMID, retracted=True)
    assert status.retracted is None and status.error == "literature.source_unavailable"

    # PubMed no longer flags it: definitively not retracted
    route.mock(return_value=httpx.Response(200, json=_med(retracted=False)))
    svc = make(tmp_path / "c", ["crossref", "openalex", "europepmc"])
    status, issues = await svc.recheck_retraction(doi, pmid=PMID, retracted=True)
    assert status.retracted is False and issues == []
