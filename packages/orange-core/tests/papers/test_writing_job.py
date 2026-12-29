"""The writing job (``docs/dev/WRITING.md`` part 2) in process, on the DEMO runtime and literature:
the whole flow, the blocking outline confirmation, revisions and edits of the outline, references,
pause / cancel, and the papers types without experiments. Replay, double execution and the gates
against hostile model output are in ``test_writing_replay.py`` / ``test_writing_gates.py``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import Control, JobKind, JobState
from orange_core.literature import Library
from orange_core.papers import PaperService
from orange_core.papers.errors import WritingAlreadyRunning
from orange_core.papers.outline import OUTLINE_JSON
from orange_core.papers.writing import outline_answer_action, write_pipeline
from orange_core.papers.writing_schemas import WriteParams
from orange_core.points import PointService
from orange_core.testing_tex import tex_installed
from orange_core.workspace import Workspace

from .conftest import run_folder


def _setup(
    ws: Workspace, tmp_path: Path, *, type: str = "empirical", runs: bool = True, **kw: Any
) -> tuple[Any, str]:
    services = make_demo_services(ws)
    point = PointService(ws).add_user_point(
        "Graph transfer for molecules", hypothesis="Pre-training on graphs transfers.", method="GIN"
    )
    if runs:
        exp = ExperimentService(ws)
        outcome = exp.import_run(
            run_folder(tmp_path / "runs", "a", {"acc": 0.8134, "f1": 0.7712}),
            title="Sweep",
            point_id=point.id,
        )
        exp.mark_run(outcome.run.id, "for_paper")
    paper = PaperService(ws).create(
        title="Graph transfer for molecules", type=type, points=[point.id], authors=["Ada Lovelace"],
        keywords=["graph neural networks", "transfer learning"], actor=Actor.user(), **kw,
    )  # fmt: skip
    return services, paper.id


def _job(services: Any, pid: str, **params: Any) -> WriteParams:
    job = services.jobs.create(JobKind.WRITE, {"paper_id": pid, **params}, actor=Actor.user())
    return WriteParams(job_id=job.id, paper_id=pid, **params)


def _paper_dir(ws: Workspace, pid: str) -> Path:
    return ws.root / PaperService(ws).get(pid).dir


@pytest.mark.uses_tex
async def test_demo_flow_writes_a_grounded_paper(workspace: Workspace, tmp_path: Path) -> None:
    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    asked: list[Any] = []

    def answer(q: Any) -> tuple[str, int]:
        asked.append(q)
        # nothing is drafted before the confirmation: every section is still the scaffold
        folder = _paper_dir(workspace, pid)
        assert "section_writer" not in (folder / "sections" / "introduction.tex").read_text(encoding="utf-8")
        assert PaperService(workspace).get(pid).status == "outline_pending"
        return q.options[0], 0

    ctx = AutoAnswerJobContext(services, params.job_id, answer=answer)
    result = await write_pipeline(ctx, services, params)
    assert result.outcome == "done", result
    assert len(asked) == 1 and asked[0].blocking and asked[0].stage == f"paper_outline:{pid}"
    papers = PaperService(workspace)
    paper = papers.get(pid)
    folder = _paper_dir(workspace, pid)
    # the outline: grounded claims, the unsupported demo claim weakened, claims.json in the skill format
    outline = json.loads((folder / OUTLINE_JSON).read_text(encoding="utf-8"))["outline"]
    statuses = {c["id"]: c["status"] for c in outline["claims"]}
    assert "grounded" in statuses.values() and "weakened" in statuses.values()
    claims = json.loads((folder / "claims.json").read_text(encoding="utf-8"))
    assert claims["claims"] and all(c["source_ids"] for c in claims["claims"])
    # every section written, with ledger values and verified citations only
    assert set(result.sections_written) == set(papers.read_toml(pid).sections)
    experiments = (folder / "sections" / "experiments.tex").read_text(encoding="utf-8")
    assert "\\ov{" in experiments and "[@" in experiments
    lint = papers.lint_numbers(pid)
    cite = papers.cite_check(pid)
    assert lint.ok and not lint.raw, lint.findings
    assert cite.ok and cite.bib_keys, cite.findings
    assert all(Library.for_workspace(workspace).is_citable(k) for k in cite.cited)
    # an AI-use entry for the outline and for every section
    targets = [(e.target, e.ref) for e in papers.ai_use(pid)]
    assert ("outline", "outline.md") in targets
    assert {r for tgt, r in targets if tgt == "section"} == {
        f"sections/{s}.tex" for s in result.sections_written
    }
    # the related-work section asked for a reference: verified candidates are proposed, not cited
    assert paper.reference_proposals and paper.reference_proposals[0]["status"] == "pending"
    # report and job state
    job = services.jobs.get(params.job_id)
    assert job.state is JobState.COMPLETED and job.progress["phase"] == "done"
    assert (workspace.root / (result.report_path or "")).is_file()
    if tex_installed():
        assert result.build_ok is True and result.pdf and (workspace.root / result.pdf).is_file()
        assert paper.status == "built"
    else:
        assert result.summary["no_tex"] is True
        assert job.progress["no_tex"] is True
        from orange_core.explore.acceptance import evaluate_receipt

        receipt = evaluate_receipt(services, job)
        build = next(c for c in receipt.criteria if c.id == "build_attempted")
        assert build.status == "not_applicable", build
        assert build.evidence.get("reason") == "no_tex"


async def test_demo_flow_without_tex_passes_receipt(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.explore.acceptance import evaluate_receipt
    from orange_core.papers.errors import TexEngineNotFound

    monkeypatch.setattr(
        "orange_core.papers.service.discover_engine",
        lambda *a, **kw: (_ for _ in ()).throw(
            TexEngineNotFound("no engine", details={"tried": [], "engine": "auto"})
        ),
    )
    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    ctx = AutoAnswerJobContext(services, params.job_id, answer=lambda q: (q.options[0], 0))
    result = await write_pipeline(ctx, services, params)
    assert result.outcome == "done", result
    assert result.summary["no_tex"] is True
    job = services.jobs.get(params.job_id)
    assert job.progress["no_tex"] is True
    receipt = evaluate_receipt(services, job)
    assert receipt.passed, receipt
    build = next(c for c in receipt.criteria if c.id == "build_attempted")
    assert build.status == "not_applicable", build
    assert build.evidence.get("reason") == "no_tex"


def test_outline_answers_are_interpreted_conservatively() -> None:
    assert outline_answer_action("Confirm", 0) == ("confirm", "")
    assert outline_answer_action("Revise — shorter intro", 1) == ("revise", "shorter intro")
    assert outline_answer_action("确认", None) == ("confirm", "")
    assert outline_answer_action("OK!", None) == ("confirm", "")
    # anything else is a change request: Orange does not guess a confirmation
    assert outline_answer_action("looks fine but drop C2", None) == ("revise", "looks fine but drop C2")
    assert outline_answer_action("", None)[0] == "revise"
    # the confirm option with a note that asks for a change is a change request too
    assert outline_answer_action("Confirm the outline — but drop C3", 0) == ("revise", "but drop C3")
    assert outline_answer_action("Confirm the outline — ok", 0) == ("confirm", "")


@pytest.mark.uses_tex
async def test_nothing_is_drafted_while_the_outline_is_unconfirmed(
    workspace: Workspace, tmp_path: Path
) -> None:
    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    ctx = AutoAnswerJobContext(services, params.job_id, answer=lambda q: None)  # nobody answers
    result = await write_pipeline(ctx, services, params)
    assert result.outcome == "blocked" and result.reason == "outline_unanswered"
    job = services.jobs.get(params.job_id)
    assert job.state is JobState.PAUSED and job.reason == "blocked:outline_unanswered"
    papers = PaperService(workspace)
    assert papers.get(pid).status == "outline_pending"
    assert papers.get(pid).sections_written == ()
    assert not [e for e in papers.ai_use(pid) if e.target == "section"]
    q = services.questions.list("open")[0]
    assert q.blocking and q.stage == f"paper_outline:{pid}"
    # resuming waits for the same question (no second proposal) and continues once it is answered
    services.jobs.request_control(params.job_id, Control.RUN, actor=Actor.user())
    resumed = AutoAnswerJobContext(services, params.job_id, answer=lambda q: (q.options[0], 0))
    again = await write_pipeline(resumed, services, params)
    assert again.outcome == "done" and resumed.waited == [q.id]
    assert len([e for e in papers.ai_use(pid) if e.target == "outline"]) == 1


@pytest.mark.uses_tex
async def test_a_note_revises_the_outline_and_an_edit_is_grounded_again(
    workspace: Workspace, tmp_path: Path
) -> None:
    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    folder = _paper_dir(workspace, pid)
    answers: list[str] = []

    def answer(q: Any) -> tuple[str, int]:
        if not answers:
            answers.append("revise")
            return f"{q.options[1]} — please focus on the transfer setting", 1
        answers.append("confirm")
        # the user edits outline.md before confirming: a new goal and an unsupported number claim
        text = (folder / "outline.md").read_text(encoding="utf-8")
        text = text.replace(
            "**Goal.** [DEMO] This section presents the method.", "**Goal.** Explain the GIN encoder.", 1
        )
        text = text.replace(
            "## Claims {#claims}\n",
            "## Claims {#claims}\n\n- **C9** (quantitative) We are best everywhere.\n",
            1,
        )
        (folder / "outline.md").write_text(text, encoding="utf-8")
        return q.options[0], 0

    ctx = AutoAnswerJobContext(services, params.job_id, answer=answer)
    result = await write_pipeline(ctx, services, params)
    assert result.outcome == "done" and answers == ["revise", "confirm"]
    assert result.summary["outline_rounds"] == 2
    entries = [e for e in PaperService(workspace).ai_use(pid) if e.target == "outline"]
    assert [e.action for e in entries] == ["generated", "revised"]
    outline = json.loads((folder / OUTLINE_JSON).read_text(encoding="utf-8"))["outline"]
    method = next(s for s in outline["sections"] if s["name"] == "method")
    assert method["goal"] == "Explain the GIN encoder."
    c9 = next(c for c in outline["claims"] if c["id"] == "C9")
    assert c9["status"] == "dropped"  # an edit can never add an unsupported quantitative claim


@pytest.mark.uses_tex
async def test_survey_without_ledger_values(workspace: Workspace, tmp_path: Path) -> None:
    services, pid = _setup(workspace, tmp_path, type="survey", runs=False)
    params = _job(services, pid)
    ctx = AutoAnswerJobContext(services, params.job_id, answer=lambda q: (q.options[0], 0))
    result = await write_pipeline(ctx, services, params)
    assert result.outcome == "done"
    papers = PaperService(workspace)
    assert papers.values(pid, write=False).values == []
    lint = papers.lint_numbers(pid)
    cite = papers.cite_check(pid)
    assert lint.ok and cite.ok and cite.bib_keys  # the citation gate is the same for every type
    if tex_installed():
        assert result.build_ok is True


@pytest.mark.uses_tex
async def test_accepted_references_become_citable(workspace: Workspace, tmp_path: Path) -> None:
    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=lambda q: (q.options[0], 0)), services, params
    )
    papers = PaperService(workspace)
    proposal = papers.reference_proposals(pid)[0]
    assert proposal["candidates"] and all(c["verification"]["verified"] for c in proposal["candidates"])
    before = {e.citekey for e in Library.for_workspace(workspace).list()}
    accepted = papers.accept_reference(pid, proposal["id"], candidate=1, actor=Actor.user())
    assert accepted["citable"] and accepted["citekey"] not in before
    assert papers.get(pid).reference_proposals[0]["status"] == "accepted"
    assert papers.reference_proposals(pid) == [] or all(
        p["id"] != proposal["id"] for p in papers.reference_proposals(pid)
    )


async def test_pause_and_cancel_are_honoured(workspace: Workspace, tmp_path: Path) -> None:
    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    services.jobs.request_control(params.job_id, Control.PAUSE, actor=Actor.user())
    ctx = AutoAnswerJobContext(services, params.job_id)
    result = await write_pipeline(ctx, services, params)
    assert result.outcome == "paused" and services.jobs.get(params.job_id).state is JobState.PAUSED
    assert PaperService(workspace).get(pid).status == "draft"
    services.jobs.request_control(params.job_id, Control.CANCEL, actor=Actor.user())
    assert services.jobs.get(params.job_id).state is JobState.CANCELLED


class _PauseAfter(AutoAnswerJobContext):
    """Requests a pause (as the user would, from another process) right after the step ``after``."""

    def __init__(self, *args: Any, after: str, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.after = after
        self.fired = False

    async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        out = await super().step(name, fn, *args, **kwargs)
        if not self.fired and name.endswith(self.after):
            self.fired = True
            self.services.jobs.request_control(self.job_id, Control.PAUSE, actor=Actor.user())
        return out


@pytest.mark.uses_tex
async def test_reference_requests_survive_a_pause(workspace: Workspace, tmp_path: Path) -> None:
    """A pause after the last section (before the reference search): the resumed attempt writes no
    section again, but still searches what the related-work section asked for."""
    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    confirm = lambda q: (q.options[0], 0)  # noqa: E731
    first = await write_pipeline(
        _PauseAfter(services, params.job_id, answer=confirm, after=":abstract:save"), services, params
    )
    assert first.outcome == "paused" and first.summary["proposals"] == []
    papers = PaperService(workspace)
    assert papers.reference_proposals(pid) == []
    services.jobs.request_control(params.job_id, Control.RUN, actor=Actor.user())
    again = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=confirm), services, params
    )
    assert again.outcome == "done" and again.sections_written == []  # every section was skipped
    proposals = papers.reference_proposals(pid)
    assert proposals and proposals[0]["section"] == "related-work" and again.summary["proposals"]
    report = (_paper_dir(workspace, pid) / "reports" / f"{params.job_id}.md").read_text(encoding="utf-8")
    assert "asked for no further references" not in report and proposals[0]["id"] in report


@pytest.mark.uses_tex
async def test_a_change_request_survives_a_pause(workspace: Workspace, tmp_path: Path) -> None:
    """The user asks for a change, the job is paused before it revises: the resumed attempt revises
    with the user's note instead of asking about the old outline again."""
    from orange_core.explore.demo import demo_handler
    from orange_core.testing import FakeRuntime

    runtime = FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.002)
    _, pid = _setup(workspace, tmp_path)
    services = make_demo_services(workspace, runtime=runtime)
    params = _job(services, pid)
    revise = lambda q: (f"{q.options[1]} — merge related work into the introduction", 1)  # noqa: E731
    first = await write_pipeline(
        _PauseAfter(services, params.job_id, answer=revise, after="outline0:apply"), services, params
    )
    assert first.outcome == "paused"
    services.jobs.request_control(params.job_id, Control.RUN, actor=Actor.user())
    asked: list[str] = []

    def confirm(q: Any) -> tuple[str, int]:
        asked.append(q.id)
        return q.options[0], 0

    again = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=confirm), services, params
    )
    assert again.outcome == "done" and len(asked) == 1
    calls = [c for c in runtime.calls if c.prompt_ref.startswith("outliner.outline@")]
    assert len(calls) == 2 and "merge related work into the introduction" in calls[1].instructions
    entries = [e for e in PaperService(workspace).ai_use(pid) if e.target == "outline"]
    assert [e.action for e in entries] == ["generated", "revised"]


