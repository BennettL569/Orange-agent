"""The review job with the review panel (``docs/dev/WRITING.md`` part 3), in process on the DEMO runtime:
the calls and what they may see, the ledgers, failures, disputed blockers, resumption and the refusals
before a job exists."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from orange_core.errors import BudgetExceeded
from orange_core.events import Actor
from orange_core.explore.demo import build_demo_runtime
from orange_core.explore.testing import AutoAnswerJobContext, DoubleExecJobContext
from orange_core.jobs import Control
from orange_core.papers import PaperService
from orange_core.papers import review as rv
from orange_core.papers.review_schemas import ReviewParams
from orange_core.papers.reviewing import _family_rule, check_review_panel, review_pipeline
from orange_core.runtime_api import ModelUnavailable, RuntimeFailure
from orange_core.workspace import Workspace

from .test_review_job import (
    _review_job,
    _reviewable,
    _routed,
    _services,
    _written,
    needs_tex,
)
from .test_writing_job import _paper_dir, _PauseAfter

MEMBERS = ["demo:gpt-demo-1", "demo:claude-demo-1"]


class _Panel:
    """Wraps a runtime: records every call; ``answer(call)`` may replace an output (a dict) or raise."""

    def __init__(self, inner: Any, answer: Callable[[Any], dict[str, Any] | None] | None = None) -> None:
        self.inner, self.answer, self.calls = inner, answer, []

    async def run(self, call: Any) -> Any:
        self.calls.append(call)
        data = self.answer(call) if self.answer else None
        result = await self.inner.run(call)
        return result if data is None else result.model_copy(update={"output": call.output_type.model_validate(data)})

    def describe(self) -> dict[str, Any]:
        return self.inner.describe()

    def review_calls(self) -> list[Any]:
        return [c for c in self.calls if c.role in ("methods_reviewer", "review_panel", "area_chair", "citation_reviewer")]


async def _run(services: Any, params: Any, ctx: Any = None) -> Any:
    ctx = ctx or AutoAnswerJobContext(services, params.job_id)
    return await review_pipeline(ctx, services, params)


def _round(workspace: Workspace, pid: str, n: int = 1) -> Any:
    rnd = rv.read_round(_paper_dir(workspace, pid), n)
    assert rnd is not None
    return rnd


def _gates(papers: PaperService, pid: str) -> dict[str, Any]:
    return {g["gate"]: g for g in papers.gates(pid) if g["gate"].startswith("review")}


@needs_tex
async def test_without_the_panel_a_round_makes_the_two_calls(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)
    capture = _Panel(services0.runtime)
    services = _services(workspace, capture)
    result = await _run(services, _review_job(services, pid, rounds=1))
    assert result.rounds == [1]
    assert sorted((c.role, c.prompt_ref.split("@")[0]) for c in capture.review_calls()) == [
        ("citation_reviewer", "citation_reviewer.review"),
        ("methods_reviewer", "methods_reviewer.review"),
    ]
    rnd = _round(workspace, pid)
    assert rnd.panel == 0 and list(rnd.reviewers) == ["methods", "citations"]
    used = [e for e in PaperService(workspace).ai_use(pid) if e.target == "review"]
    assert [(e.action, e.ref, e.prompt_id) for e in used] == [
        ("reviewed", "reviews/round-1/review.json", "methods_reviewer.review"),
        ("reviewed", "reviews/round-1/review.json", "citation_reviewer.review"),
    ]
    event = next(e for e in workspace.events.read_all() if e.type == "paper.reviewed")
    assert not {"panel", "disputed", "set_aside"} & set(event.data)


@needs_tex
async def test_a_panel_review_calls_ledgers_and_merge(workspace: Workspace, tmp_path: Path) -> None:
    _services0, pid = await _written(workspace, tmp_path)
    capture = _Panel(build_demo_runtime())  # metered once, by these services
    services = _services(workspace, capture)
    papers = PaperService(workspace)
    disclosure = papers.ai_use_view(pid)["disclosure"]
    sources = papers._gates(pid)[1]
    params = _review_job(services, pid, rounds=1, panel=True)
    result = await _run(services, params)
    assert result.outcome == "done" and result.reason == "rounds_exhausted", result

    calls = capture.review_calls()  # N + 2
    assert Counter(c.role for c in calls) == {"review_panel": 2, "citation_reviewer": 1, "area_chair": 1}
    members = [c for c in calls if c.role == "review_panel"]
    # the members run at the same time, so the order of the calls is open; who is reviewer 1 is checked in the ledger
    assert sorted(c.model.ref for c in members) == sorted(MEMBERS)
    assert members[0].instructions == members[1].instructions
    assert {c.prompt_ref.split("@")[0] for c in members} == {"methods_reviewer.review"}
    chair = next(c for c in calls if c.role == "area_chair")
    refs = {services.route(r).primary.ref for r in ("citation_reviewer", "area_chair", "section_writer")} | set(MEMBERS)
    for call in calls:
        # outside the paper's own words: its published AI-use statement names the models that drafted it
        said = re.sub(r"\n<(text|excerpts)>\n.*?\n</\1>", "", call.instructions, flags=re.DOTALL)
        assert said != call.instructions, call.role
        for ref in refs:
            assert ref not in said and ref.split(":")[1] not in said, (call.role, ref)
    # what one reviewer alone raised is in no prompt but the area chair's
    other = "With one run it is unclear how stable the result is."
    assert other in chair.instructions and not [c for c in calls if c is not chair and other in c.instructions]
    assert "Reviewer 1: " in chair.instructions and "Reviewer 2: " in chair.instructions

    rnd = _round(workspace, pid)
    merged = next(i for i in rnd.items if len(i.raised) == 2)
    assert [(x.reviewer, x.severity) for x in merged.raised] == [(1, "major"), (2, "minor")]
    assert merged.severity == "major" and merged.agreement
    assert len(rnd.set_aside) == 1 and rnd.set_aside[0].ac_reason.startswith("[DEMO]")
    assert rnd.reviewers["area_chair"]["summary"].startswith("[DEMO]")

    charged = services.budget.charges(job_id=params.job_id)
    assert Counter(c.role for c in charged) == {"review_panel": 2, "citation_reviewer": 1, "area_chair": 1}
    used = [e for e in papers.ai_use(pid) if e.target == "review"]
    assert sorted((e.note.rsplit(": ", 1)[1], e.model, e.prompt_id) for e in used) == [
        ("area_chair", chair.model.ref, "area_chair.merge"),
        ("citations", next(c.model.ref for c in calls if c.role == "citation_reviewer"), "citation_reviewer.review"),
        ("methods_1", MEMBERS[0], "methods_reviewer.review"),
        ("methods_2", MEMBERS[1], "methods_reviewer.review"),
    ]
    # reviewing wrote no text: the statement and the sources are what they were
    assert papers.ai_use_view(pid)["disclosure"] == disclosure and papers._gates(pid)[1] == sources
    assert "review_outdated" not in _gates(papers, pid)
    last = papers.get(pid).last_review
    assert last["disputed"] == []
    event = next(e for e in workspace.events.read_all() if e.type == "paper.reviewed")
    assert (event.data["panel"], event.data["set_aside"], event.data["disputed"]) == (2, 1, [])
    summary = papers.review_rounds(pid)[0]
    assert (summary["panel"], summary["set_aside"], summary["disputed"]) == (2, 1, [])
    report = (workspace.root / result.report_path).read_text(encoding="utf-8")
    assert "review panel of 2" in report and "self-check" in report.lower()


@needs_tex
async def test_the_panel_loop_revises_merged_items_and_ends_clean(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)
    capture = _Panel(services0.runtime)
    services = _services(workspace, capture)
    result = await _run(services, _review_job(services, pid, panel=True))
    assert result.outcome == "done" and result.reason == "clean" and result.rounds == [1, 2], result
    items = "".join(
        c.instructions.split("\n<items>\n")[-1].split("\n</items>")[0] + "\n"
        for c in capture.calls if c.role == "section_writer"
    )  # fmt: skip
    merged = next(i for i in _round(workspace, pid).items if len(i.raised) == 2)
    assert items.count(f"- {merged.id} [major]") == 1 and "R1-1" not in items
    assert "also raised by another reviewer: issue: [DEMO] With one run" in items


def _disputing(call: Any) -> dict[str, Any] | None:
    """Reviewer 1 raises a blocker on the introduction, reviewer 2 nothing; the area chair would set it
    aside."""
    if call.role == "review_panel":
        line = next(x for x in call.instructions.split("\n") if x.startswith("L1| "))
        item = {"id": "M1", "severity": "blocker", "section": "introduction", "quote": line[4:120],
                "issue": "BLOCKER-TEXT", "evidence": ["line:1"], "required_change": "Change it."}  # fmt: skip
        return {"summary": "", "items": [item] if "gpt" in call.model.model else [], "checklist": []}
    if call.role == "area_chair":
        return {"assessment": "One disagrees.",
                "groups": [{"items": ["R1-1"], "decision": "set_aside", "reason": "Not so."}]}  # fmt: skip
    if call.role == "citation_reviewer":
        return {"summary": "", "items": []}
    return None


@needs_tex
async def test_a_disputed_blocker_is_the_users_to_settle(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)
    capture = _Panel(services0.runtime, _disputing)
    services = _services(workspace, capture)
    result = await _run(services, _review_job(services, pid, panel=True))
    assert result.outcome == "done" and result.reason == "disputed" and result.rounds == [1], result
    assert not [c for c in capture.calls if c.role == "section_writer"]
    rnd = _round(workspace, pid)
    disputed = next(i for i in rnd.items if i.ac == "disputed")
    assert result.open_blockers == [disputed.id]
    papers = PaperService(workspace)
    assert papers.get(pid).last_review["disputed"] == [disputed.id]
    assert disputed.id in _gates(papers, pid)["review_blockers"]["items"]
    papers.accept_review(pid, reason="the reviewer misread the line", items=[disputed.id], actor=Actor.user())
    assert "review_blockers" not in _gates(papers, pid)


@needs_tex
async def test_a_disputed_item_is_not_sent_to_the_reviser(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)

    def answer(call: Any) -> dict[str, Any] | None:
        data = _disputing(call)
        if data is not None and call.role == "review_panel" and data["items"]:
            data["items"].append({**data["items"][0], "id": "M2", "severity": "major", "issue": "MAJOR-TEXT",
                                  "quote": "no such words here at all", "evidence": ["claim:C1"]})  # fmt: skip
            data["items"][1]["severity"] = "blocker"  # lowered to major by Orange: an ordinary item
        if data is not None and call.role == "area_chair":
            data["groups"].append({"items": ["R1-2"], "decision": "keep"})
        return data

    capture = _Panel(services0.runtime, answer)
    services = _services(workspace, capture)
    result = await _run(services, _review_job(services, pid, panel=True, rounds=2))
    reviser = [c for c in capture.calls if c.role == "section_writer"]
    assert reviser and "MAJOR-TEXT" in reviser[0].instructions and "BLOCKER-TEXT" not in reviser[0].instructions
    disputed = next(i.id for i in _round(workspace, pid).items if i.ac == "disputed")
    response = (_paper_dir(workspace, pid) / rv.REVIEWS_DIR / "round-1" / "response.json").read_text(encoding="utf-8")
    assert f'"unassigned": [\n    "{disputed}"' in response, response
    assert result.reason != "clean", result


def _later_rounds(again: bool) -> Callable[[Any], dict[str, Any] | None]:
    """Round 1: reviewer 1 raises a blocker (which the area chair would set aside), reviewer 2 a major
    about another line. Later rounds: nobody raises anything, or (``again``) reviewer 1 the same blocker,
    which the area chair keeps."""
    seen: list[Any] = []

    def answer(call: Any) -> dict[str, Any] | None:
        data = _disputing(call)
        if call.role == "review_panel":
            seen.append(call)
            later = len(seen) > 2
            if later and not again:
                return {"summary": "", "items": [], "checklist": []}
            if data is not None and "claude" in call.model.model and not later:
                lines = [x[4:120] for x in call.instructions.split("\n") if re.match(r"L\d+\| ", x)]
                other = next(x for x in lines[1:] if len(x) > 30 and x not in lines[0] and lines[0] not in x)
                data["items"] = [{"id": "M1", "severity": "major", "section": "introduction", "quote": other,
                                  "issue": "MAJOR-TEXT", "evidence": ["claim:C1"], "required_change": "Do."}]  # fmt: skip
        if call.role == "area_chair" and data is not None:
            if len(seen) > 2:
                data["groups"] = [{"items": ["R1-1"], "decision": "keep"}]
            else:
                data["groups"].append({"items": ["R2-1"], "decision": "keep"})
        return data

    return answer


@needs_tex
async def test_a_disputed_blocker_survives_a_later_round(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)
    capture = _Panel(services0.runtime, _later_rounds(again=False))
    services = _services(workspace, capture)
    result = await _run(services, _review_job(services, pid, panel=True, rounds=2))
    assert result.outcome == "done" and result.reason == "disputed" and result.rounds == [1, 2], result
    first = next(i for i in _round(workspace, pid).items if i.ac == "disputed")
    rnd = _round(workspace, pid, 2)
    (item,) = [i for i in rnd.items if i.severity == "blocker"]
    assert (item.ac, item.carried_from, item.issue) == ("disputed", 1, first.issue)
    assert result.open_blockers == [item.id] and rnd.stats["raised"] == 0 and rnd.stats["carried"] == 1
    # carried by code: no reviewer of round 2 saw it
    assert not [c for c in capture.review_calls()[-3:] if "BLOCKER-TEXT" in c.instructions]
    papers = PaperService(workspace)
    assert papers.get(pid).last_review["disputed"] == [item.id]
    assert item.id in _gates(papers, pid)["review_blockers"]["items"]
    papers.accept_review(pid, reason="checked", items=[item.id], actor=Actor.user())
    assert "review_blockers" not in _gates(papers, pid)


@needs_tex
async def test_a_disputed_blocker_raised_again_is_not_carried(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)
    services = _services(workspace, _Panel(services0.runtime, _later_rounds(again=True)))
    result = await _run(services, _review_job(services, pid, panel=True, rounds=2))
    assert result.rounds == [1, 2], result
    (item,) = [i for i in _round(workspace, pid, 2).items if i.severity == "blocker"]
    assert (item.ac, item.carried_from, result.open_blockers) == ("kept", None, [item.id])


@needs_tex
@pytest.mark.parametrize("resume", [False, True])
async def test_a_new_blocker_with_the_same_evidence_does_not_drop_a_disputed_one(
    workspace: Workspace, tmp_path: Path, resume: bool
) -> None:
    """Round 2: another blocker on the conclusion, grouped with a paraphrased item that cites the disputed
    blocker's evidence. Round 3: nothing."""
    services0, pid = await _written(workspace, tmp_path)
    ref = "claim:C1"
    seen: list[Any] = []

    def blocker(quote: str, issue: str) -> dict[str, Any]:
        return {"id": "M1", "severity": "blocker", "section": "conclusion", "quote": quote, "issue": issue,
                "evidence": [ref], "required_change": "Change it."}  # fmt: skip

    def answer(call: Any) -> dict[str, Any] | None:
        data = _disputing(call)
        if call.role == "review_panel":
            seen.append(call)
            lines = [x.split("| ", 1)[1] for x in call.instructions.split("\n") if re.match(r"L\d+\| ", x)]
            if len(seen) <= 2:
                if data["items"]:
                    data["items"][0]["evidence"] = [ref]
                else:  # a major elsewhere, so that there is something to revise
                    other = next(x[:120] for x in lines[1:] if len(x) > 30 and x not in lines[0])
                    data["items"] = [{**blocker(other, "MAJOR-TEXT"), "severity": "major", "section": "introduction"}]
            elif len(seen) <= 4:
                quote = next(x[:120] for x in reversed(lines) if len(x) > 30 and x not in lines[0])
                if "gpt" not in call.model.model:
                    quote = "In other words, the conclusion claims too much."
                return {"summary": "", "items": [blocker(quote, "OTHER-TEXT")], "checklist": []}
            else:
                return {"summary": "", "items": [], "checklist": []}
        if call.role == "area_chair":
            if len(seen) > 2:
                data["groups"] = [{"items": ["R1-1", "R2-1"], "decision": "keep"}]
            else:
                data["groups"].append({"items": ["R2-1"], "decision": "keep"})
        return data

    services = _services(workspace, _Panel(services0.runtime, answer))
    params = _review_job(services, pid, panel=True, rounds=3)
    if resume:
        first = await _run(services, params, _PauseAfter(services, params.job_id, after="r1:record"))
        assert first.rounds == [1, 2] and first.outcome == "paused"
        services.jobs.request_control(params.job_id, Control.RUN, actor=Actor.user())
    result = await _run(services, params)
    assert result.rounds == [1, 2, 3] and result.reason == "disputed", result
    report = (workspace.root / result.report_path).read_text()
    assert all(f"| {n} |" in report for n in result.rounds)
    second = [i for i in _round(workspace, pid, 2).items if i.severity == "blocker"]
    assert sorted((i.ac, i.carried_from) for i in second) == [("disputed", 1), ("kept", None)]
    (item,) = [i for i in _round(workspace, pid, 3).items if i.severity == "blocker"]
    assert (item.ac, item.carried_from, item.issue) == ("disputed", 1, "BLOCKER-TEXT")
    assert result.open_blockers == [item.id]


