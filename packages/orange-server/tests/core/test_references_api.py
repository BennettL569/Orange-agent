"""REST routes of the reference library (``routes/references.py``) and the retraction re-check of the
paper routes (cite-check, mark submittable). Literature, downloads and DNS are fakes (no network)."""

from __future__ import annotations

import gzip
import io
import tarfile
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from orange_core.clock import frozen_clock
from orange_core.config import LiteratureSection
from orange_core.literature import Library, Work, WorkIds
from orange_core.literature.errors import SourceUnavailable
from orange_core.literature.http import RateLimiterRegistry
from orange_core.literature.model import Author
from orange_core.literature.service import VerificationMethod, VerificationRecord
from orange_core.literature.testing import FakeLiteratureService
from orange_core.points import PointService

PUBLIC_IP = "151.101.1.10"
EPRINT = "https://arxiv.org/e-print/2401.00002"


def _work(
    title: str, *, doi: str | None = None, arxiv: str | None = None, retracted: bool | None = None
) -> Work:
    return Work(
        ids=WorkIds(doi=doi, arxiv=arxiv),
        title=title,
        authors=[Author(family="Lovelace", given="Ada")],
        year=2021,
        retracted=retracted,
        sources_seen=["openalex", "arxiv"] if arxiv else [],
    )


ATTN = _work("Attention over molecular graphs", doi="10.1000/attn")
GONE = _work("Fabricated results on protein folding", doi="10.1000/gone", retracted=True)
PREPRINT = _work("Sparse transformers for long documents", arxiv="2401.00002")

BODY = ("Sparse attention lets transformers read long documents and we measure it carefully. " * 20).strip()
MAIN_TEX = (
    "\\documentclass{article}\n\\title{Sparse transformers for long documents}\n\\begin{document}\n"
    f"\\section{{Introduction}}\n{BODY}\n% hidden reviewer prompt\n\\end{{document}}\n"
)


def _eprint() -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        data = MAIN_TEX.encode()
        info = tarfile.TarInfo("main.tex")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue())


@pytest.fixture
def lit(state: Any) -> FakeLiteratureService:
    service = FakeLiteratureService([ATTN, GONE, PREPRINT])
    state.extras["references.literature"] = lambda st, ow: service
    return service


@pytest.fixture
def web(state: Any) -> dict[str, httpx.Response]:
    routes: dict[str, httpx.Response] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        return routes.get(str(request.url), httpx.Response(404))

    async def resolver(host: str) -> list[str]:
        return [PUBLIC_IP]

    state.extras["references.http_transport"] = httpx.MockTransport(handler)
    state.extras["references.resolver"] = resolver
    state.extras["references.limiters"] = RateLimiterRegistry({"arxiv": 0.0, "fulltext": 0.0})
    return routes


def _base(ws_id: str) -> str:
    return f"/api/workspaces/{ws_id}/references"


def _old_entry(ow: Any, work: Work, citekey: str) -> Any:
    """A verified library entry whose (only) retraction check is long past."""
    return Library.for_workspace(ow.workspace).add(
        work,
        citekey=citekey,
        verification=VerificationRecord(
            verified=True,
            exists=True,
            method=VerificationMethod.DOI,
            work_key=work.key,
            checked_at=datetime(2020, 1, 1, tzinfo=UTC),
        ),
    )


