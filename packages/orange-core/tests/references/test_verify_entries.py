from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import respx
from orange_core.config import LiteratureSection
from orange_core.literature import Library, Work, WorkIds
from orange_core.literature.errors import LibraryConflict, OfflineCacheMiss, SourceUnavailable
from orange_core.literature.model import Author, WorkType
from orange_core.literature.service import LiteratureService
from orange_core.literature.testing import FakeLiteratureService, make_test_http
from orange_core.references.errors import TooManyReferences
from orange_core.references.service import MAX_VERIFY, ReferenceService
from orange_core.references.view import reference_json
from orange_core.workspace import Workspace

from .conftest import USER, work


async def test_verify_entries_all_outcomes_and_keep_extra(workspace: Workspace) -> None:
    good = work(
        "Constructed sample verified work",
        doi="10.5555/ver-good",
        year=2024,
        family="Example",
        sources=("crossref", "openalex"),
    )
    thesis_work = Work(
        ids=WorkIds(doi="10.5555/ver-thesis"),
        title="Constructed sample thesis",
        authors=[Author(family="Example", given="Ada")],
        year=2023,
        type=WorkType.OTHER,
        sources_seen=["crossref"],
    )
    dup_work = work(
        "Constructed sample already in library",
        doi="10.5555/ver-dup",
        year=2022,
        family="Example",
        sources=("crossref",),
    )
    retracted_work = work(
        "Constructed sample retracted work",
        doi="10.5555/ver-ret",
        year=2021,
        retracted=True,
        family="Example",
        sources=("crossref",),
    )
    oa_work = Work(
        ids=WorkIds(doi="10.5555/ver-oa", openalex="W99990001"),
        title="Constructed sample OpenAlex only",
        authors=[Author(family="Example", given="Ada")],
        year=2024,
        venue="Journal of Tests",
        sources_seen=["openalex", "crossref"],
    )

    lit = FakeLiteratureService([good, thesis_work, dup_work, retracted_work, oa_work])
    svc = ReferenceService(workspace, lit)

    # Pre-existing verified entry and retracted entry
    existing_dup = (await svc.add(text="10.5555/ver-dup", actor=USER))["entry"]
    existing_ret = (await svc.add(text="10.5555/ver-ret", allow_unverified=True, actor=USER))["entry"]

    # Import unverified entries with extra bibliographic fields (volume/issue/pages/language/school/et_al)
    ris = (
        b"TY  - JOUR\n"
        b"TI  - Constructed sample verified work\n"
        b"AU  - Ada Example, et al.\n"
        b"T2  - Constructed Journal\n"
        b"PY  - 2024\n"
        b"VL  - 15\n"
        b"IS  - 4\n"
        b"SP  - 100\n"
        b"EP  - 112\n"
        b"LA  - en\n"
        b"DO  - 10.5555/ver-good\n"
        b"ER  -\n"
        b"TY  - THES\n"
        b"TI  - Constructed sample thesis\n"
        b"AU  - Ada Example\n"
        b"PB  - Constructed University\n"
        b"M3  - Master's thesis\n"
        b"PY  - 2023\n"
        b"LA  - en\n"
        b"DO  - 10.5555/ver-thesis\n"
        b"ER  -\n"
        # Entry without DOI whose title resolves to existing_dup -> duplicate
        b"TY  - JOUR\n"
        b"TI  - Constructed sample already in library\n"
        b"AU  - Ada Example\n"
        b"PY  - 2022\n"
        b"ER  -\n"
        # Unknown work -> not_verified
        b"TY  - JOUR\n"
        b"TI  - Constructed sample unknown nowhere\n"
        b"AU  - Ada Example\n"
        b"PY  - 2020\n"
        b"ER  -\n"
        # OpenAlex-only entry via URL
        b"TY  - JOUR\n"
        b"TI  - Constructed sample OpenAlex only\n"
        b"AU  - Ada Example\n"
        b"PY  - 2024\n"
        b"UR  - https://openalex.org/W99990001\n"
        b"ER  -\n"
    )
    # Note: item 3 matches existing_dup by title during import, so use a slightly different year (2021)
    # to test runtime duplicate detection during verification!
    ris2 = ris.replace(b"PY  - 2022", b"PY  - 2021")
    prev2 = svc.import_preview(ris2)
    imp = svc.import_entries(ris2, sha256=prev2["sha256"], entries=None, actor=USER)
    assert imp["added"] == 5
    ck_good, ck_thesis, ck_dup, ck_unk, ck_oa = [i["citekey"] for i in imp["items"]]

    result = await svc.verify_entries(
        ["no_such_key", existing_dup.citekey, existing_ret.citekey, ck_good, ck_thesis, ck_dup, ck_unk, ck_oa, ck_good],
        actor=USER,
    )
    assert result["offline"] is False
    by_key = {row["citekey"]: row for row in result["items"]}
    # Deduplicated in order
    assert len(result["items"]) == 8
    assert by_key["no_such_key"]["outcome"] == "missing"
    assert by_key[existing_dup.citekey]["outcome"] == "already"
    assert by_key[existing_ret.citekey]["outcome"] == "retracted"
    assert by_key[ck_good]["outcome"] == "verified"
    assert by_key[ck_thesis]["outcome"] == "verified"
    assert by_key[ck_dup] == {"citekey": ck_dup, "outcome": "duplicate", "duplicate_of": existing_dup.citekey}
    assert by_key[ck_unk]["outcome"] == "not_verified"
    assert "not_found" in by_key[ck_unk]["issues"]
    assert by_key[ck_oa]["outcome"] == "verified"

    # volume, issue, pages, language survive verified; et_al removed because work.authors is non-empty
    lib = Library.for_workspace(workspace)
    v_good = reference_json(lib.require(ck_good))
    assert v_good["verified"] is True
    assert v_good["volume"] == "15"
    assert v_good["issue"] == "4"
    assert v_good["pages"] == "100-112"
    assert v_good["language"] == "en"
    assert v_good["authors_incomplete"] is False

    # thesis type and school survive when Work.type is OTHER
    e_thesis = lib.require(ck_thesis)
    assert e_thesis.csl["type"] == "thesis"
    assert e_thesis.csl["publisher"] == "Constructed University"

    # duplicate entry was NOT merged / modified
    assert lib.require(ck_dup).verified is False

    # One reference.verified event recorded
    events = [e for e in workspace.events.read_all() if e.type == "reference.verified"]
    assert len(events) == 1
    assert set(events[0].data["verified"]) == {ck_good, ck_thesis, ck_oa}
    assert events[0].data["not_verified"] == [ck_unk]
    assert events[0].data["not_checked"] == 0
    assert workspace.state.references.last_verification is not None