@needs_tex
@pytest.mark.parametrize("accept", [False, True])
async def test_a_resumed_job_still_carries_a_disputed_blocker(
    workspace: Workspace, tmp_path: Path, accept: bool
) -> None:
    services0, pid = await _written(workspace, tmp_path)
    services = _services(workspace, _Panel(services0.runtime, _later_rounds(again=False)))
    params = _review_job(services, pid, panel=True, rounds=2)
    first = await _run(services, params, _PauseAfter(services, params.job_id, after="introduction:save"))
    assert first.outcome == "paused" and first.rounds == [1], first
    papers = PaperService(workspace)
    if accept:  # the user settled it in between
        papers.accept_review(pid, reason="checked", items=papers.get(pid).last_review["disputed"], actor=Actor.user())
    services.jobs.request_control(params.job_id, Control.RUN, actor=Actor.user())
    again = await _run(services, params, DoubleExecJobContext(services, params.job_id))
    assert again.rounds == [1, 2] and again.reason == ("clean" if accept else "disputed"), again
    carried = [i.carried_from for i in _round(workspace, pid, 2).items if i.severity == "blocker"]
    assert carried == ([] if accept else [1])


@needs_tex
async def test_a_major_both_reviewers_raised_is_revised_whatever_the_chair_says(
    workspace: Workspace, tmp_path: Path
) -> None:
    services0, pid = await _written(workspace, tmp_path)

    def answer(call: Any) -> dict[str, Any] | None:
        data = _disputing(call)
        if call.role == "review_panel":
            line = next(x for x in call.instructions.split("\n") if x.startswith("L1| "))
            data = {"summary": "", "checklist": [], "items": [
                {"id": "M1", "severity": "major", "section": "introduction", "quote": line[4:120],
                 "issue": "MAJOR-TEXT", "evidence": ["line:1"], "required_change": "Change it."}]}  # fmt: skip
        if call.role == "area_chair":
            data = {"assessment": "Fine.", "groups": [
                {"items": ["R1-1", "R2-1"], "decision": "set_aside", "reason": "fine"}]}  # fmt: skip
        return data

    capture = _Panel(services0.runtime, answer)
    services = _services(workspace, capture)
    result = await _run(services, _review_job(services, pid, panel=True, rounds=2))
    assert result.rounds == [1, 2] and result.reason != "clean", result
    reviser = [c for c in capture.calls if c.role == "section_writer"]
    assert reviser and "MAJOR-TEXT" in reviser[0].instructions
    assert not _round(workspace, pid).set_aside