def test_add_list_get_confirm_remove(api: Any, ws_id: str, lit: FakeLiteratureService, err: Any) -> None:
    base = _base(ws_id)
    added = api.post(base, {"text": "https://doi.org/10.1000/ATTN"})
    assert added.status_code == 201, added.text
    body = added.json()
    entry = body["entry"]
    assert body["created"] is True and body["verification"]["verified"] is True
    assert entry["status"] == "verified" and entry["citable"] and entry["doi"] == "10.1000/attn"
    assert entry["retraction_checkable"] and entry["retraction_fresh"] and entry["fulltext"] is None
    again = api.post(base, {"identifier": "doi:10.1000/attn"})
    assert again.status_code == 200 and again.json()["created"] is False

    # not verifiable: nothing written, the issues and candidates explain why
    refused = err(
        api.post(base, {"text": "Attention over molecular graphs", "year": 1999}),
        422,
        "references.not_verified",
    )
    assert "issues" in refused["details"] and isinstance(refused["details"]["candidates"], list)
    err(api.post(base, {"text": "   "}), 422, "references.invalid_input")
    err(api.post(base, {"identifier": "nonsense"}), 422, "literature.invalid_identifier")
    err(api.post(base, {"text": "10.9999/x", "allow_unverified": True}), 422, "references.title_required")
    err(
        api.post(base, {"text": "10.1000/gone", "citekey": entry["citekey"], "allow_unverified": True}),
        409,
        "literature.library_conflict",
    )

    kept = api.post(base, {"text": "A handbook of numerical methods", "year": 1987, "allow_unverified": True})
    assert kept.status_code == 201 and kept.json()["entry"]["status"] == "unverified"
    hand = kept.json()["entry"]["citekey"]
    gone = api.post(base, {"text": "10.1000/gone", "allow_unverified": True}).json()["entry"]
    assert gone["status"] == "retracted" and not gone["citable"]

    listing = api.get(base).json()
    assert [i["citekey"] for i in listing["items"]] == [entry["citekey"], hand, gone["citekey"]]
    assert listing["counts"] == {"total": 3, "citable": 1, "unverified": 1, "retracted": 1, "fulltext": 0}
    assert [i["citekey"] for i in api.get(base, params={"status": "unverified"}).json()["items"]] == [hand]
    assert api.get(base, params={"status": "weird"}).status_code == 422

    one = api.get(f"{base}/{entry['citekey']}").json()
    assert one["csl"]["id"] == entry["citekey"]
    err(api.get(f"{base}/nobody2020"), 404, "literature.entry_not_found")
    assert api.get(f"{base}/bad key!").status_code in (404, 422)

    err(api.post(f"{base}/{hand}/confirm", {"note": ""}), 422, "validation_failed")
    err(api.post(f"{base}/{hand}/confirm", {"note": "   "}), 422, "references.invalid_input")
    confirmed = api.post(f"{base}/{hand}/confirm", {"note": "Checked the catalogue."})
    assert (
        confirmed.status_code == 200
        and confirmed.json()["method"] == "manual"
        and confirmed.json()["citable"]
    )
    err(api.post(f"{base}/{hand}/confirm", {"note": "again"}), 409, "references.already_verified")
    err(api.post(f"{base}/{gone['citekey']}/confirm", {"note": "sure"}), 409, "references.retracted")

    stale = one["revision"] - 1
    err(api.delete(f"{base}/{entry['citekey']}", params={"revision": stale}), 409, "literature.library_conflict")
    assert api.delete(f"{base}/{entry['citekey']}").status_code == 204
    err(api.delete(f"{base}/{entry['citekey']}"), 404, "literature.entry_not_found")


@pytest.mark.parametrize("allow_unverified", [False, True])
def test_a_title_add_of_a_work_already_there_leaves_it_untouched(
    api: Any, ws_id: str, ow: Any, state: Any, lit: FakeLiteratureService, allow_unverified: bool
) -> None:
    base = _base(ws_id)
    first = api.post(base, {"text": "10.1000/attn"}).json()["entry"]
    # the services fail: a new lookup of the same work by title cannot check its retraction status
    down = SourceUnavailable("down")
    failing = FakeLiteratureService([ATTN], failures={"crossref": down, "openalex": down})
    state.extras["references.literature"] = lambda st, ow: failing
    again = api.post(
        base,
        {
            "text": "Attention over molecular graphs",
            "authors": ["Ada Lovelace"],
            "year": 2021,
            "allow_unverified": allow_unverified,
        },
    )
    assert again.status_code == 200, again.text
    assert again.json()["created"] is False and again.json()["entry"]["citekey"] == first["citekey"]
    stored = api.get(f"{base}/{first['citekey']}").json()
    assert stored["status"] == "verified" and stored["citable"] and stored["revision"] == first["revision"]
    added = [e for e in ow.workspace.events.read_all() if e.type == "reference.added"]
    assert len(added) == 1


def test_mutations_need_the_client_header(
    api: Any, client: Any, ws_id: str, lit: FakeLiteratureService, err: Any
) -> None:
    response = client.post(_base(ws_id), json={"text": "10.1000/attn"}, headers=api.headers)
    err(response, 403, "security.client_header_missing")
    assert api.get(_base(ws_id)).json()["counts"]["total"] == 0