async def test_verify_not_checked_stores_nothing_and_offline_sends_nothing(
    workspace: Workspace, tmp_path: Path
) -> None:
    ris = (
        b"TY  - JOUR\n"
        b"TI  - Constructed sample offline check\n"
        b"AU  - Ada Example\n"
        b"PY  - 2024\n"
        b"DO  - 10.5555/offline-01\n"
        b"ER  -\n"
    )
    importer = ReferenceService(workspace)
    imp = importer.import_entries(ris, sha256=importer.import_preview(ris)["sha256"], entries=None, actor=USER)
    ck = imp["items"][0]["citekey"]
    lib = Library.for_workspace(workspace)
    before_bytes = lib.path.read_bytes()

    # Real LiteratureService with external_search = "off": ZERO HTTP requests made
    http = make_test_http(tmp_path)
    lit_off = LiteratureService(http, LiteratureSection(external_search="off"))
    svc_off = ReferenceService(workspace, lit_off)
    with respx.mock(assert_all_called=False) as router:
        res = await svc_off.verify_entries([ck], actor=USER)
        assert len(router.calls) == 0
    assert res["offline"] is True
    assert res["items"][0]["outcome"] == "not_checked"
    assert "offline" in res["items"][0]["issues"]
    # Nothing stored, no event
    assert lib.path.read_bytes() == before_bytes
    assert [e for e in workspace.events.read_all() if e.type == "reference.verified"] == []

    # Source error on DOI lookup -> not_checked, nothing stored
    down = SourceUnavailable("down")
    lit_err = FakeLiteratureService([], failures={"crossref": down, "openalex": down})
    svc_err = ReferenceService(workspace, lit_err)
    res_err = await svc_err.verify_entries([ck], actor=USER)
    assert res_err["items"][0]["outcome"] == "not_checked"
    assert "source_error" in res_err["items"][0]["issues"]
    assert lib.path.read_bytes() == before_bytes


async def test_verify_error_continues_loop_and_max_limit(workspace: Workspace, monkeypatch: Any) -> None:
    ris = (
        b"TY  - JOUR\nTI  - Constructed sample one\nAU  - Ada Example\nPY  - 2024\nDO  - 10.5555/e1\nER  -\n"
        b"TY  - JOUR\nTI  - Constructed sample two\nAU  - Ada Example\nPY  - 2024\nDO  - 10.5555/e2\nER  -\n"
    )
    w1 = work("Constructed sample one", doi="10.5555/e1", year=2024, family="Example", sources=("crossref",))
    w2 = work("Constructed sample two", doi="10.5555/e2", year=2024, family="Example", sources=("crossref",))
    svc = ReferenceService(workspace, FakeLiteratureService([w1, w2]))
    imp = svc.import_entries(ris, sha256=svc.import_preview(ris)["sha256"], entries=None, actor=USER)
    ck1, ck2 = [i["citekey"] for i in imp["items"]]

    # Too many citekeys refused
    with pytest.raises(TooManyReferences) as exc:
        await svc.verify_entries([f"k{i}" for i in range(MAX_VERIFY + 1)], actor=USER)
    assert exc.value.details["limit"] == MAX_VERIFY

    # Simulate LibraryConflict on ck1 -> error outcome, loop continues to ck2
    real_update = svc.library.update

    def flaky_update(citekey: str, *args: Any, **kwargs: Any) -> Any:
        if citekey == ck1:
            raise LibraryConflict("concurrent edit", details={"citekey": ck1})
        return real_update(citekey, *args, **kwargs)

    monkeypatch.setattr(svc.library, "update", flaky_update)
    res = await svc.verify_entries([ck1, ck2], actor=USER)
    assert res["items"][0] == {"citekey": ck1, "outcome": "error", "error": "literature.library_conflict"}
    assert res["items"][1]["outcome"] == "verified"

    # Also check OfflineCacheMiss on OpenAlex-only entry
    oa_ris = b"TY  - JOUR\nTI  - Constructed OA\nUR  - https://openalex.org/W111\nER  -\n"
    imp_oa = svc.import_entries(oa_ris, sha256=svc.import_preview(oa_ris)["sha256"], entries=None, actor=USER)
    ck_oa = imp_oa["items"][0]["citekey"]
    lit_oa_off = FakeLiteratureService([], failures={"openalex": OfflineCacheMiss("offline")})
    res_oa = await ReferenceService(workspace, lit_oa_off).verify_entries([ck_oa], actor=USER)
    assert res_oa["items"][0]["outcome"] == "not_checked"