@pytest.mark.uses_tex
async def test_a_revision_keeps_the_header_once_and_the_authors_numbers(
    workspace: Workspace, tmp_path: Path
) -> None:
    """``orange paper write W1 -s method``: the section writer sees the body only; a model that echoes
    the whole file does not duplicate the header or the heading, and keeps the author's
    ``\\orangeraw`` numbers (a model may keep them, never add others)."""
    from orange_core.explore.demo import demo_handler
    from orange_core.testing import FakeRuntime

    services, pid = _setup(workspace, tmp_path)
    params = _job(services, pid)
    confirm = lambda q: (q.options[0], 0)  # noqa: E731
    await write_pipeline(AutoAnswerJobContext(services, params.job_id, answer=confirm), services, params)
    folder = _paper_dir(workspace, pid)
    method = folder / "sections" / "method.tex"
    method.write_text(
        method.read_text(encoding="utf-8") + "\nWe set $\\gamma = \\orangeraw{0.99}$ by hand.\n",
        encoding="utf-8",
    )
    seen: list[str] = []

    def echo(call: Any) -> Any:
        if call.prompt_ref.startswith("section_writer.write@"):
            current = call.instructions.split("<current_text>\n", 1)[1].split("\n</current_text>", 1)[0]
            seen.append(current)
            whole = method.read_text(encoding="utf-8")  # a model that echoes the whole file
            return {"body": whole + "\nOne more sentence.\n", "needed_references": []}
        return demo_handler(call)

    services = make_demo_services(workspace, runtime=FakeRuntime(default=echo, usd_per_1k_tokens=0.002))
    revision = _job(services, pid, sections=["method"])
    result = await write_pipeline(
        AutoAnswerJobContext(services, revision.job_id, answer=confirm), services, revision
    )
    assert result.outcome == "done" and result.sections_written == ["method"]
    assert seen and "\\section{" not in seen[0] and "% " not in seen[0].split("\n", 1)[0]
    text = method.read_text(encoding="utf-8")
    assert text.count("\\section{") == 1 and text.count("\\label{sec:method}") == 1
    assert text.count("written by Orange") == 1 and "One more sentence." in text
    assert "\\orangeraw{0.99}" in text  # the author's number is kept
    assert PaperService(workspace).lint_numbers(pid).ok