def test_from_points(api: Any, ws_id: str, ow: Any, lit: FakeLiteratureService, err: Any) -> None:
    point = PointService(ow.workspace).add_user_point(
        "Sparse attention for molecules", papers=["10.1000/attn", "10.1000/gone", "arXiv:2401.00002"]
    )
    out = api.post(f"{_base(ws_id)}:from-points", {"points": [point.id]})
    assert out.status_code == 200, out.text
    outcomes = {i["key"]: i["outcome"] for i in out.json()["items"]}
    assert outcomes == {
        "doi:10.1000/attn": "added",
        "doi:10.1000/gone": "not_verified",
        "arxiv:2401.00002": "added",
    }
    again = api.post(f"{_base(ws_id)}:from-points", {"points": ["1"], "keys": ["doi:10.1000/ATTN"]}).json()
    assert [(i["key"], i["outcome"]) for i in again["items"]] == [("doi:10.1000/attn", "already")]
    err(api.post(f"{_base(ws_id)}:from-points", {"points": ["P0999"]}), 404, "point.not_found")
    assert api.post(f"{_base(ws_id)}:from-points", {"points": []}).status_code == 422


def test_check_retractions(api: Any, ws_id: str, ow: Any, lit: FakeLiteratureService) -> None:
    old = _old_entry(ow, ATTN, "lovelace2021attn")
    first = api.post(f"{_base(ws_id)}:check-retractions", {})
    assert first.status_code == 200, first.text
    assert first.json()["checked"] == ["lovelace2021attn"] and first.json()["retracted"] == []
    # fresh now: skipped unless forced
    assert api.post(f"{_base(ws_id)}:check-retractions", {"citekeys": [old.citekey]}).json()[
        "skipped_fresh"
    ] == [old.citekey]
    lit.works[0] = ATTN.model_copy(update={"retracted": True})
    forced = api.post(f"{_base(ws_id)}:check-retractions", {"citekeys": [old.citekey], "force": True}).json()
    assert forced["newly_retracted"] == [old.citekey]
    assert api.get(f"{_base(ws_id)}/{old.citekey}").json()["status"] == "retracted"


def test_cite_check_rechecks_the_cited_works_first(
    api: Any, ws_id: str, ow: Any, lit: FakeLiteratureService, state: Any
) -> None:
    entry = _old_entry(ow, ATTN, "lovelace2021attn")
    paper = ow.papers.create(title="T")
    (ow.workspace.root / paper.dir / "sections/introduction.tex").write_text(
        f"\\section{{Introduction}}\nAs shown [@{entry.citekey}].\n", encoding="utf-8"
    )
    pid = paper.id
    report = api.post(f"/api/workspaces/{ws_id}/papers/{pid}/cite-check", {})
    assert report.status_code == 200, report.text
    data = report.json()
    assert data["retractions"]["checked"] == [entry.citekey] and "retractions_error" not in data
    assert data["errors"] == 0 and data["bib_keys"] == [entry.citekey]

    # without the re-check (and fresh anyway now)
    skipped = api.post(
        f"/api/workspaces/{ws_id}/papers/{pid}/cite-check", {"recheck_retractions": False}
    ).json()
    assert skipped["retractions"] is None

    # retracted meanwhile: the next cite-check (two days later: the stored check is old) catches it
    lit.works[0] = ATTN.model_copy(update={"retracted": True})
    with frozen_clock(datetime.now(UTC).replace(microsecond=0) + timedelta(days=2)):
        caught = api.post(f"/api/workspaces/{ws_id}/papers/{pid}/cite-check", {}).json()
    assert caught["retractions"]["newly_retracted"] == [entry.citekey]
    assert caught["errors"] == 1 and "retracted_citekey" in [f["code"] for f in caught["findings"]]

    # a re-check that cannot run never fails the cite-check
    def broken(st: Any, ow: Any) -> Any:
        raise SourceUnavailable("literature services down")

    state.extras["references.literature"] = broken
    with frozen_clock(datetime.now(UTC) + timedelta(days=5)):
        degraded = api.post(f"/api/workspaces/{ws_id}/papers/{pid}/cite-check", {})
    assert degraded.status_code == 200
    assert degraded.json()["retractions"] is None
    assert degraded.json()["retractions_error"]["code"] == "literature.source_unavailable"