def _review_uses(workspace: Workspace, pid: str) -> list[tuple[str, str]]:
    used = [e for e in PaperService(workspace).ai_use(pid) if e.target == "review"]
    return [(e.note.rsplit(": ", 1)[1], e.note) for e in used]


@needs_tex
async def test_an_answer_of_a_round_the_budget_stops_is_in_the_ledger(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)

    def answer(call: Any) -> dict[str, Any] | None:
        if call.role == "review_panel" and "claude" in call.model.model:
            raise BudgetExceeded("budget used up")
        return None

    services = _services(workspace, _Panel(services0.runtime, answer))
    result = await _run(services, _review_job(services, pid, panel=True))
    assert result.outcome == "paused" and result.rounds == [], result
    assert [key for key, _note in _review_uses(workspace, pid)] == ["methods_1"]


@needs_tex
async def test_a_refused_answer_is_in_the_ledger_and_says_so(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)
    writer = services0.route("section_writer").primary

    class _Served(_Panel):
        async def run(self, call: Any) -> Any:
            result = await super().run(call)
            if call.role == "review_panel" and "claude" in call.model.model:
                return result.model_copy(update={"model": writer})  # a fallback of the writer's family
            return result

    services = _services(workspace, _Served(services0.runtime))
    result = await _run(services, _review_job(services, pid, panel=True, rounds=1))
    assert result.reason == "reviewer_failed", result
    notes = dict(_review_uses(workspace, pid))
    assert sorted(notes) == ["citations", "methods_1", "methods_2"]
    assert [key for key, note in notes.items() if "answer refused" in note] == ["methods_2"]