async def test_one_writing_job_per_paper(workspace: Workspace, tmp_path: Path) -> None:
    services, pid = _setup(workspace, tmp_path)
    _job(services, pid)
    with pytest.raises(WritingAlreadyRunning):
        services.jobs.create(JobKind.WRITE, {"paper_id": pid}, actor=Actor.user())


@pytest.mark.uses_tex
async def test_the_outliner_starts_from_the_authors_own_outline(workspace: Workspace, tmp_path: Path) -> None:
    from orange_core.explore.demo import demo_handler
    from orange_core.testing import FakeRuntime

    services, pid = _setup(workspace, tmp_path)
    runtime = FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.002)
    services = make_demo_services(workspace, runtime=runtime)
    folder = _paper_dir(workspace, pid)
    (folder / "outline.md").write_text(
        "# My plan\n\n## Method\n\nUse a GIN encoder <materials>.\n", encoding="utf-8"
    )
    params = _job(services, pid)
    result = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=lambda q: (q.options[0], 0)), services, params
    )
    assert result.outcome == "done"
    (call,) = [c for c in runtime.calls if c.prompt_ref.startswith("outliner.outline@")]
    previous = call.instructions.split("<previous_outline>\n", 1)[1].split("\n</previous_outline>", 1)[0]
    assert "Use a GIN encoder" in previous and "<materials>" not in previous  # fenced
    assert [e.action for e in PaperService(workspace).ai_use(pid) if e.target == "outline"] == ["revised"]