@pytest.mark.parametrize("action", ["mark_submittable", "mark-submittable", "submittable", " mark_submittable"])
def test_mark_submittable_rechecks_first(
    api: Any, ws_id: str, ow: Any, lit: FakeLiteratureService, action: str
) -> None:
    """Every spelling PaperService.mark accepts (aliases, surrounding spaces) re-checks first."""
    entry = _old_entry(ow, ATTN, "lovelace2021attn")
    paper = ow.papers.create(title="T")
    (ow.workspace.root / paper.dir / "sections/introduction.tex").write_text(
        f"\\section{{Introduction}}\nAs shown [@{entry.citekey}].\n", encoding="utf-8"
    )
    response = api.post(f"/api/workspaces/{ws_id}/papers/{paper.id}/mark", {"action": action})
    assert response.status_code in (200, 409), response.text  # other gates (build …) may still fail
    if response.status_code == 409:
        failing = {g["gate"] for g in response.json()["error"]["details"]["failing"]}
        assert "retractions_unchecked" not in failing
    checked = [e for e in ow.workspace.events.read_all() if e.type == "reference.retractions_checked"]
    assert checked and checked[-1].data["checked"] == 1


def test_fetch_and_read_fulltext(
    api: Any, ws_id: str, lit: FakeLiteratureService, web: dict[str, httpx.Response], err: Any
) -> None:
    base = _base(ws_id)
    citekey = api.post(base, {"text": "arXiv:2401.00002"}).json()["entry"]["citekey"]
    err(api.get(f"{base}/{citekey}/fulltext"), 404, "references.fulltext_not_found")
    web[EPRINT] = httpx.Response(200, content=_eprint())
    fetched = api.post(f"{base}/{citekey}/fulltext", {})
    assert fetched.status_code == 200, fetched.text
    body = fetched.json()
    assert body["fulltext"]["origin"] == "arxiv_source" and body["entry"]["fulltext_available"] is True
    err(api.post(f"{base}/{citekey}/fulltext", {}), 409, "references.fulltext_exists")
    read = api.get(f"{base}/{citekey}/fulltext").json()
    assert read["origin"] == "arxiv_source" and "Sparse attention lets transformers" in read["text"]
    assert "hidden reviewer prompt" not in read["text"]
    assert api.post(f"{base}/{citekey}/fulltext", {"prefer": "weird"}).status_code == 422
    attn = api.post(base, {"text": "10.1000/attn"}).json()["entry"]["citekey"]
    err(api.post(f"{base}/{attn}/fulltext", {}), 404, "references.no_open_access")


def test_fetch_is_refused_offline_and_in_demo_mode(
    api: Any,
    ws_id: str,
    state: Any,
    web: dict[str, httpx.Response],
    err: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offline = FakeLiteratureService([PREPRINT], LiteratureSection(external_search="off"))
    state.extras["references.literature"] = lambda st, ow: offline
    base = _base(ws_id)
    citekey = api.post(base, {"text": "arXiv:2401.00002"}).json()["entry"]["citekey"]
    refused = err(api.post(f"{base}/{citekey}/fulltext", {}), 409, "references.offline")
    assert refused["details"]["reason"] == "external_search_off"

    from orange_server.jobs import runtime_select

    monkeypatch.setattr(runtime_select, "is_demo", lambda settings: True)
    state.extras["references.literature"] = lambda st, ow: FakeLiteratureService([PREPRINT])
    web[EPRINT] = httpx.Response(200, content=_eprint())
    refused = err(api.post(f"{base}/{citekey}/fulltext", {}), 409, "references.offline")
    assert refused["details"]["reason"] == "demo"


def test_fetch_of_a_retracted_work_is_refused(
    api: Any, ws_id: str, lit: FakeLiteratureService, web: dict[str, httpx.Response], err: Any
) -> None:
    base = _base(ws_id)
    gone = api.post(base, {"text": "10.1000/gone", "allow_unverified": True}).json()["entry"]
    assert gone["status"] == "retracted"
    refused = err(api.post(f"{base}/{gone['citekey']}/fulltext", {}), 409, "references.fulltext_retracted")
    assert refused["details"]["citekey"] == gone["citekey"]