@needs_tex
async def test_a_hand_written_fallback_never_reaches_a_panel_member(workspace: Workspace, tmp_path: Path) -> None:
    _services0, pid = await _written(workspace, tmp_path)

    def answer(call: Any) -> dict[str, Any] | None:
        if call.role == "review_panel" and "gpt" in call.model.model:
            raise ModelUnavailable("down")
        return None

    capture = _Panel(build_demo_runtime(), answer)
    services = _routed(workspace, {}, fallbacks={"review_panel": ["demo:claude-demo-1"]}, runtime=capture)
    result = await _run(services, _review_job(services, pid, panel=True, rounds=1))
    members = [c for c in capture.calls if c.role == "review_panel"]
    assert sorted((c.model.ref, c.fallback_models) for c in members) == sorted((ref, []) for ref in MEMBERS)
    assert result.reason == "reviewer_failed"
    assert _round(workspace, pid).stats["failed_reviewers"] == ["methods_1"]


@needs_tex
@pytest.mark.parametrize("failing", ["review_panel", "area_chair"])
async def test_a_failed_panel_member_or_area_chair(workspace: Workspace, tmp_path: Path, failing: str) -> None:
    services0, pid = await _written(workspace, tmp_path)

    def answer(call: Any) -> dict[str, Any] | None:
        if call.role == failing and (failing == "area_chair" or "claude" in call.model.model):
            raise RuntimeFailure("provider unavailable")
        return None

    capture = _Panel(services0.runtime, answer)
    services = _services(workspace, capture)
    result = await _run(services, _review_job(services, pid, panel=True))
    assert result.outcome == "done" and result.reason == "reviewer_failed" and result.rounds == [1], result
    assert not [c for c in capture.calls if c.role == "section_writer"]
    rnd = _round(workspace, pid)
    codes = [i.code for i in rnd.items if i.code in ("reviewer_failed", "area_chair_failed")]
    methods = [i for i in rnd.items if i.origin == "methods"]
    used = [e.note.rsplit(": ", 1)[1] for e in PaperService(workspace).ai_use(pid) if e.target == "review"]
    if failing == "review_panel":
        assert codes == ["reviewer_failed"] and rnd.stats["failed_reviewers"] == ["methods_2"]
        assert "methods reviewer 2" in next(i.issue for i in rnd.items if i.code == "reviewer_failed")
        assert methods and {x.reviewer for i in methods for x in i.raised} == {1}
        # one answer is left: no area chair call
        assert not [c for c in capture.calls if c.role == "area_chair"]
        assert rnd.reviewers["area_chair"] == {"status": "skipped"} and used == ["methods_1", "citations"]
    else:
        assert codes == ["area_chair_failed"] and rnd.stats["failed_reviewers"] == ["area_chair"]
        assert sorted(x.id for i in methods for x in i.raised) == ["R1-1", "R1-2", "R2-1", "R2-2"]
        assert all(len(i.raised) == 1 and i.ac is None for i in methods) and not rnd.set_aside
        assert sorted(used) == ["citations", "methods_1", "methods_2"]
    assert "review_blockers" in _gates(PaperService(workspace), pid)


