"""Gap A: adding known works with verification, the works points name, manual confirmation, removal."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from orange_core.literature import Library
from orange_core.literature.errors import InvalidIdentifier, LibraryEntryNotFound
from orange_core.literature.testing import FakeLiteratureService
from orange_core.points import PointService
from orange_core.points.service import PointNotFound
from orange_core.references.errors import (
    ReferenceAlreadyVerified,
    ReferenceInputInvalid,
    ReferenceNotVerified,
    ReferenceRetracted,
    ReferenceTitleRequired,
    TooManyReferences,
)
from orange_core.references.service import MAX_POINTS, ReferenceService
from orange_core.references.view import reference_json
from orange_core.workspace import Workspace

from .conftest import ATTENTION, PREPRINT, USER


def _events(workspace: Workspace, prefix: str = "reference.") -> list[str]:
    return [e.type for e in workspace.events.read_all() if e.type.startswith(prefix)]


async def test_add_by_doi_verifies_and_records_one_event(refs: ReferenceService, workspace: Workspace) -> None:
    out = await refs.add(text="https://doi.org/10.1000/ATTN", actor=USER)
    entry = out["entry"]
    assert out["created"] is True
    assert entry.citable and entry.verified and entry.key == "doi:10.1000/attn"
    assert out["verification"]["method"] == "doi" and out["verification"]["verified"] is True
    assert _events(workspace) == ["reference.added"]
    event = next(e for e in workspace.events.read_all() if e.type == "reference.added")
    assert event.subject == entry.citekey and event.data["origin"] == "identifier"
    assert workspace.state.references.added == 1
    assert Library.for_workspace(workspace).get(entry.citekey) is not None

    # the same work again (another spelling of the DOI): nothing new is written
    again = await refs.add(identifier="doi:10.1000/attn", actor=USER)
    assert again["created"] is False and again["entry"].citekey == entry.citekey
    assert again["verification"] is None
    assert _events(workspace) == ["reference.added"]


async def test_add_by_arxiv_and_by_title(refs: ReferenceService) -> None:
    by_id = await refs.add(text="arXiv:2401.00002", actor=USER)
    assert by_id["created"] and by_id["entry"].citable
    assert by_id["entry"].key == "arxiv:2401.00002"
    by_title = await refs.add(
        text="Attention over molecular graphs", authors=["Ada Lovelace"], year=2021, actor=USER
    )
    assert by_title["created"] and by_title["entry"].citable
    assert by_title["entry"].key == ATTENTION.key
    assert by_title["verification"]["method"] != "none"


async def test_unverifiable_work_is_not_added(refs: ReferenceService, workspace: Workspace) -> None:
    with pytest.raises(ReferenceNotVerified) as err:
        await refs.add(text="Attention over molecular graphs and proteins at scale", year=1999, actor=USER)
    details = err.value.details
    assert "issues" in details and isinstance(details["candidates"], list)
    assert refs.library.list() == []
    assert _events(workspace) == []
    with pytest.raises(ReferenceNotVerified):
        await refs.add(text="10.9999/unknown", actor=USER)
    assert refs.library.list() == []


async def test_unverified_entry_needs_manual_confirmation(refs: ReferenceService, workspace: Workspace) -> None:
    out = await refs.add(
        text="A handbook of numerical methods",
        authors=["Grace Hopper"],
        year=1987,
        allow_unverified=True,
        actor=USER,
    )
    entry = out["entry"]
    assert out["created"] is True and not entry.citable and not entry.verified
    assert entry.key is None  # no identifier: kept by title
    assert reference_json(entry)["status"] == "unverified"
    # the same title and year again is the same entry
    again = await refs.add(
        text="A handbook of numerical methods", year=1987, allow_unverified=True, actor=USER
    )
    assert again["entry"].citekey == entry.citekey and again["created"] is False

    with pytest.raises(ReferenceInputInvalid):
        refs.confirm(entry.citekey, note="   ", actor=USER)
    with pytest.raises(ReferenceInputInvalid):
        refs.confirm(entry.citekey, note="x" * 501, actor=USER)
    confirmed = refs.confirm(entry.citekey, note="Checked the library catalogue record.", actor=USER)
    assert confirmed.citable and confirmed.verified
    view = reference_json(confirmed)
    assert view["method"] == "manual" and view["note"] == "Checked the library catalogue record."
    state = workspace.state.references
    assert state.confirmed[entry.citekey]["note"] == "Checked the library catalogue record."
    with pytest.raises(ReferenceAlreadyVerified):
        refs.confirm(entry.citekey, note="again", actor=USER)
    assert _events(workspace) == ["reference.added", "reference.confirmed"]


async def test_unknown_identifier_is_kept_only_with_a_title(refs: ReferenceService) -> None:
    with pytest.raises(ReferenceTitleRequired):
        await refs.add(text="10.9999/cnki-paper", allow_unverified=True, actor=USER)
    out = await refs.add(
        identifier="10.9999/cnki-paper", title="A paper only CNKI knows", allow_unverified=True, actor=USER
    )
    assert out["entry"].key == "doi:10.9999/cnki-paper" and not out["entry"].citable


async def test_retracted_work_is_never_citable(refs: ReferenceService) -> None:
    with pytest.raises(ReferenceNotVerified) as err:
        await refs.add(text="10.1000/gone", actor=USER)
    assert "retracted" in err.value.details["issues"]
    kept = await refs.add(text="10.1000/gone", allow_unverified=True, actor=USER)
    entry = kept["entry"]
    assert entry.retracted is True and not entry.citable
    assert reference_json(entry)["status"] == "retracted"
    with pytest.raises(ReferenceRetracted):
        refs.confirm(entry.citekey, note="I am sure", actor=USER)


async def test_bad_input(refs: ReferenceService) -> None:
    with pytest.raises(ReferenceInputInvalid):
        await refs.add(text="   ", actor=USER)
    with pytest.raises(InvalidIdentifier):
        await refs.add(identifier="not an identifier", actor=USER)
    with pytest.raises(ReferenceInputInvalid):
        await refs.add(text="10.1000/attn", citekey="bad key!", actor=USER)
    with pytest.raises(ReferenceInputInvalid):
        refs.list("weird")


async def test_custom_citekey_and_filters(refs: ReferenceService) -> None:
    await refs.add(text="10.1000/attn", citekey="attn2021", actor=USER)
    await refs.add(text="Some technical report", year=2020, allow_unverified=True, actor=USER)
    await refs.add(text="10.1000/gone", allow_unverified=True, actor=USER)
    assert [e.citekey for e in refs.list("citable")] == ["attn2021"]
    assert len(refs.list("unverified")) == 1
    assert len(refs.list("retracted")) == 1
    assert refs.counts() == {"total": 3, "citable": 1, "unverified": 1, "retracted": 1, "fulltext": 0}


async def test_remove_deletes_only_the_files_orange_recorded(
    refs: ReferenceService, workspace: Workspace
) -> None:
    entry = (await refs.add(text="10.1000/attn", actor=USER))["entry"]
    parsed = workspace.paths.references_parsed
    parsed.mkdir(parents=True, exist_ok=True)
    mine = parsed / "attn-notes.md"
    mine.write_text("# my own notes\n", encoding="utf-8")
    recorded = parsed / f"{entry.citekey}.md"
    recorded.write_text("# fetched\n", encoding="utf-8")
    refs.library.set_fulltext(
        entry.citekey,
        {"origin": "oa_pdf", "parsed": recorded.relative_to(workspace.root).as_posix(), "pdf": "../../outside.pdf"},
    )
    outside = workspace.root.parent / "outside.pdf"
    outside.write_bytes(b"%PDF-1.4 not mine to delete")
    refs.remove(entry.citekey, actor=USER)
    assert refs.library.get(entry.citekey) is None
    assert not recorded.exists()
    assert mine.exists() and outside.exists()
    assert _events(workspace)[-1] == "reference.removed"
    with pytest.raises(LibraryEntryNotFound):
        refs.remove(entry.citekey, actor=USER)


async def test_from_points_adds_verified_works_only(refs: ReferenceService, workspace: Workspace) -> None:
    points = PointService(workspace)
    p1 = points.add_user_point(
        "Sparse attention for molecules",
        papers=["10.1000/attn", "arXiv:2401.00002", "10.9999/nobody-knows"],
    )
    p2 = points.add_user_point("Attention again", papers=["https://doi.org/10.1000/attn", "10.1000/gone"])
    out = await refs.add_from_points([p1.id, "2"], actor=USER)
    by_key = {row["key"]: row for row in out["items"]}
    assert by_key["doi:10.1000/attn"]["outcome"] == "added"
    assert by_key["doi:10.1000/attn"]["points"] == [p1.id, p2.id]
    assert by_key[PREPRINT.key]["outcome"] == "added"
    assert by_key["doi:10.9999/nobody-knows"]["outcome"] == "not_verified"
    assert by_key["doi:10.1000/gone"]["outcome"] == "not_verified"
    assert "retracted" in by_key["doi:10.1000/gone"]["issues"]
    assert {e.key for e in refs.library.list()} == {"doi:10.1000/attn", PREPRINT.key}
    added = [e for e in workspace.events.read_all() if e.type == "reference.added"]
    assert len(added) == 2 and all(e.data["origin"] == "point" for e in added)

    again = await refs.add_from_points([p1.id], keys=["doi:10.1000/ATTN"], actor=USER)
    assert [(r["key"], r["outcome"]) for r in again["items"]] == [("doi:10.1000/attn", "already")]
    assert len([e for e in workspace.events.read_all() if e.type == "reference.added"]) == 2

    with pytest.raises(PointNotFound):
        await refs.add_from_points(["P0999"], actor=USER)
    with pytest.raises(TooManyReferences):
        await refs.add_from_points([f"P{i:04d}" for i in range(1, MAX_POINTS + 2)], actor=USER)
    with pytest.raises(ReferenceInputInvalid):
        await refs.add_from_points([], actor=USER)
    with pytest.raises(InvalidIdentifier):
        await refs.add_from_points([p1.id], keys=["nonsense"], actor=USER)


async def test_from_points_reports_service_errors(
    make_refs: Callable[..., ReferenceService], workspace: Workspace
) -> None:
    from orange_core.literature.errors import SourceUnavailable

    down = SourceUnavailable("down")
    failing = FakeLiteratureService([ATTENTION], failures={name: down for name in ("openalex", "crossref", "arxiv", "dblp")})
    refs = make_refs(failing)
    point = PointService(workspace).add_user_point("Attention", papers=["10.1000/attn"])
    out = await refs.add_from_points([point.id], actor=USER)
    assert [r["outcome"] for r in out["items"]] in (["error"], ["not_verified"])
    assert refs.library.list() == []


def test_reads_need_no_literature_service(workspace: Workspace) -> None:
    refs = ReferenceService(workspace)
    assert refs.list() == [] and refs.counts()["total"] == 0
    with pytest.raises(RuntimeError):
        _ = refs.literature
