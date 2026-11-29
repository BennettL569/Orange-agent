"""Generated files never go through a link (``docs/dev/WRITING.md`` part 1 §1, ``papers/files.py``): the
files of a review round (``reviews/round-<N>/``), the reports of the writing and review jobs
(``reports/<job>.md``), the AI-use ledger, figure provenance, the files of an external review; the
review rounds are never read through a link; a job whose generated files would go through one is refused
before it exists; the build refuses a linked section as the writing job does; generated files stay
``fsync``-ed."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any

import pytest
from orange_core.explore.testing import AutoAnswerJobContext
from orange_core.papers import PaperService
from orange_core.papers import review as rv
from orange_core.papers.errors import PaperFileLink, ReviewNotFound
from orange_core.papers.review_schemas import ReviewParams, ReviewRound
from orange_core.workspace import Workspace

from .test_review_job import _review_job, _reviewable, _services, _written, needs_tex
from .test_writing_job import _job, _setup, _spy_services

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symbolic links")


def _root(ws: Workspace, pid: str) -> Path:
    """The paper folder as the jobs and the service see it (its real path)."""
    papers = PaperService(ws)
    return papers.paper_dir(papers.get(pid))


def _elsewhere(ws: Workspace, name: str = "elsewhere") -> Path:
    path = ws.root.parent / name
    path.mkdir()
    return path


def _round(pid: str, number: int = 1) -> ReviewRound:
    return ReviewRound(paper_id=pid, round=number, job_id="J0001", created_at="2026-11-29T00:00:00+00:00")


def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))


# --- the review job's files ---------------------------------------------------------------------------


@pytest.mark.parametrize("linked", ["reviews", "round", "reviews_inside"])
async def test_the_files_of_a_review_round_never_go_through_a_linked_folder(
    workspace: Workspace, tmp_path: Path, linked: str
) -> None:
    """``reviews/`` or ``round-1/`` linked to a folder outside the workspace — or ``reviews/`` linked to
    another folder of the paper (``reviews/`` is a folder Orange makes) —: the round files, the partial
    revision record and the response are refused (``papers.file_link``) and nothing is written there."""
    from orange_core.papers.reviewing import _r_partial_put, _r_write_response, write_round_files

    services, pid, st, job_id = _reviewable(workspace, tmp_path)
    root = _root(workspace, pid)
    if linked == "reviews_inside":
        target = root / "notes"
        target.mkdir()
        os.symlink("notes", root / "reviews", target_is_directory=True)
    else:
        target = _elsewhere(workspace)
        if linked == "reviews":
            os.symlink(target, root / "reviews", target_is_directory=True)
        else:
            (root / "reviews").mkdir()
            os.symlink(target, root / "reviews" / "round-1", target_is_directory=True)
    visible = {"numbered": "L1| The visible text.", "report": {}}
    with pytest.raises(PaperFileLink) as info:
        write_round_files(rv.round_dir(root, 1), _round(pid), visible, "en", root=root, paper=pid)
    assert info.value.code == "papers.file_link" and info.value.details["reason"] == "link"
    assert info.value.details["file"] == ("reviews/round-1" if linked == "round" else "reviews")
    with pytest.raises(PaperFileLink):
        _r_partial_put(root, job_id, 1, {"section": "introduction", "status": "kept", "responses": []})
    with pytest.raises(PaperFileLink):
        _r_write_response(services, st, job_id, 1, [], [])
    assert _files(target) == []


@needs_tex
async def test_a_review_job_never_writes_its_round_through_a_link_planted_while_it_runs(
    workspace: Workspace, tmp_path: Path
) -> None:
    """``reviews/`` becomes a link to a folder outside the workspace while the reviewers work: the step that
    records the round refuses it, the job fails with ``papers.file_link`` and nothing is written there."""
    services0, pid = await _written(workspace, tmp_path)
    root = _root(workspace, pid)
    outside = _elsewhere(workspace)

    class _Plant:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        async def run(self, call: Any) -> Any:
            if call.role == "methods_reviewer" and not (root / "reviews").is_symlink():
                shutil.rmtree(root / "reviews", ignore_errors=True)
                os.symlink(outside, root / "reviews", target_is_directory=True)
            return await self.inner.run(call)

        def describe(self) -> dict[str, Any]:
            return self.inner.describe()

    from orange_core.papers.reviewing import review_pipeline

    services = _services(workspace, _Plant(services0.runtime))
    params = _review_job(services, pid, rounds=1)
    result = await review_pipeline(AutoAnswerJobContext(services, params.job_id), services, params)
    assert result.outcome == "failed" and result.reason == "papers.file_link", result
    assert _files(outside) == []
    assert rv.list_rounds(root) == []  # a linked reviews/ has no rounds


# --- the reports of the writing and review jobs ------------------------------------------------------


@pytest.mark.parametrize("linked", ["outside", "inside", "file"])
async def test_a_job_report_never_goes_through_a_link(
    workspace: Workspace, tmp_path: Path, linked: str
) -> None:
    """``reports/`` linked outside the workspace or to another folder of the paper, or the report file
    itself a link: the writing and the review job's report writers refuse it (``papers.file_link``), write
    nothing through it and record no ``report.generated``."""
    from orange_core.papers.reviewing import report_stopped_review_job
    from orange_core.papers.writing import _w_report

    services, pid, st, review_job = _reviewable(workspace, tmp_path)
    write_job = "J0099"  # (one writing or review job per paper: the writer is called as its step calls it)
    payload = {"outcome": "done", "reason": None, "finished_at": "2026-11-29T00:00:00+00:00", "outline_rounds": 1,
               "outline_counts": {}, "sections": [], "proposals": []}  # fmt: skip
    root = _root(workspace, pid)
    victim = workspace.root.parent / "victim.md"
    victim.write_text("precious\n", encoding="utf-8")
    if linked == "file":
        target = root / "reports"
        target.mkdir()
        for job in (write_job, review_job):
            os.symlink(victim, target / f"{job}.md")
    else:
        target = root / "notes" if linked == "inside" else _elsewhere(workspace)
        target.mkdir(exist_ok=True)
        os.symlink(target, root / "reports", target_is_directory=True)
    for call in (
        lambda: _w_report(services, st, write_job, payload, f"{write_job}:a0:write:report"),
        lambda: report_stopped_review_job(services, review_job),
    ):
        with pytest.raises(PaperFileLink) as info:
            call()
        assert info.value.code == "papers.file_link"
    assert victim.read_text(encoding="utf-8") == "precious\n"
    if linked != "file":
        assert _files(target) == []
    else:
        assert all((target / f"{job}.md").is_symlink() for job in (write_job, review_job))
    assert not [e for e in workspace.events.iter_events() if e.type == "report.generated"]


@needs_tex
async def test_a_writing_job_never_writes_its_report_through_a_link_planted_while_it_runs(
    workspace: Workspace, tmp_path: Path
) -> None:
    """``reports/`` becomes a link to a folder outside the workspace after the job started (at the outline
    answer): the report step refuses it, the job fails with ``papers.file_link``, nothing is written there."""
    from orange_core.papers.writing import write_pipeline

    services, pid = _setup(workspace, tmp_path)
    root = _root(workspace, pid)
    outside = _elsewhere(workspace)

    def answer(q: Any) -> tuple[str, int]:
        if not (root / "reports").is_symlink():
            os.symlink(outside, root / "reports", target_is_directory=True)
        return q.options[0], 0

    params = _job(services, pid)
    result = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=answer), services, params
    )
    assert result.outcome == "failed" and result.reason == "papers.file_link", result
    assert _files(outside) == []
    assert not [e for e in workspace.events.iter_events() if e.type == "report.generated"]


def test_the_report_of_a_stopped_writing_job_never_reads_a_linked_section(
    workspace: Workspace, tmp_path: Path
) -> None:
    """The report the server writes for a writing job it stopped counts the to-do markers of the sections the
    job wrote: a section file that became a link is not read (no count of another file's markers)."""
    from orange_core.events import Actor
    from orange_core.papers.writing import report_stopped_write_job

    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    svc = PaperService(workspace)
    svc.propose_outline(pid, "# Outline\n- one\n", actor=Actor.agent("outliner"))
    svc.mark(pid, "confirm_outline")
    svc.write_section(pid, "introduction", "\\section{Introduction}\nText \\todo{cite}.\n",
                      actor=Actor.agent("section_writer"), job_id=params.job_id)  # fmt: skip
    intro = _root(workspace, pid) / "sections" / "introduction.tex"
    victim = workspace.root.parent / "other.tex"
    victim.write_text("\\todo{a} \\todo{b} \\todo{c}\n", encoding="utf-8")
    intro.unlink()
    os.symlink(victim, intro)
    rel = report_stopped_write_job(services, params.job_id)
    report = (workspace.root / (rel or "")).read_text(encoding="utf-8")
    assert "introduction" in report.lower() and " to resolve)" not in report, (
        report
    )  # no count of other markers


# --- jobs refused before they exist --------------------------------------------------------------------


@pytest.mark.parametrize("linked", ["reports", "ai-use.jsonl"])
async def test_a_writing_job_whose_generated_files_are_links_is_refused_before_anything_is_asked(
    workspace: Workspace, tmp_path: Path, linked: str
) -> None:
    from orange_core.papers.writing import write_pipeline

    _, pid = _setup(workspace, tmp_path)
    services, runtime = _spy_services(workspace)
    root = _root(workspace, pid)
    outside = _elsewhere(workspace)
    if linked == "reports":
        os.symlink(outside, root / "reports", target_is_directory=True)
    else:
        os.symlink(outside / "ledger.jsonl", root / "ai-use.jsonl")
    with pytest.raises(PaperFileLink) as info:  # the server's check before the job exists
        PaperService(workspace).check_writable(pid)
    assert info.value.details["file"] == linked
    params = _job(services, pid)
    result = await write_pipeline(AutoAnswerJobContext(services, params.job_id), services, params)
    assert result.outcome == "failed" and result.reason == "papers.file_link", result
    assert runtime.calls == [] and _files(outside) == []


@pytest.mark.parametrize("linked", ["reviews", "reports", "ai-use.jsonl"])
async def test_a_review_job_whose_generated_files_are_links_is_refused_before_anything_is_asked(
    workspace: Workspace, tmp_path: Path, linked: str
) -> None:
    from orange_core.papers.reviewing import review_pipeline

    _, pid, _st, job_id = _reviewable(workspace, tmp_path)
    services, runtime = _spy_services(workspace)
    root = _root(workspace, pid)
    outside = _elsewhere(workspace)
    if linked == "ai-use.jsonl":
        os.symlink(outside / "ledger.jsonl", root / "ai-use.jsonl")
    else:
        os.symlink(outside, root / linked, target_is_directory=True)
    with pytest.raises(PaperFileLink) as info:
        PaperService(workspace).check_reviewable(pid)
    assert info.value.details["file"] == linked
    params = ReviewParams(job_id=job_id, paper_id=pid)
    result = await review_pipeline(AutoAnswerJobContext(services, job_id), services, params)
    assert result.outcome == "failed" and result.reason == "papers.file_link", result
    assert runtime.calls == [] and _files(outside) == []


# --- reads of the review rounds ------------------------------------------------------------------------


async def test_review_rounds_are_never_read_through_a_link(workspace: Workspace, tmp_path: Path) -> None:
    """A ``reviews/`` linked to a folder outside the paper (a round of another paper, a crafted one) has no
    rounds for the views and the jobs; a ``review.json``, ``response.json`` or ``response.partial.json``
    that is a link is not read, and neither is a linked section when an interrupted revision is resumed."""
    from orange_core.papers.reviewing import _r_revised_before, write_round_files

    services, pid, st, job_id = _reviewable(workspace, tmp_path)
    papers = PaperService(workspace)
    root = _root(workspace, pid)
    outside = _elsewhere(workspace)
    write_round_files(outside / "round-1", _round(pid), {"numbered": "L1| SECRET TEXT"}, "en", root=outside)
    (outside / "round-1" / rv.RESPONSE_FILE).write_text('{"sections": []}\n', encoding="utf-8")
    os.symlink(outside, root / "reviews", target_is_directory=True)
    assert rv.list_rounds(root) == [] and rv.read_round(root, 1) is None
    assert rv.read_round_text(root, 1, rv.TEXT_FILE) is None
    assert papers.review_rounds(pid) == []
    with pytest.raises(ReviewNotFound):
        papers.review_round(pid, 1)
    # a real round folder whose files are links
    (root / "reviews").unlink()
    write_round_files(
        rv.round_dir(root, 1), _round(pid), {"numbered": "L1| ours"}, "en", root=root, paper=pid
    )
    folder = rv.round_dir(root, 1)
    os.symlink(outside / "round-1" / rv.RESPONSE_FILE, folder / rv.RESPONSE_FILE)
    assert papers.review_rounds(pid)[0]["response"] is False  # a link is no response
    assert papers.review_round(pid, 1)["response"] is None
    # … and no revision done for a resumed job (it revises the round again)
    from orange_core.events import Actor
    from orange_core.papers.reviewing import _r_job_rounds

    papers.start_review(pid, actor=Actor.agent("reviewer"), job_id=job_id)
    papers.finish_review(pid, actor=Actor.agent("reviewer"), job_id=job_id,
                         summary={"blockers": 0, "majors": 1, "minors": 0, "open_blockers": []})  # fmt: skip
    assert _r_job_rounds(services, st, job_id)["last"]["revised"] is False
    # the record of an interrupted revision, linked: not reused; a linked section: not reused either
    intro = root / "sections" / "introduction.tex"
    text = intro.read_text(encoding="utf-8")
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    record = {"job_id": job_id, "sections": {"introduction": {"section": "introduction", "status": "kept",
                                                                "responses": [], "file_sha256": sha}}}  # fmt: skip
    (outside / "partial.json").write_text(json.dumps(record), encoding="utf-8")
    os.symlink(outside / "partial.json", folder / rv.PARTIAL_FILE)
    assert _r_revised_before(services, st, job_id, 1) == {}
    (folder / rv.PARTIAL_FILE).unlink()
    (folder / rv.PARTIAL_FILE).write_text(json.dumps(record), encoding="utf-8")
    assert set(_r_revised_before(services, st, job_id, 1)) == {"introduction"}  # the real record is reused
    (outside / "introduction.tex").write_text(text, encoding="utf-8")
    intro.unlink()
    os.symlink(outside / "introduction.tex", intro)
    assert _r_revised_before(services, st, job_id, 1) == {}
    # and a review.json that is a link is no round
    (folder / rv.ROUND_FILE).unlink()
    os.symlink(outside / "round-1" / rv.ROUND_FILE, folder / rv.ROUND_FILE)
    assert rv.list_rounds(root) == [] and rv.read_round(root, 1) is None


# --- the AI-use ledger, figure provenance, external reviews ------------------------------------------


def test_the_ai_use_ledger_is_never_appended_to_or_read_through_a_link(workspace: Workspace) -> None:
    """``ai-use.jsonl`` linked to a file outside the workspace: an entry is refused (``papers.file_link``)
    and nothing is appended to the file; the ledger view and the build refuse to read it; the paper is
    still shown, with the error."""
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    root = svc.paper_dir(paper)
    victim = workspace.root.parent / "notes.jsonl"
    line = ('{"action": "generated", "date": "2026-11-29", "id": "aiu_x", "model": "m:x", "ref": "sections/x.tex", '
            '"schema_version": 1, "target": "section"}\n')  # fmt: skip
    victim.write_text(line, encoding="utf-8")
    os.symlink(victim, root / "ai-use.jsonl")
    with pytest.raises(PaperFileLink) as info:
        svc.record_ai_use(paper.id, target="section", ref="sections/introduction.tex", model="deepseek:chat")
    assert info.value.details["file"] == "ai-use.jsonl"
    with pytest.raises(PaperFileLink):
        svc.record_ai_use(
            paper.id, target="section", ref="sections/introduction.tex", model="m:x", entry_id="aiu_x"
        )
    assert victim.read_text(encoding="utf-8") == line
    with pytest.raises(PaperFileLink):
        svc.ai_use(paper.id)
    with pytest.raises(PaperFileLink):
        svc.ai_use_view(paper.id)
    with pytest.raises(PaperFileLink):
        svc.build(paper.id)
    detail = svc.detail(paper.id)
    assert detail["ai_use_entries"] == 0 and detail["ai_use_error"]["code"] == "papers.file_link"
    assert (root / "ai-use.jsonl").is_symlink() and victim.read_text(encoding="utf-8") == line


def test_the_ledger_append_refuses_a_link_and_keeps_its_line_repair(tmp_path: Path) -> None:
    from datetime import date

    from orange_core.papers.aiuse import AiUseEntry, append_entry, read_entries

    entry = AiUseEntry(id="aiu_1", target="section", ref="sections/a.tex", model="m:x", date=date(2026, 11, 29),
                       action="generated", note="line separator")  # fmt: skip
    victim = tmp_path / "victim"
    victim.write_text("precious", encoding="utf-8")
    folder = tmp_path / "paper"
    folder.mkdir()
    os.symlink(victim, folder / "ai-use.jsonl")
    with pytest.raises(PaperFileLink):
        append_entry(folder / "ai-use.jsonl", entry, folder=folder)
    with pytest.raises(PaperFileLink):
        read_entries(folder / "ai-use.jsonl", folder=folder)
    assert victim.read_text(encoding="utf-8") == "precious"
    (folder / "ai-use.jsonl").unlink()
    (folder / "ai-use.jsonl").write_text('{"half": ', encoding="utf-8")  # a crashed writer
    append_entry(folder / "ai-use.jsonl", entry, folder=folder)
    assert [e.note for e in read_entries(folder / "ai-use.jsonl", folder=folder)] == ["line separator"]
    assert stat.S_IMODE((folder / "ai-use.jsonl").stat().st_mode) == 0o644


def test_figure_provenance_is_never_written_through_a_link(tmp_path: Path) -> None:
    from orange_core.papers.figures import FigureInputs, write_provenance

    inputs = FigureInputs(runs={"R0001": "for_paper"}, entries={"led_1": "R0001"})
    img = tmp_path / "figures" / "acc.png"
    img.parent.mkdir()
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    victim = tmp_path / "victim.json"
    victim.write_text("precious\n", encoding="utf-8")
    os.symlink(victim, img.with_name("acc.png.provenance.json"))
    with pytest.raises(PaperFileLink):
        write_provenance(img, script="plot.py", ledger_entries=["led_1"], runs=["R0001"], inputs=inputs)
    assert victim.read_text(encoding="utf-8") == "precious\n"
    img.with_name("acc.png.provenance.json").unlink()
    path = write_provenance(img, script="plot.py", ledger_entries=["led_1"], runs=["R0001"], inputs=inputs)
    assert not path.is_symlink() and json.loads(path.read_text(encoding="utf-8"))["script"] == "plot.py"


async def test_an_external_review_never_writes_or_changes_a_mode_through_a_link(
    workspace: Workspace, tmp_path: Path
) -> None:
    """Links put into the results folder while the reviewers work: the ``.gitignore`` is refused, not
    written through, and the mode of a linked file's target is left alone."""
    from orange_core.explore.demo import build_demo_runtime, demo_app_config, demo_literature
    from orange_core.explore.services import build_services
    from orange_core.papers.review_external import review_external

    from .test_review_external import LOCAL, _paper

    victim = tmp_path / "victim.txt"
    victim.write_text("precious\n", encoding="utf-8")
    os.chmod(victim, 0o644)

    class _Plant:
        def __init__(self, folder: Path, name: str) -> None:
            self.inner, self.folder, self.name = build_demo_runtime(), folder, name

        async def run(self, call: Any) -> Any:
            if not (self.folder / self.name).is_symlink():
                os.symlink(victim, self.folder / self.name)
            return await self.inner.run(call)

        def describe(self) -> dict[str, Any]:
            return self.inner.describe()

    def services(runtime: Any) -> Any:
        app = demo_app_config()
        app.models.roles.update(LOCAL)
        out = build_services(workspace, runtime=runtime, app_config=app, literature=demo_literature())
        out.demo = False
        return out

    for name in ("notes", ".gitignore"):
        out = tmp_path / f"out-{name.strip('.')}"
        out.mkdir()
        run = review_external(services(_Plant(out, name)), _paper(tmp_path), home=tmp_path / "home", out=out)
        if name == ".gitignore":
            with pytest.raises(PaperFileLink):
                await run
        else:
            await run
            assert stat.S_IMODE((out / "review.json").stat().st_mode) == 0o600
        assert victim.read_text(encoding="utf-8") == "precious\n"
        assert stat.S_IMODE(victim.stat().st_mode) == 0o644


# --- the build agrees with the writing job --------------------------------------------------------------


def test_the_build_refuses_a_linked_section_as_the_writing_job_does(workspace: Workspace) -> None:
    """A section file linked to another file of the paper: the section view refuses it, and so does the
    build (``file_link``, a sanitize error, the ``sources`` gate); a dangling link is a link, not a missing
    section; without sections listed in ``paper.toml`` a linked ``sections/*.tex`` is refused too."""
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    root = svc.paper_dir(paper)
    intro = root / "sections" / "introduction.tex"
    (root / "notes.tex").write_text(intro.read_text(encoding="utf-8"), encoding="utf-8")
    intro.unlink()
    os.symlink("../notes.tex", intro)
    with pytest.raises(PaperFileLink):
        svc.section_source(paper.id, "introduction")
    rel = f"{paper.dir}/sections/introduction.tex"
    for target in ("../notes.tex", "../gone.tex"):
        intro.unlink()
        os.symlink(target, intro)
        result = svc.build(paper.id)
        errors = [(i.stage, i.code, i.file) for i in result.errors]
        assert not result.ok and result.stage == "sanitize", errors
        assert ("sanitize", "file_link", rel) in errors and ("prepare", "section_missing", rel) not in errors
        assert "sources" in {g["gate"] for g in svc.gates(paper.id)}
        assert not (root / "build" / "sections" / "introduction.tex").exists()
    assert svc.get(paper.id).last_build is not None and svc.get(paper.id).last_build.ok is False
    assert [s["link"] for s in svc.sections(paper.id) if s["name"] == "introduction"] == [True]


# --- durability (B3) ------------------------------------------------------------------------------------


async def test_review_files_and_reports_are_fsynced(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review files and the reports go through ``papers/files.py`` and stay ``fsync``-ed before they
    are moved into place (as the review stage's writer did)."""
    from orange_core.papers.reviewing import write_round_files
    from orange_core.papers.writing import _write_report

    services, pid, st, job_id = _reviewable(workspace, tmp_path)
    root = _root(workspace, pid)
    synced: list[int] = []
    real = os.fsync

    def spy(fd: int) -> None:
        synced.append(fd)
        real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    write_round_files(rv.round_dir(root, 1), _round(pid), {"numbered": "L1| x"}, "en", root=root, paper=pid)
    assert len(synced) == 4
    synced.clear()
    assert _write_report(services, st, job_id, "# Report\n") == f"{st['dir']}/reports/{job_id}.md"
    assert (
        len(synced) == 1 and (root / "reports" / f"{job_id}.md").read_text(encoding="utf-8") == "# Report\n"
    )


def test_check_folder_refuses_every_link_on_the_way(tmp_path: Path) -> None:
    from orange_core.papers.files import check_folder

    root = tmp_path / "paper"
    (root / "a" / "b").mkdir(parents=True)
    check_folder(root, root / "a" / "b")
    check_folder(root, root / "missing" / "deeper")  # missing folders are made as real ones
    os.symlink("b", root / "a" / "c", target_is_directory=True)
    for path in (root / "a" / "c", root / "a" / "c" / "d"):
        with pytest.raises(PaperFileLink) as info:
            check_folder(root, path, paper="W0001")
        assert info.value.details == {"file": "a/c", "reason": "link", "paper": "W0001"}
    with pytest.raises(PaperFileLink):
        check_folder(root, tmp_path / "other")  # not inside the paper folder at all
    shutil.rmtree(root / "a")
    os.symlink(tmp_path, root / "a", target_is_directory=True)
    with pytest.raises(PaperFileLink):
        check_folder(root, root / "a")


def test_review_external_results_are_written_with_the_same_rules(tmp_path: Path) -> None:
    """The external review's writer (no paper folder): its folder is its own root, a link in it refused."""
    from orange_core.papers.reviewing import write_round_files

    out = tmp_path / "out"
    out.mkdir()
    victim = tmp_path / "victim.json"
    victim.write_text("precious\n", encoding="utf-8")
    os.symlink(victim, out / rv.ROUND_FILE)
    with pytest.raises(PaperFileLink):
        write_round_files(out, _round("EXT"), {"numbered": "L1| x"}, "en")
    assert victim.read_text(encoding="utf-8") == "precious\n"
    (out / rv.ROUND_FILE).unlink()
    write_round_files(out, _round("EXT"), {"numbered": "L1| x"}, "en")
    assert _files(out) == sorted([rv.ROUND_FILE, rv.ROUND_MD, rv.TEXT_FILE, rv.HIDDEN_FILE])