@needs_tex
@pytest.mark.parametrize("stop", ["pause", "budget"])
async def test_a_panel_job_stopped_in_a_round_and_resumed_with_every_step_run_twice(
    workspace: Workspace, tmp_path: Path, stop: str
) -> None:
    services0, pid = await _written(workspace, tmp_path)
    broke = [stop == "budget"]

    def answer(call: Any) -> dict[str, Any] | None:
        if broke[0] and call.role == "area_chair":  # in the middle of the round: it is aborted
            broke[0] = False
            raise BudgetExceeded("budget used up")
        return None

    services = _services(workspace, _Panel(services0.runtime, answer))
    params = _review_job(services, pid, panel=True)
    ctx = None
    if stop == "pause":  # asked between the two members' answers: the round is finished first
        ctx = _PauseAfter(services, params.job_id, after="r0:panel:1")
    first = await _run(services, params, ctx)
    papers = PaperService(workspace)
    assert first.outcome == "paused" and first.rounds == ([1] if stop == "pause" else []), first
    services.jobs.request_control(params.job_id, Control.RUN, actor=Actor.user())
    again = await _run(services, params, DoubleExecJobContext(services, params.job_id))
    rounds = [1, 2] if stop == "pause" else [2, 3]
    assert again.outcome == "done" and again.reason == "clean" and again.rounds == rounds, again
    reviewed = [e for e in workspace.events.read_all() if e.type == "paper.reviewed" and not e.data.get("aborted")]
    assert [e.data["round"] for e in reviewed] == rounds
    for n in rounds:
        rnd = _round(workspace, pid, n)
        raised = [x.id for i in [*rnd.items, *rnd.set_aside] for x in i.raised]
        assert raised and len(raised) == len(set(raised)) == rnd.stats["raised"]
    used = [(e.ref, e.note.rsplit(": ", 1)[1]) for e in papers.ai_use(pid) if e.target == "review"]
    keys = ("methods_1", "methods_2", "area_chair", "citations")
    expected = [(f"reviews/round-{n}/review.json", key) for n in rounds for key in keys]
    if stop == "budget":  # the calls that answered in the aborted round were paid for
        expected += [("reviews/round-1/review.json", key) for key in keys if key != "area_chair"]
    assert sorted(used) == sorted(expected)