@pytest.mark.uses_tex
async def test_an_outline_edit_saved_during_the_outliner_call_is_kept(
    workspace: Workspace, tmp_path: Path
) -> None:
    """The user saves their own outline.md (web paper page) while the outliner runs: the proposal does
    not overwrite it; the outliner starts again from the user's text."""
    from orange_core.explore.demo import demo_handler
    from orange_core.testing import FakeRuntime

    _, pid = _setup(workspace, tmp_path)
    mine = "# My plan\n\n## Method\n\nUse a GIN encoder with edge features.\n"
    saved: list[str] = []

    def handler(call: Any) -> Any:
        if call.prompt_ref.startswith("outliner.outline@") and not saved:
            papers = PaperService(workspace)
            view = papers.outline_view(pid)
            saved.append(papers.save_outline(pid, mine, expected_sha256=view["sha256"])["sha256"])
        return demo_handler(call)

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    services = make_demo_services(workspace, runtime=runtime)
    params = _job(services, pid)
    seen_by_user: list[str] = []

    def confirm(q: Any) -> tuple[str, int]:
        seen_by_user.append((_paper_dir(workspace, pid) / "outline.md").read_text(encoding="utf-8"))
        return q.options[0], 0

    result = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=confirm), services, params
    )
    assert result.outcome == "done" and saved
    calls = [c for c in runtime.calls if c.prompt_ref.startswith("outliner.outline@")]
    assert len(calls) == 2  # the first proposal was not written over the edit
    previous = calls[1].instructions.split("<previous_outline>\n", 1)[1].split("\n</previous_outline>", 1)[0]
    assert "Use a GIN encoder with edge features." in previous
    # one question, about the proposal made from the user's text; one AI-use entry for the outline
    assert len(seen_by_user) == 1
    assert [e.action for e in PaperService(workspace).ai_use(pid) if e.target == "outline"] == ["revised"]


