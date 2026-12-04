"""Gap B: the retraction status of library entries is re-checked (freshness rules, stored answers,
the ``retractions_unchecked`` submittable gate, events and snapshots)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from orange_core.clock import frozen_clock
from orange_core.literature import Library, Work, WorkIds
from orange_core.literature.errors import SourceUnavailable
from orange_core.literature.model import Author
from orange_core.literature.service import (
    IssueCode,
    VerificationIssue,
    VerificationMethod,
    VerificationRecord,
)
from orange_core.literature.testing import FakeLiteratureService
from orange_core.papers import PaperService
from orange_core.papers.cite import check_citations
from orange_core.references.retractions import (
    GATE_MAX_AGE,
    RECHECK_AFTER,
    needs_retraction_check,
    retraction_checked_at,
    retraction_fresh,
)
from orange_core.references.service import ReferenceService
from orange_core.references.view import reference_json
from orange_core.snapshots import snapshot_reason
from orange_core.workspace import Workspace

from .conftest import ATTENTION, USER, work

T0 = datetime(2026, 11, 2, 9, tzinfo=UTC)


def _checked_events(workspace: Workspace) -> list:
    return [e for e in workspace.events.read_all() if e.type == "reference.retractions_checked"]


def _retract(lit: FakeLiteratureService, doi: str, value: bool | None = True) -> None:
    idx = next(i for i, w in enumerate(lit.works) if w.ids.doi == doi)
    lit.works[idx] = lit.works[idx].model_copy(update={"retracted": value})


def _paper_citing(workspace: Workspace, *citekeys: str) -> tuple[PaperService, str]:
    svc = PaperService(workspace)
    paper = svc.create(title="T")
    cites = " and ".join(f"[@{k}]" for k in citekeys)
    (workspace.root / paper.dir / "sections/introduction.tex").write_text(
        f"\\section{{Introduction}}\nAs shown {cites}.\n", encoding="utf-8"
    )
    return svc, paper.id


def _gate(svc: PaperService, pid: str, name: str = "retractions_unchecked") -> dict | None:
    return next((g for g in svc.gates(pid) if g["gate"] == name), None)


async def test_fresh_entries_are_skipped_until_forced(refs: ReferenceService, workspace: Workspace) -> None:
    with frozen_clock(T0) as clock:
        entry = (await refs.add(text="10.1000/attn", actor=USER))["entry"]
        # an entry without a re-check counts from its verification (the verification checked it)
        assert entry.retraction is None and retraction_checked_at(entry) == T0
        assert needs_retraction_check(entry) and retraction_fresh(entry)

        report = await refs.recheck_retractions(actor=USER)
        assert report.skipped_fresh == [entry.citekey] and report.checked == []
        assert _checked_events(workspace) == []  # nothing was checked: nothing recorded

        forced = await refs.recheck_retractions(older_than=None, actor=USER)
        assert forced.checked == [entry.citekey] and forced.retracted == [] and forced.errors == []
        assert len(_checked_events(workspace)) == 1

        clock.advance(RECHECK_AFTER + timedelta(hours=1))
        later = await refs.recheck_retractions([entry.citekey, entry.citekey], actor=USER)
        assert later.checked == [entry.citekey]
        stored = refs.get(entry.citekey)
        assert stored.retraction is not None and stored.retraction["status"] == "not_retracted"
        assert retraction_checked_at(stored) == T0 + RECHECK_AFTER + timedelta(hours=1)
        assert stored.citable and stored.revision > entry.revision
        view = reference_json(stored)
        assert view["retraction_fresh"] is True and view["retraction"]["status"] == "not_retracted"
        # a re-check that changed nothing is not worth a git snapshot
        assert snapshot_reason(_checked_events(workspace)) is None


async def test_a_newly_retracted_work_is_caught_before_submission(
    refs: ReferenceService, lit: FakeLiteratureService, workspace: Workspace
) -> None:
    with frozen_clock(T0) as clock:
        entry = (await refs.add(text="10.1000/attn", actor=USER))["entry"]
        svc, pid = _paper_citing(workspace, entry.citekey)
        assert svc.cited_keys(pid) == [entry.citekey]
        assert _gate(svc, pid) is None  # checked when it was verified

        clock.advance(GATE_MAX_AGE + timedelta(hours=1))
        stale = _gate(svc, pid)
        assert stale is not None and stale["count"] == 1 and stale["items"] == [entry.citekey]

        _retract(lit, "10.1000/attn")  # retracted after it entered the library
        report = await refs.recheck_retractions(svc.cited_keys(pid), actor=USER)
        assert report.newly_retracted == [entry.citekey] and report.retracted == [entry.citekey]

        stored = refs.get(entry.citekey)
        assert stored.retracted is True and not stored.verified and not stored.citable
        assert stored.verification is not None
        assert IssueCode.RETRACTED in [i.code for i in stored.verification.issues]
        assert reference_json(stored)["status"] == "retracted"
        cite = check_citations([("s.tex", f"[@{entry.citekey}]")], refs.library.list())
        assert [f.code for f in cite.findings] == ["retracted_citekey"]
        gates = {g["gate"] for g in svc.gates(pid)}
        assert "citations" in gates and "retractions_unchecked" not in gates  # not citable any more

        event = _checked_events(workspace)[-1]
        assert event.data["newly_retracted"] == [entry.citekey] and event.data["checked"] == 1
        reason = snapshot_reason([event])
        assert reason is not None and "retraction" in reason
        assert workspace.state.references.last_retraction_check["newly_retracted"] == [entry.citekey]

        # withdrawn retraction notices happen too: the entry is reported, not silently changed back
        _retract(lit, "10.1000/attn", None)
        again = await refs.recheck_retractions(older_than=None, actor=USER)
        assert again.unretracted == [entry.citekey]
        assert refs.get(entry.citekey).retracted is False


async def test_a_failed_check_keeps_the_stored_status_and_freshness(
    refs: ReferenceService, make_refs: Callable[..., ReferenceService], workspace: Workspace
) -> None:
    with frozen_clock(T0) as clock:
        entry = (await refs.add(text="10.1000/attn", actor=USER))["entry"]
        clock.advance(timedelta(days=3))
        down = SourceUnavailable("down")
        failing = make_refs(FakeLiteratureService([ATTENTION], failures={"crossref": down, "openalex": down}))
        report = await failing.recheck_retractions(actor=USER)
        assert report.checked == [entry.citekey]
        assert report.errors == [{"citekey": entry.citekey, "code": down.code}]
        stored = failing.get(entry.citekey)
        assert stored.citable and stored.verified and stored.retracted is entry.retracted
        assert stored.retraction is not None and stored.retraction["error"] == down.code
        assert "checked_at" not in stored.retraction
        assert retraction_checked_at(stored) == T0  # still the verification's check
        assert retraction_fresh(stored)
        clock.advance(GATE_MAX_AGE)
        assert not retraction_fresh(failing.get(entry.citekey))
        # the next successful check clears the error
        ok = await refs.recheck_retractions(actor=USER)
        assert ok.errors == [] and refs.get(entry.citekey).retraction["error"] is None
        assert retraction_fresh(refs.get(entry.citekey))


async def test_no_retraction_data_is_a_warning(refs: ReferenceService, workspace: Workspace) -> None:
    lib = Library.for_workspace(workspace)
    entry = lib.add(
        work("A dataset paper registered elsewhere", doi="10.5555/elsewhere"),
        verification=VerificationRecord(
            verified=True,
            exists=True,
            method=VerificationMethod.DOI,
            work_key="doi:10.5555/elsewhere",
            checked_at=datetime(2020, 1, 1, tzinfo=UTC),
        ),
    )
    report = await refs.recheck_retractions(actor=USER)
    assert report.checked == [entry.citekey] and report.unknown == [entry.citekey]
    stored = refs.get(entry.citekey)
    assert stored.retraction["status"] == "unknown" and stored.citable
    issue = next(i for i in stored.verification.issues if i.code is IssueCode.RETRACTION_UNCHECKED)
    assert issue.blocking is False and issue.details["reason"] == "unknown"
    assert retraction_fresh(stored)


async def test_an_entry_blocked_by_a_failed_check_becomes_citable(
    refs: ReferenceService, workspace: Workspace
) -> None:
    lib = Library.for_workspace(workspace)
    entry = lib.add(
        ATTENTION,
        verification=VerificationRecord(
            verified=False,
            exists=True,
            method=VerificationMethod.DOI,
            work_key=ATTENTION.key,
            issues=[
                VerificationIssue(
                    code=IssueCode.RETRACTION_UNCHECKED,
                    details={"reason": "error", "code": "literature.source_unavailable"},
                )
            ],
        ),
    )
    assert not entry.citable and retraction_checked_at(entry) is None and not retraction_fresh(entry)
    report = await refs.recheck_retractions(actor=USER)  # never checked: not skipped as fresh
    assert report.checked == [entry.citekey]
    stored = refs.get(entry.citekey)
    assert stored.verified and stored.citable
    assert [i.code for i in stored.verification.issues] == []


async def test_a_manual_confirmation_is_kept_but_a_retraction_still_blocks(
    refs: ReferenceService, lit: FakeLiteratureService, workspace: Workspace
) -> None:
    lit.add(work("A conference talk only the user knows", doi="10.1000/talk", retracted=True))
    lib = Library.for_workspace(workspace)
    entry = lib.add(
        Work(
            ids=WorkIds(doi="10.1000/talk"),
            title="A conference talk only the user knows",
            authors=[Author(family="Noether", given="Emmy")],
            year=2022,
        )
    )
    confirmed = refs.confirm(entry.citekey, note="Read the proceedings.", actor=USER)
    assert confirmed.citable and retraction_checked_at(confirmed) is None  # no check was made
    report = await refs.recheck_retractions(actor=USER)
    assert report.newly_retracted == [entry.citekey]
    stored = refs.get(entry.citekey)
    assert stored.verified and stored.verification.method is VerificationMethod.MANUAL
    assert stored.retracted is True and not stored.citable


async def test_entries_that_cannot_be_checked(refs: ReferenceService, workspace: Workspace) -> None:
    preprint = (await refs.add(text="arXiv:2401.00002", actor=USER))["entry"]
    arxiv_doi = Library.for_workspace(workspace).add(
        work("A preprint with an arXiv DOI", doi="10.48550/arXiv.2402.00001")
    )
    assert not needs_retraction_check(preprint) and retraction_fresh(preprint)
    report = await refs.recheck_retractions([preprint.citekey, arxiv_doi.citekey, "nobody2020"], actor=USER)
    assert report.no_doi == [preprint.citekey, arxiv_doi.citekey]
    assert report.missing == ["nobody2020"] and report.checked == []
    assert _checked_events(workspace) == []
    # papers citing only such works never wait for a retraction check
    with frozen_clock(T0 + timedelta(days=365)):
        svc, pid = _paper_citing(workspace, preprint.citekey)
        assert _gate(svc, pid) is None


async def test_offline_mode_uses_cached_answers_only(make_refs: Callable[..., ReferenceService]) -> None:
    from orange_core.config import LiteratureSection

    offline = FakeLiteratureService([ATTENTION], LiteratureSection(external_search="off"))
    refs = make_refs(offline)
    report = await refs.recheck_retractions(actor=USER)
    assert report.offline is True and report.checked == []


async def test_a_forced_recheck_asks_again_and_stores_the_answer_time(
    refs: ReferenceService, lit: FakeLiteratureService
) -> None:
    from orange_core.literature.sources.crossref import RETRACTION_MAX_AGE

    with frozen_clock(T0) as clock:
        entry = (await refs.add(text="10.1000/attn", actor=USER))["entry"]
        lit.retraction_checks.clear()
        clock.advance(RECHECK_AFTER + timedelta(hours=1))
        await refs.recheck_retractions(actor=USER)
        assert lit.retraction_checks == [("10.1000/attn", RETRACTION_MAX_AGE)]
        # a forced re-check uses no cached answer; checked_at is when the answer was given
        answered = T0 + timedelta(hours=20)
        lit.retraction_fetched_at = answered
        await refs.recheck_retractions(older_than=None, actor=USER)
        assert lit.retraction_checks[-1] == ("10.1000/attn", timedelta(0))
        assert retraction_checked_at(refs.get(entry.citekey)) == answered
        # never later than now
        lit.retraction_fetched_at = clock() + timedelta(days=3)
        await refs.recheck_retractions(older_than=None, actor=USER)
        assert retraction_checked_at(refs.get(entry.citekey)) == clock()