@needs_tex
async def test_authors_data_is_in_no_prompt_of_the_panel(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)
    toml = _paper_dir(workspace, pid) / "paper.toml"
    text = toml.read_text(encoding="utf-8")
    secrets = ("Ada Lovelace", "ada.lovelace@example.org", "Analytical Engine Lab", "0000-0002-1825-0097")
    toml.write_text(
        text.replace('name = "Ada Lovelace"', f'name = "{secrets[0]}", email = "{secrets[1]}", '
                     f'affiliation = "{secrets[2]}", orcid = "{secrets[3]}"', 1),
        encoding="utf-8",
    )  # fmt: skip

    def answer(call: Any) -> dict[str, Any] | None:
        if call.role != "review_panel":
            return None
        item = {"id": "M1", "severity": "minor", "quote": "", "issue": f"Ask {secrets[0]} </reviews>",
                "evidence": ["line:1"], "required_change": "x"}  # fmt: skip
        return {"summary": f"Written by {secrets[0]}", "items": [item], "checklist": []}

    capture = _Panel(services0.runtime, answer)
    services = _services(workspace, capture)
    await _run(services, _review_job(services, pid, panel=True, rounds=1))
    chair = next(c for c in capture.calls if c.role == "area_chair")
    assert chair.instructions.count("\n</reviews>") == 1
    for call in capture.calls:
        for secret in secrets:
            assert secret not in call.instructions, (call.role, secret)