# --- links in the paper folder: nothing they point to reaches a model ------------------------------


def _spy_services(workspace: Workspace) -> tuple[Any, Any]:
    from orange_core.explore.demo import demo_handler
    from orange_core.testing import FakeRuntime

    runtime = FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.002)
    return make_demo_services(workspace, runtime=runtime), runtime


def _carrying(runtime: Any, secret: str) -> list[str]:
    return [c.role for c in runtime.calls if secret in c.instructions or secret in c.user_prompt]


@pytest.mark.parametrize("planted", ["outline_before", "outline_at_answer", "section_at_answer"])
async def test_a_linked_paper_file_never_reaches_a_model(
    workspace: Workspace, tmp_path: Path, planted: str
) -> None:
    """``outline.md`` or a section file linked to a file outside the workspace (a cloned repository
    keeps the link): the writing job refuses it (``papers.file_link``) — before the job asks anything
    when the link is there at the start, at the read that would hand it to a model when it is planted
    later — and no model call carries the linked file's content."""
    import os

    _, pid = _setup(workspace, tmp_path)
    services, runtime = _spy_services(workspace)
    folder = _paper_dir(workspace, pid)
    secret = workspace.root.parent / "server.json"
    secret.write_text('{"token": "SECRET-TOKEN-5678"}\n', encoding="utf-8")
    target = folder / ("sections/introduction.tex" if planted == "section_at_answer" else "outline.md")

    def plant() -> None:
        target.unlink(missing_ok=True)
        os.symlink(os.path.relpath(secret, target.parent), target)

    if planted == "outline_before":
        plant()

    def answer(q: Any) -> tuple[str, int]:
        if planted != "outline_before":
            plant()
        return q.options[0], 0

    params = _job(services, pid)
    result = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=answer), services, params
    )
    assert result.outcome == "failed" and result.reason == "papers.file_link"
    assert _carrying(runtime, "SECRET-TOKEN") == []
    if planted == "outline_before":
        assert runtime.calls == []  # refused before anything was asked
    assert services.jobs.get(params.job_id).state == JobState.FAILED
    assert target.is_symlink() and "SECRET-TOKEN" in secret.read_text(encoding="utf-8")


@pytest.mark.uses_tex
async def test_an_outline_emptied_after_confirming_is_proposed_again(
    workspace: Workspace, tmp_path: Path
) -> None:
    """The user answers "confirm" but ``outline.md`` is empty by the time the job applies it (emptied in
    an editor after the answer): the job does not fail — the answer counts as a change request without
    a note, the outliner proposes a fresh outline and asks again."""
    services, pid = _setup(workspace, tmp_path)
    folder = _paper_dir(workspace, pid)
    answers: list[int] = []

    def answer(q: Any) -> tuple[str, int]:
        answers.append(len(answers))
        if len(answers) == 1:
            (folder / "outline.md").write_text("", encoding="utf-8")
        return q.options[0], 0

    params = _job(services, pid)
    result = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=answer), services, params
    )
    assert result.outcome == "done", result
    assert answers == [0, 1] and result.summary["outline_rounds"] == 2
    assert (folder / "outline.md").read_text(encoding="utf-8").strip()  # the second proposal, confirmed
    assert PaperService(workspace).get(pid).status in ("drafting", "built")


def _write_profile(services: Any, venue_id: str, *, ai_text_allowed: bool) -> Path:
    from datetime import date

    from orange_core.venues.own import save_profile

    profile = {
        "id": venue_id,
        "kind": "venue",
        "name": f"Profile {venue_id}",
        "venue_type": "journal",
        "scope": {"summary": "Scope."},
        "ai_policy": {"summary": "Policy.", "ai_text_allowed": ai_text_allowed},
    }
    saved = save_profile(services.venues, "workspace", profile, expected_revision=None, today=date(2026, 12, 29))
    services.venues.reload()
    return services.venues.layer_root("workspace") / saved.file