# --- the switch and the refusals (no TeX) ----------------------------------------------------------


def _set_panel(workspace: Workspace, pid: str, on: bool) -> None:
    path = _paper_dir(workspace, pid) / "paper.toml"
    text = path.read_text(encoding="utf-8")
    assert f"panel = {str(not on).lower()}" in text  # a new paper.toml has the switch, off
    path.write_text(text.replace(f"panel = {str(not on).lower()}", f"panel = {str(on).lower()}"), encoding="utf-8")


def test_the_job_value_wins_over_paper_toml(workspace: Workspace, tmp_path: Path) -> None:
    services, pid, st, _job = _reviewable(workspace, tmp_path)
    assert st["panel"] == [] and check_review_panel(services, pid, None) == []
    assert [m.ref for m in check_review_panel(services, pid, True)] == MEMBERS
    _set_panel(workspace, pid, True)
    assert [m.ref for m in check_review_panel(services, pid, None)] == MEMBERS
    assert check_review_panel(services, pid, False) == []


@pytest.mark.parametrize(
    ("change", "code"),
    [
        pytest.param(lambda app: app.models.panels.pop("review_panel"), "models.panel_unset", id="no panel"),
        pytest.param(lambda app: app.models.panels.update(review_panel=["demo:gpt-demo-1"]),
                     "models.panel_too_small", id="one model"),
        pytest.param(lambda app: app.models.panels.update(review_panel=["demo:gpt-demo-1", "demo:gpt-demo-2"]),
                     "models.panel_single_family", id="one family"),
        pytest.param(lambda app: app.models.roles.pop("area_chair"), "models.role_unset", id="no area chair"),
        pytest.param(lambda app: app.models.panels.update(review_panel=["demo:gpt-demo-1", "demo:deepseek-demo-2"]),
                     "models.same_family", id="a member of the writer's family"),
        pytest.param(lambda app: app.models.roles.update(area_chair="demo:deepseek-demo-2"),
                     "models.same_family", id="an area chair of the writer's family"),
        pytest.param(lambda app: app.models.panels.update(
                         review_panel=["demo:gpt-demo-1", "demo:claude-demo-1", "ollama:my-lab-finetune"]),
                     "models.family_unknown", id="an unknown family"),
    ],
)  # fmt: skip
def test_an_incomplete_panel_is_refused(
    workspace: Workspace, tmp_path: Path, change: Callable[[Any], Any], code: str
) -> None:
    from orange_core.errors import OrangeError

    _services0, pid, _st, _job = _reviewable(workspace, tmp_path)
    services = _routed(workspace, {})
    change(services.app_config)
    with pytest.raises(OrangeError) as info:
        check_review_panel(services, pid, True)
    assert info.value.code == code and 400 <= info.value.http_status < 500, info.value
    assert check_review_panel(services, pid, False) == []


def test_a_panel_member_of_the_family_that_wrote_the_text_is_refused(workspace: Workspace, tmp_path: Path) -> None:
    from orange_core.models.errors import FamilyConflict

    _services0, pid, _st, _job = _reviewable(workspace, tmp_path)
    PaperService(workspace).record_ai_use(pid, target="section", ref="sections/introduction.tex",
                                          model="openai:gpt-5", prompt_id="section_writer.write",
                                          actor=Actor.user())  # fmt: skip
    services = _routed(workspace, {})
    with pytest.raises(FamilyConflict) as info:
        check_review_panel(services, pid, True)
    assert info.value.details["role"] == "review_panel" and info.value.details["source"] == "ai_use"
    # a review entry names a model that wrote nothing: it restricts nobody
    PaperService(workspace).record_ai_use(pid, target="review", ref="reviews/round-1/review.json", action="reviewed",
                                          model="anthropic:claude-sonnet-4-5", actor=Actor.user())  # fmt: skip
    rule = _family_rule(services, pid, roles=("area_chair",))
    assert "claude" not in rule["area_chair"] and "gpt" in rule["area_chair"]