def _set_paper_venue(folder: Path, venue: str) -> None:
    path = folder / "paper.toml"
    text = path.read_text(encoding="utf-8")
    if "\nvenue = " in text:
        import re

        text = re.sub(r'(?m)^venue = .*$', f'venue = "{venue}"', text)
    else:
        text = text.replace('\ntitle = ', f'\nvenue = "{venue}"\ntitle = ', 1)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("kind", ["banned", "missing"])
async def test_policy_change_between_sections_stops_job_without_calling_model(
    workspace: Workspace, tmp_path: Path, kind: str
) -> None:
    """A ban or deleted profile appearing between two sections fails the job before the next
    section's model call; sections already written stay."""
    from orange_core.explore.demo import demo_handler
    from orange_core.testing import FakeRuntime

    _, pid = _setup(workspace, tmp_path)
    folder = _paper_dir(workspace, pid)
    services = make_demo_services(workspace)
    own_path = _write_profile(services, "venue/open", ai_text_allowed=True)
    _write_profile(services, "venue/strict", ai_text_allowed=False)
    _set_paper_venue(folder, "venue/open")

    section_calls: list[str] = []

    def handler(req: Any) -> Any:
        res = demo_handler(req)
        if req.role == "section_writer":
            section_calls.append(req.prompt_ref)
            if len(section_calls) == 1:
                if kind == "banned":
                    _set_paper_venue(folder, "venue/strict")
                else:
                    own_path.unlink()
        return res

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    services = make_demo_services(workspace, runtime=runtime)
    params = _job(services, pid, sections=["introduction", "method"])
    result = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=lambda q: (q.options[0], 0)),
        services,
        params,
    )
    expected = "papers.ai_text_prohibited" if kind == "banned" else "papers.venue_profile_missing"
    assert result.outcome == "failed" and result.reason == expected, result
    assert result.sections_written == ["introduction"]
    assert len(section_calls) == 1  # no model call for the second section
    assert services.jobs.get(params.job_id).state is JobState.FAILED
    assert services.jobs.get(params.job_id).reason == expected
    assert "section_writer" not in (folder / "sections" / "method.tex").read_text(encoding="utf-8")
    assert PaperService(workspace).get(pid).sections_written == ("introduction",)