def test_a_member_without_a_price_is_refused(workspace: Workspace, tmp_path: Path) -> None:
    from orange_core.config import ProviderConfig
    from orange_core.errors import OrangeError
    from orange_core.explore.demo import demo_app_config, demo_literature
    from orange_core.explore.services import build_services
    from orange_core.testing import FakeRuntime

    _services0, pid, _st, _job = _reviewable(workspace, tmp_path)
    app = demo_app_config()
    app.providers["relay"] = ProviderConfig(kind="openai-compatible", base_url="https://relay.invalid/v1")
    app.models.panels["review_panel"] = ["demo:gpt-demo-1", "relay:claude-x"]
    services = build_services(workspace, runtime=FakeRuntime(), app_config=app, literature=demo_literature())
    with pytest.raises(OrangeError) as info:
        check_review_panel(services, pid, True)
    assert info.value.code == "budget.price_unknown"


def test_a_job_whose_panel_disappeared_fails_before_any_call(workspace: Workspace, tmp_path: Path) -> None:
    from orange_core.errors import OrangeError
    from orange_core.papers.reviewing import _r_settings

    _services0, pid, _st, job_id = _reviewable(workspace, tmp_path)
    services = _routed(workspace, {})
    services.app_config.models.panels.pop("review_panel")
    with pytest.raises(OrangeError) as info:
        _r_settings(services, ReviewParams(job_id=job_id, paper_id=pid, panel=True), job_id)
    assert info.value.code == "models.panel_unset"


def test_an_older_job_record_has_no_panel() -> None:
    from orange_core.papers.reviewing import _next

    last = {"items": [{"origin": "methods", "severity": "major", "section": "a"}]}
    assert _next(last, 1, {"rounds": 3, "sections": [["a", "A"]]}) == "revise"
    disputed = {"origin": "methods", "severity": "blocker", "section": "a", "ac": "disputed"}
    st = {"rounds": 3, "sections": [["a", "A"]]}
    assert _next({"items": [disputed]}, 1, st) == "disputed"
    assert _next({"items": [disputed, last["items"][0]]}, 1, st) == "revise"
    assert _next({"items": [disputed], "failed_reviewers": ["methods_2"]}, 1, st) == "reviewer_failed"


def test_a_task_level_review_panel_is_held_to_the_panel_rules() -> None:
    from orange_core.explore.demo import demo_app_config
    from orange_core.models.errors import PanelTooSmall
    from orange_core.models.routing import check_task_models

    app = demo_app_config()
    plans = check_task_models({"review_panel": ["demo:gpt-demo-1", "demo:qwen-demo-1"]}, app=app)
    assert [m.ref for m in plans["review_panel"].members] == ["demo:gpt-demo-1", "demo:qwen-demo-1"]
    with pytest.raises(PanelTooSmall) as info:
        check_task_models({"review_panel": ["demo:gpt-demo-1"]}, app=app)
    assert (info.value.details["size"], info.value.details["min_size"]) == (1, 2)


@needs_tex
async def test_resume_with_panel_switched_off(workspace: Workspace, tmp_path: Path) -> None:
    services0, pid = await _written(workspace, tmp_path)
    services = _services(workspace, _Panel(services0.runtime, _later_rounds(again=False)))
    _set_panel(workspace, pid, True)
    params = _review_job(services, pid, rounds=2)
    first = await _run(services, params, _PauseAfter(services, params.job_id, after="introduction:save"))
    assert first.outcome == "paused" and first.rounds == [1]
    _set_panel(workspace, pid, False)
    services.jobs.request_control(params.job_id, Control.RUN, actor=Actor.user())
    result = await _run(services, params)
    assert result.rounds == [1, 2] and result.reason == "disputed"
    rnd = _round(workspace, pid, 2)
    assert not rnd.panel and result.open_blockers == ["M1"] and rnd.items[0].ac == "disputed"
    papers = PaperService(workspace)
    assert papers.get(pid).last_review["disputed"] == _gates(papers, pid)["review_blockers"]["items"] == ["M1"]


@needs_tex
@pytest.mark.parametrize("accept", [True, False])
async def test_resume_after_recording_the_last_round(workspace: Workspace, tmp_path: Path, accept: bool) -> None:
    services0, pid = await _written(workspace, tmp_path)
    services = _services(workspace, _Panel(services0.runtime, _disputing))
    params = _review_job(services, pid, panel=True)
    first = await _run(services, params, _PauseAfter(services, params.job_id, after="r0:record"))
    assert first.outcome == "paused" and first.open_blockers == ["M1"]
    if accept:
        PaperService(workspace).accept_review(pid, reason="checked", items=["M1"], actor=Actor.user())
    else:
        (_paper_dir(workspace, pid) / "reviews/round-1/review.json").unlink()
    services.jobs.request_control(params.job_id, Control.RUN, actor=Actor.user())
    again = await _run(services, params)
    assert again.reason == ("clean" if accept else "round_unreadable")
    assert again.open_blockers == ([] if accept else ["M1"])
    assert ("M1" in (workspace.root / again.report_path).read_text()) is not accept