async def test_policy_change_before_outline_revise_and_compile_fix_stops_job(
    workspace: Workspace, tmp_path: Path
) -> None:
    """Re-checking inside ``_w_apply_outline_answer`` stops an outline revision after a ban;
    ``_w_fix_files`` stops compile fixes in writing jobs without changing review jobs."""
    from orange_core.papers.errors import AiTextProhibited
    from orange_core.papers.writing import _w_fix_files

    _, pid = _setup(workspace, tmp_path)
    folder = _paper_dir(workspace, pid)
    services, runtime = _spy_services(workspace)
    _write_profile(services, "venue/open", ai_text_allowed=True)
    _write_profile(services, "venue/strict", ai_text_allowed=False)
    _set_paper_venue(folder, "venue/open")

    def answer_revise(q: Any) -> tuple[str, int]:
        _set_paper_venue(folder, "venue/strict")
        return f"{q.options[1]} — shorter intro", 1

    params = _job(services, pid)
    result = await write_pipeline(
        AutoAnswerJobContext(services, params.job_id, answer=answer_revise), services, params
    )
    assert result.outcome == "failed" and result.reason == "papers.ai_text_prohibited"
    assert len([c for c in runtime.calls if c.role == "outliner"]) == 1  # never revised after the ban
    assert services.jobs.get(params.job_id).state is JobState.FAILED

    # _w_fix_files raises in a writing job (default check_policy=True) and returns a block marker in review
    settings = {"paper_id": pid}
    with pytest.raises(AiTextProhibited):
        _w_fix_files(services, settings, ["sections/introduction.tex"])
    assert _w_fix_files(
        services, settings, ["sections/introduction.tex"], check_policy=False
    ) == {"blocked": "ai_text_prohibited"}


def test_check_outline_answer_refuses_revise_on_ban_and_missing_profile(
    workspace: Workspace, tmp_path: Path
) -> None:
    """``check_outline_answer`` refuses outline change requests as well as confirmations when the
    venue prohibits AI text or its profile is missing (without checking outline confirmability)."""
    from types import SimpleNamespace

    from orange_core.papers.errors import AiTextProhibited, VenueProfileMissing
    from orange_core.papers.service import OUTLINE_STAGE_PREFIX
    from orange_core.papers.writing import check_outline_answer

    _, pid = _setup(workspace, tmp_path)
    folder = _paper_dir(workspace, pid)
    services = make_demo_services(workspace)
    open_path = _write_profile(services, "venue/open", ai_text_allowed=True)
    _write_profile(services, "venue/strict", ai_text_allowed=False)
    papers = PaperService(workspace, venues=services.venues)
    q = SimpleNamespace(stage=f"{OUTLINE_STAGE_PREFIX}{pid}")

    # Allowed venue: revise passes even if outline.md is empty (confirmability is only for confirm)
    _set_paper_venue(folder, "venue/open")
    (folder / "outline.md").write_text("", encoding="utf-8")
    check_outline_answer(papers, q, "Revise — shorter intro", 1)
    check_outline_answer(papers, q, "Confirm — drop claim C1", 0)
    check_outline_answer(papers, q, "please shorten the method section", None)

    # Banned venue: every revise form is refused with papers.ai_text_prohibited
    _set_paper_venue(folder, "venue/strict")
    for answer, idx in (
        ("Revise — shorter intro", 1),
        ("Confirm — drop claim C1", 0),
        ("please shorten the method section", None),
    ):
        with pytest.raises(AiTextProhibited) as info:
            check_outline_answer(papers, q, answer, idx)
        assert info.value.code == "papers.ai_text_prohibited"

    # Missing venue profile: every revise form is refused with papers.venue_profile_missing
    _set_paper_venue(folder, "venue/open")
    open_path.unlink()
    for answer, idx in (
        ("Revise — shorter intro", 1),
        ("Confirm — drop claim C1", 0),
        ("please shorten the method section", None),
    ):
        with pytest.raises(VenueProfileMissing) as info:
            check_outline_answer(papers, q, answer, idx)
        assert info.value.code == "papers.venue_profile_missing"
