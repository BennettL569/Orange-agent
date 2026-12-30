"""Generated Markdown views and ``orange point sync`` (plan §5.1)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import patch_config
from orange_core.events import Actor, NewEvent
from orange_core.i18n import t
from orange_core.points import PointNotFound, PointService
from orange_core.points.model import (
    DimensionScore,
    EvidenceArm,
    EvidenceRun,
    EvidenceValue,
    ExperimentEvidence,
    ResearchPoint,
    card_digest,
)
from orange_core.points.states import Action, PointStatus
from orange_core.points.views import (
    VIEW_FILES,
    PointViewMissing,
    has_unsynced_edits,
    parse_point_md,
    remove_views,
    render_views,
    slugify,
    status_text,
    subscribe_views,
    sync_from_markdown,
    views_dir,
    write_all_views,
    write_views,
)
from orange_core.shared_types import Dimension, EvidenceType, Origin, RigorItem
from orange_core.workspace import Workspace

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))


def panel(value: float, evidence: str = "doi:10.1/x") -> dict[str, Any]:
    return {
        "value": value,
        "evidence": [evidence],
        "judges": [{"model": m, "family": f, "value": value} for m, f in PANEL],
    }


GOOD = {"N": panel(4), "S": panel(3), "F": panel(4), "V": panel(3), "C": panel(4)}


@pytest.fixture
def svc(workspace: Workspace) -> PointService:
    workspace.save_config(patch_config(workspace.config, {"points": {"verify_mode": "manual"}}))
    return PointService(workspace)


def edit_section(path: Path, name: str, new_body: str) -> None:
    text = path.read_text(encoding="utf-8")
    begin, end = f"<!-- orange:begin {name} -->\n", f"<!-- orange:end {name} -->"
    start = text.index(begin) + len(begin)
    stop = text.index(end)
    path.write_text(text[:start] + new_body + "\n" + text[stop:], encoding="utf-8")


# --- slugs ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Sparse Attention: A Study", "sparse-attention-a-study"),
        ("Café über naïve résumé", "cafe-uber-naive-resume"),
        ("  --Hello__World--  ", "hello-world"),
        ("GPT-4o vs. Llama 3.1 (8B)", "gpt-4o-vs-llama-3-1-8b"),
        ("one two three four five six seven eight nine ten", "one-two-three-four-five-six-seven-eight"),
        ("x" * 50, "x" * 40),
        ("基于扩散模型的医学图像分割", ""),
        ("Diffusion 模型 for segmentation", ""),
        ("한국어 제목", ""),
        ("", ""),
        ("!!!", ""),
    ],
)
def test_slugify(title: str, slug: str) -> None:
    assert slugify(title) == slug
    assert len(slugify(title)) <= 40


def test_directory_names(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("Sparse attention for long documents")
    assert views_dir(workspace, svc.get(p.id)).name == "P0001-sparse-attention-for-long-documents"
    q = svc.add_user_point("中文标题的研究点")
    assert views_dir(workspace, svc.get(q.id)).name == "P0002"


# --- rendering --------------------------------------------------------------------------------


def _rich_point(svc: PointService) -> str:
    p = svc.create_candidate(
        title="Graph transfer for molecules",
        problem="Molecule property prediction lacks labels.",
        hypothesis="Pretraining on citation graphs | transfers.",
        motivation="Cheap labels.",
        method="GIN + contrastive pretraining",
        claimed_delta="First transfer from citation graphs.",
        validation={"kind": "reasoning", "upgrade_experiment": "3-seed run on QM9 subset"},
        resources={"datasets": ["QM9"], "compute": "1 GPU-hour", "est_cost_cny": 8},
        risks=["negative transfer"],
        closest_work=[
            {
                "key": "doi:10.1/prior",
                "title": "Prior work",
                "year": 2024,
                "verified": True,
                "differences": {"data": "molecules only"},
            }
        ],
        scores=GOOD,
        provenance={"models": ["deepseek:deepseek-v3.2"], "search_queries": ["graph transfer molecules"]},
    )
    svc.record_scores(
        p.id,
        {
            "S": {
                "value": 3,
                "evidence": ["doi:10.1/y"],
                "judges": [
                    {"model": "a:1", "family": "a", "value": 2, "rationale": "niche"},
                    {"model": "b:1", "family": "b", "value": 4, "rationale": "broad"},
                    {"model": "a:2", "family": "a", "value": 3, "rationale": "fair"},
                ],
            }
        },
        rigor={"no_leakage": True, "fair_baseline": False},
    )
    svc.record_venue_verdicts(
        p.id,
        [
            {
                "target_id": "ccf-b",
                "level": "borderline",
                "gaps": ["3-seed ablation"],
                "confidence": "medium",
                "rationale": "close",
            }
        ],
    )
    svc.set_flag(p.id, "stale", True, "new_literature")
    return p.id


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_reasoning_check_and_earlier_rule(locale: str) -> None:
    reviews = [dict(model=f"{f}:1", family=f, passed=True, rationale=f"argument {f}") for f in ("a", "b")]
    point = ResearchPoint(
        id="P0001", title="Transfer", origin="agent", status="verified", evidence_type="reasoning",
        reasoning_reviews=reviews, validation={"upgrade_experiment": "Run with three seeds"},
    )
    old = render_views(point, locale)
    assert t("points.status_label.verified_reasoning", locale) in old["point.md"]
    assert t("points.review.earlier_rule", locale) in old["evidence.md"]
    assert t("points.review.earlier_rule_verify", locale) in old["evidence.md"]
    selected = render_views(point.model_copy(update={"status": PointStatus.SELECTED}), locale)["evidence.md"]
    assert t("points.review.earlier_rule", locale) in selected
    assert t("points.review.earlier_rule_verify", locale) not in selected
    passed = t("points.view.rigor_pass", locale)
    assert f"`a:1` (a): {passed} — argument a" in old["evidence.md"]
    assert t("points.review.earlier_rule", locale) not in render_views(
        point.model_copy(update={"evidence_type": EvidenceType.EXPERIMENT}), locale
    )["evidence.md"]

    check = {
        "rule": "defects-1", "outcome": "passed",
        "defects": [
            dict(id="D1", state="todo", severity="fatal", kind="test_cannot_tell", statement="Same arms",
                 proof="Arms share inputs", work_key="doi:10.1/test", quote="The inputs match",
                 raised_by=["a"], check=dict(model="b:1", family="b", verdict="does_not_hold",
                                             reasoning="Their operations differ")),
            dict(id="D2", state="todo", severity="fixable", kind="control", statement="Missing control",
                 raised_by=["b"], done=True, repair="Match budgets", note="future_note"),
        ],
        "counterexamples": [dict(family="b", effect="harmless", case="Empty graph")],
    }
    check["card_digest"] = card_digest(point)
    point = ResearchPoint.model_validate({**point.as_json(), "reasoning_check": check})
    files = render_views(point, locale)
    assert t("points.status_label.verified_reasoning_checked", locale, n=1) in files["point.md"]
    evidence = files["evidence.md"]
    assert t("points.review.earlier_rule", locale) not in evidence
    section = evidence.split("## " + t("points.review.heading", locale), 1)[1]
    assert t("points.review.outcome.passed", locale, n=1) in section
    assert t("points.review.limit", locale) in section and t("points.review.disputed", locale) in section
    assert t("points.review.raised_by", locale, families="a") in section
    assert t("points.review.second_opinion", locale, family="b") in section
    assert t("points.review.verdict.does_not_hold", locale) in section
    assert "- [ ] D1" in section and f"- [x] D2 ({t('points.review.kind.control', locale)}) Missing control" in section
    assert "future_note" in section and "points.review.note." not in section
    for text in ("Arms share inputs", "doi:10.1/test", "The inputs match", "Their operations differ",
                 "Match budgets", "argument a", "argument b", "Empty graph", "Run with three seeds"):
        assert text in section
    assert t("points.review.effect.harmless", locale) in section
    assert section.index("Same arms") < section.index("argument a") < section.index("Empty graph")
    assert f"(a): {passed}" not in section

    point.reasoning_check.defects[0].check.verdict = "repairable"
    evidence = render_views(point, locale)["evidence.md"]
    assert t("points.review.disputed_repairable", locale) in evidence
    assert t("points.review.disputed", locale) not in evidence

    # revised after this check and not checked again: the old result promises nothing about the new text
    revised = ResearchPoint.model_validate({
        **point.as_json(), "hypothesis": "Revised", "revisions": [dict(ts="2026-12-30T00:00:00Z", seq=9)],
    })
    files = render_views(revised, locale)
    promise = t("points.status_label.verified_reasoning_checked", locale, n=1)
    assert status_text(revised, locale) == t("points.status_label.verified_revision_unchecked", locale)
    assert not any(promise in text for text in files.values())
    assert t("points.review.outcome.passed", locale, n=1) not in files["evidence.md"]
    again = t("points.review.outdated_verify", locale)
    assert again in files["evidence.md"]
    failed = revised.reasoning_check.model_copy(update={"outcome": "failed"})
    rejected = revised.model_copy(update={"status": PointStatus.REJECTED, "reasoning_check": failed})
    evidence = render_views(rejected, locale)["evidence.md"]
    assert again in evidence and t("points.review.outcome.failed", locale) in evidence
    # queued again, for example paused by the budget between the revision and its check
    waiting = rejected.model_copy(update={"status": PointStatus.QUEUED})
    evidence = render_views(waiting, locale)["evidence.md"]
    assert t("points.review.outdated", locale) in evidence and again not in evidence
    waiting.hypothesis = point.hypothesis
    assert t("points.review.waiting", locale) in render_views(waiting, locale)["evidence.md"]

    # the same for an edit by the user, also when the point is already selected; the flags do not matter
    edited = point.model_copy(deep=True)
    edited.claimed_delta = "First to transfer"
    files = render_views(edited, locale)
    assert status_text(edited, locale) == t("points.status_label.verified_revision_unchecked", locale)
    assert not any(promise in text for text in files.values()) and again in files["evidence.md"]
    edited.status = PointStatus.SELECTED
    evidence = render_views(edited, locale)["evidence.md"]
    assert t("points.review.outdated", locale) in evidence and again not in evidence and promise not in evidence
    edited.claimed_delta = f" {point.claimed_delta} "  # back to the text that was judged
    edited.flags.stale, edited.flags.stale_reasons = True, ["edited_after_verification"]
    assert promise in render_views(edited, locale)["evidence.md"]
    point.evidence_type = EvidenceType.EXPERIMENT
    assert t("points.status_label.verified_experiment", locale) in render_views(point, locale)["point.md"]


@pytest.mark.parametrize("name", ["outdated", "earlier_rule"])
def test_note_on_a_check_is_one_text_in_every_language(name: str) -> None:
    """No surface puts two sentences together: Chinese has no space between them."""
    for locale in ("en", "zh-CN"):
        whole, first = (t(f"points.review.{name}{again}", locale) for again in ("_verify", ""))
        assert whole.startswith(first) and len(whole) > len(first)
        assert whole[len(first)].isspace() == (locale == "en")


@pytest.mark.parametrize(("locale", "text"), [("en", "checked by reasoning only"), ("zh-CN", "只按推理检查")])
def test_reason_of_a_reasoning_check_does_not_say_verified(locale: str, text: str) -> None:
    assert t("explore.reason.mve_fallback_reasoning", locale).startswith(text)


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_unresolved_defects_and_revision_history(locale: str) -> None:
    first = dict(id="D1", severity="fatal", kind="already_done", state="fatal", statement="Already published",
                 raised_by=["a", "b"], note="raised_by_two")
    second = dict(id="D2", severity="fatal", kind="other", state="undecided", statement="Ambiguous threshold",
                  raised_by=["a"], check=dict(model="b:1", family="b", verdict="failed"))
    prior = dict(rule="defects-1", outcome="failed", defects=[first, second])
    point = ResearchPoint(
        id="P0002", origin="agent", title="Test", status="inconclusive",
        reasoning_check=dict(rule="defects-1", outcome="undecided", defects=[second]),
        revisions=[dict(check=prior, ts=datetime(2026, 12, 1, tzinfo=UTC))],
    )
    files = render_views(point, locale)
    evidence, critique = files["evidence.md"], files["critique.md"]
    assert t("points.review.outcome.undecided", locale) in evidence
    assert t("points.review.group.undecided", locale) in evidence
    assert t("points.review.verdict.failed", locale) in evidence
    assert t("points.review.none_to_fix", locale) in evidence
    assert "- D2" in evidence and "[ ] D2" not in evidence and "Already published" not in evidence
    assert "- D1" in critique and "[ ] D1" not in critique
    assert t("points.review.note.raised_by_two", locale) in critique
    assert critique.index("Already published") < critique.index("Ambiguous threshold")


def test_render_views_en(svc: PointService, workspace: Workspace) -> None:
    pid = _rich_point(svc)
    point = svc.get(pid)
    files = render_views(point, "en")
    assert set(files) == set(VIEW_FILES)
    for name, text in files.items():
        first, second = text.splitlines()[:2]
        assert first.startswith(f"<!-- orange:generated id={pid} revision={point.revision} file={name}")
        assert second.startswith("<!-- Generated by Orange")
    md = files["point.md"]
    assert "orange point sync P0001" in md
    assert "<!-- orange:begin title -->\n# Graph transfer for molecules\n<!-- orange:end title -->" in md
    assert "## Problem" in md and "Molecule property prediction lacks labels." in md
    assert "**Status:** Candidate" in md and "**Flags:** Needs re-checking" in md
    assert "Doable, with clear gaps" in md and "Close the gap “3-seed ablation” to reach ccf-b." in md
    assert "| Significance | 3 | ███░░ | ±2 ⚠ needs human review |" in md
    ev = files["evidence.md"]
    assert "Prior work (`doi:10.1/prior`) | 2024" in ev and "data: molecules only" in ev
    assert "### Novelty — 4/5\n\n> No close work found after searching ≥3 sources" in ev
    assert "- doi:10.1/x" in ev
    assert "- [x] No data leakage — pass" in ev and "- [ ] Fair baseline — fail" in ev
    assert "3-seed run on QM9 subset" in ev and "`deepseek:deepseek-v3.2`" in ev
    crit = files["critique.md"]
    assert "`a:1` (a) 2: niche" in crit and "a colliding new paper appeared" in crit
    assert "| — | Candidate | Created | agent:explorer |" in crit
    assert "| Candidate | Candidate | Created" not in crit
    venue = files["venue-fit.md"]
    assert "| ccf-b | Borderline | 1 | Medium | ±0 |" in venue and "- 3-seed ablation" in venue
    assert "not acceptance probabilities" in venue


def test_one_reason_for_all_scores_is_printed_once(svc: PointService) -> None:
    def scores(reasons: dict[str, str]) -> dict[str, Any]:
        judges = [
            {"model": "a:1", "family": "a", "value": 3, "rationale": "sound but narrow"},
            {"model": "b:1", "family": "b", "value": 4},
        ]
        return {
            dim: {"value": 3, "evidence": ["x"], "judges": [*judges, {"model": "c:1", "family": "c", "value": 3, "rationale": why}]}
            for dim, why in reasons.items()
        }

    pid = _rich_point(svc)
    svc.record_scores(pid, scores({d: f"reason {d}" for d in "NSFVC"}))
    crit = render_views(svc.get(pid), "en")["critique.md"]
    assert crit.count("sound but narrow") == 1 and "- `a:1` (a): sound but narrow" in crit
    assert crit.count("- `a:1` (a) 3\n") == 5
    assert "- `b:1` (b) 4\n" in crit
    assert all(f"- `c:1` (c) 3: reason {d}" in crit for d in "NSFVC")


def test_render_escapes_table_cells(svc: PointService) -> None:
    pid = _rich_point(svc)
    md = render_views(svc.get(pid), "en")["point.md"]
    # hypothesis is free text inside its section (not a table): kept verbatim
    assert "Pretraining on citation graphs | transfers." in md


def test_render_views_zh(svc: PointService, workspace: Workspace) -> None:
    pid = _rich_point(svc)
    files = render_views(svc.get(pid), "zh-CN")
    assert files["point.md"].splitlines()[1].startswith("<!-- 此文件由 Orange 根据工作空间事件日志生成")
    assert "## 问题" in files["point.md"]
    assert "- **状态：**候选" in files["point.md"] and "**状态:**" not in files["point.md"]
    assert "补上“3-seed ablation”后，可以冲 ccf-b。" in files["point.md"]
    assert "不是录用概率" in files["venue-fit.md"]


def test_write_views_uses_workspace_locale(svc: PointService, workspace: Workspace) -> None:
    workspace.save_config(patch_config(workspace.config, {"locale": {"ui_locale": "zh-CN"}}))
    p = svc.add_user_point("Idea")
    written = write_views(workspace, p.id)
    assert "## 问题" in (written.directory / "point.md").read_text(encoding="utf-8")


def test_verified_reasoning_label(svc: PointService) -> None:
    p = svc.create_candidate(title="t", scores=GOOD)
    svc.transition(p.id, Action.ENQUEUE)
    svc.transition(p.id, Action.START_VERIFY)
    svc.finish_verification(p.id, "verified", evidence_type="reasoning", upgrade_experiment="3-seed run")
    assert "**Status:** Verified (reasoning)" in render_views(svc.get(p.id), "en")["point.md"]
    assert "已验证（推理）" in render_views(svc.get(p.id), "zh-CN")["point.md"]


# --- writing ----------------------------------------------------------------------------------


def test_write_views_and_idempotence(svc: PointService, workspace: Workspace) -> None:
    pid = _rich_point(svc)
    first = write_views(workspace, pid)
    assert [f.name for f in first.files] == list(VIEW_FILES)
    assert first.directory == workspace.paths.points / "P0001-graph-transfer-for-molecules"
    assert write_views(workspace, pid).files == []
    svc.pin(pid)
    assert [f.name for f in write_views(workspace, pid).files] == list(VIEW_FILES)  # revision changed
    with pytest.raises(PointNotFound):
        write_views(workspace, "P0404")


def test_write_all_views(svc: PointService, workspace: Workspace) -> None:
    a = svc.add_user_point("a")
    b = svc.add_user_point("b")
    svc.archive(b.id)
    written = write_all_views(workspace)
    assert sorted(w.directory.name for w in written) == ["P0001-a", "P0002-b"]
    assert a.id in (written[0].directory.name + written[1].directory.name)


def test_unsynced_edits_are_preserved(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea")
    path = write_views(workspace, p.id).directory / "point.md"
    assert not has_unsynced_edits(path)
    edit_section(path, "problem", "my edited problem")
    assert has_unsynced_edits(path)
    svc.pin(p.id)
    result = write_views(workspace, p.id)
    assert result.kept_point_md and path not in result.files
    assert "my edited problem" in path.read_text(encoding="utf-8")
    forced = write_views(workspace, p.id, force=True)
    assert path in forced.files and "my edited problem" not in path.read_text(encoding="utf-8")
    assert not has_unsynced_edits(path.parent / "missing.md")


def test_remove_views_only_touches_generated_files(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea")
    directory = write_views(workspace, p.id).directory
    notes = directory / "my-notes.md"
    notes.write_text("mine", encoding="utf-8")
    assert remove_views(workspace, p.id)
    assert notes.exists() and not (directory / "point.md").exists()
    assert not remove_views(workspace, p.id)
    notes.unlink()
    write_views(workspace, p.id)
    assert remove_views(workspace, svc.get(p.id)) and not directory.exists()


def test_subscribe_views_keeps_files_current(svc: PointService, workspace: Workspace) -> None:
    unsubscribe = subscribe_views(workspace)
    try:
        p = svc.add_user_point("Live idea")
        path = workspace.paths.points / "P0001-live-idea" / "point.md"
        assert path.exists()
        workspace.commit(
            NewEvent(
                type="question.created",
                actor=Actor.agent("x"),
                subject="Q0001",
                data={
                    "display_id": "Q0001",
                    "blocking": True,
                    "point_id": p.id,
                    "text": "Input?",
                    "why": "",
                    "options": [],
                    "category": "other",
                    "asked_by": "x",
                    "ask_policy": "balanced",
                },
            )
        )
        assert "Needs your input" in path.read_text(encoding="utf-8")
        workspace.commit(
            NewEvent(
                type="question.answered",
                actor=Actor.user(),
                subject="Q0001",
                data={"answer": "a", "answered_by": "user", "job_ids": [], "blocking": True},
            )
        )
        assert "Needs your input" not in path.read_text(encoding="utf-8")
        svc.archive(p.id)
        svc.purge(p.id, remove_files=False)
        assert not path.exists()
    finally:
        unsubscribe()


def test_unsubscribe_views_drops_the_composites_resolver(tmp_path: Path, orange_home: Path) -> None:
    """The resolver (a bound ``PointService.composites``) holds the workspace: the unsubscribe function
    removes it, so a closed workspace is not kept alive by the module-level registry."""
    import gc
    import weakref

    from orange_core.points import views
    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "other", name="Other workspace", git=False, strict_reducers=True)
    unsubscribe = subscribe_views(ws, composites=PointService(ws).composites)
    assert ws in views._COMPOSITES
    unsubscribe()
    assert ws not in views._COMPOSITES

    # an older subscription's unsubscribe leaves a resolver registered after it alone
    old = subscribe_views(ws, composites=PointService(ws).composites)
    newer = PointService(ws).composites
    views.set_composites_resolver(ws, newer)
    old()
    assert views._COMPOSITES.get(ws) is newer
    views.set_composites_resolver(ws, None)

    unsubscribe = subscribe_views(ws, composites=PointService(ws).composites)
    unsubscribe()
    ws.close()
    ref = weakref.ref(ws)
    del ws, unsubscribe, old, newer
    gc.collect()
    assert ref() is None  # nothing keeps the closed workspace alive


# --- sync -------------------------------------------------------------------------------------


def test_parse_point_md(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("Idea title\nsecond line", hypothesis="H1")
    text = render_views(svc.get(p.id))["point.md"]
    header, fields = parse_point_md(text)
    assert header is not None and header.id == p.id and header.revision == p.revision
    assert set(header.hashes) == {"title", "problem", "hypothesis", "motivation", "method"}
    assert fields == {
        "title": "Idea title",
        "problem": "Idea title\nsecond line",
        "hypothesis": "H1",
        "motivation": "",
        "method": "",
    }


def test_sync_without_changes(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea")
    with pytest.raises(PointViewMissing):
        sync_from_markdown(workspace, p.id)
    write_views(workspace, p.id)
    result = sync_from_markdown(workspace, p.id)
    assert result.patch == {} and result.conflicts == [] and result.clean
    assert result.view_revision == result.current_revision == p.revision
    with pytest.raises(PointNotFound):
        sync_from_markdown(workspace, "P0404")


def test_sync_imports_edits(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea")
    path = write_views(workspace, p.id).directory / "point.md"
    edit_section(path, "title", "#  A better title  ")
    edit_section(path, "hypothesis", "Falsifiable claim.   \n\n")
    edit_section(path, "method", "Step 1\nStep 2")
    result = sync_from_markdown(workspace, p.id)
    assert result.patch == {
        "title": "A better title",
        "hypothesis": "Falsifiable claim.",
        "method": "Step 1\nStep 2",
    }
    assert result.conflicts == []
    applied = svc.sync_view(p.id)
    assert applied.patch == result.patch
    point = svc.get(p.id)
    assert (point.title, point.hypothesis, point.method) == (
        "A better title",
        "Falsifiable claim.",
        "Step 1\nStep 2",
    )
    # the view was rewritten from the new revision: nothing left to sync
    assert not has_unsynced_edits(path)
    assert sync_from_markdown(workspace, p.id).patch == {}
    assert f"revision={point.revision}" in path.read_text(encoding="utf-8").splitlines()[0]


def test_sync_detects_conflicts(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea", hypothesis="original")
    path = write_views(workspace, p.id).directory / "point.md"
    edit_section(path, "hypothesis", "file version")
    edit_section(path, "motivation", "new motivation")
    point = svc.edit(p.id, {"hypothesis": "board version"}, expected_revision=p.revision)
    result = sync_from_markdown(workspace, p.id)
    assert result.view_revision == p.revision and result.current_revision == point.revision
    assert [(c.field, c.file_value, c.current_value) for c in result.conflicts] == [
        ("hypothesis", "file version", "board version")
    ]
    assert result.patch == {"motivation": "new motivation"}  # untouched on the board: safe
    assert not result.clean
    before = svc.get(p.id).revision
    svc.sync_view(p.id)
    assert svc.get(p.id).revision == before  # nothing applied while conflicts exist


def test_sync_ignores_stale_views(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea", hypothesis="original")
    write_views(workspace, p.id)
    svc.edit(p.id, {"hypothesis": "changed on the board"}, expected_revision=p.revision)
    result = sync_from_markdown(workspace, p.id)
    assert result.patch == {} and result.conflicts == []


def test_sync_same_value_is_not_a_conflict(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea", hypothesis="original")
    path = write_views(workspace, p.id).directory / "point.md"
    edit_section(path, "hypothesis", "agreed")
    svc.edit(p.id, {"hypothesis": "agreed"}, expected_revision=p.revision)
    result = sync_from_markdown(workspace, p.id)
    assert result.patch == {} and result.conflicts == []


def test_sync_without_header_or_markers(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea", hypothesis="original")
    path = write_views(workspace, p.id).directory / "point.md"
    edit_section(path, "hypothesis", "edited")
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")  # header removed
    result = sync_from_markdown(workspace, p.id)
    assert result.view_revision is None
    assert [c.field for c in result.conflicts] == ["hypothesis"]
    text = path.read_text(encoding="utf-8")
    text = text.replace("<!-- orange:begin method -->\n", "").replace("<!-- orange:end method -->\n", "")
    path.write_text(text, encoding="utf-8")
    assert sync_from_markdown(workspace, p.id).missing_fields == ["method"]


def test_sync_never_imports_an_empty_title(svc: PointService, workspace: Workspace) -> None:
    p = svc.add_user_point("idea")
    path = write_views(workspace, p.id).directory / "point.md"
    edit_section(path, "title", "#")
    assert sync_from_markdown(workspace, p.id).patch == {}


# --- experiment evidence views (design §8.5, test 20) -------------------------------------------


def _evidence_point(void: bool = False) -> ResearchPoint:
    evidence = ExperimentEvidence(
        metric="acc",
        better="higher",
        split="test",
        unit="%",
        runs=[
            EvidenceRun(run_id="R0001", experiment_id="E0001", arm="method", used=True),
            EvidenceRun(run_id="R0002", experiment_id="E0001", arm="baseline", used=True),
            EvidenceRun(run_id="R0003", experiment_id="E0001", arm="ablation", used=False, reason="metric_missing"),
        ],
        values=[
            EvidenceValue(run_id="R0001", entry_id="led_1", seed=1, value=0.9),
            EvidenceValue(run_id="R0001", entry_id="led_2", seed=2, value=0.95),
            EvidenceValue(run_id="R0001", entry_id="led_3", seed=3, value=1.0),
            EvidenceValue(run_id="R0002", entry_id="led_4", seed=1, value=0.5),
            EvidenceValue(run_id="R0002", entry_id="led_5", seed=2, value=0.55),
            EvidenceValue(run_id="R0002", entry_id="led_6", seed=3, value=0.6),
        ],
        method=EvidenceArm(seeds=[1, 2, 3], n=3, mean=0.95, std=0.05),
        baseline=EvidenceArm(seeds=[1, 2, 3], n=3, mean=0.55, std=0.05),
        difference=0.4,
        paired=True,
        stable=True,
        p_value=0.25,
        seeds=3,
        e_score=3,
        reason="stable",
        notes=["seed_repeated"],
        rule_version="experiment-evidence-1",
        rigor={item: True for item in RigorItem},
        rigor_notes={RigorItem.NO_LEAKAGE: "train | test\nkept separate"},
        recorded_by=Actor.user("web"),
        recorded_at=datetime(2026, 12, 1, 12, tzinfo=UTC),
        recorded_seq=5,
        void_runs=["R0001"] if void else [],
    )
    return ResearchPoint(
        id="P0001",
        origin=Origin.USER,
        title="Sparse attention",
        status=PointStatus.VERIFIED,
        evidence_type=EvidenceType.EXPERIMENT,
        rubric_version="rubric-1",
        scores={Dimension.N: DimensionScore(value=3), Dimension.E: DimensionScore(value=3)},
        rigor=evidence.rigor,
        experiment_evidence=evidence,
    )


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_evidence_views_show_runs_seeds_rule_version_statement_and_void(locale: str) -> None:
    files = render_views(_evidence_point(), locale)
    for name in ("point.md", "evidence.md"):
        text = files[name]
        assert "R0001" in text and "R0002" in text and "R0003" in text  # the named runs
        if locale == "en":
            assert "Method: seeds 1, 2, 3; mean 0.95; standard deviation 0.05" in text
            assert "Baseline: seeds 1, 2, 3; mean 0.55; standard deviation 0.05" in text
            assert "`R0001` — used" in text and "`R0001` — yes" not in text
        else:
            assert "方法：种子 1, 2, 3；均值 0.95；标准差 0.05" in text
            assert "基线：种子 1, 2, 3；均值 0.55；标准差 0.05" in text
            assert "`R0001` — 已使用" in text and "`R0001` — 是" not in text
        assert "p = 0.25" in text
        assert "experiment-evidence-1" in text  # rule version
        assert "2026-12-01" in text  # recording date
    ev = files["evidence.md"]
    item = "No data leakage" if locale == "en" else "没有数据泄漏"
    line = next(line for line in ev.splitlines() if item in line)
    assert r"train \| test kept separate" in line
    if locale == "en":
        assert "## Experiment evidence" in files["point.md"] and "## Experiment evidence" in ev
        assert "Your statement, 2026-12-01" in ev
        assert "The method beats the baseline consistently." in ev  # E explanation, not the anchor
        assert "does not have this metric" in ev  # excluded ablation run reason
    else:
        assert "## 实验证据" in files["point.md"] and "## 实验证据" in ev
        assert "这是你在 2026-12-01 做出的声明" in ev
        assert "方法稳定优于基线。" in ev
        assert "没有这个指标" in ev
    # a voided used run shows the void warning in both files
    void_files = render_views(_evidence_point(void=True), locale)
    for name in ("point.md", "evidence.md"):
        text = void_files[name]
        if locale == "en":
            assert "No longer valid: R0001 was voided." in text
        else:
            assert "证据已失效：R0001 已作废。" in text


def test_evidence_statistics_precision_and_missing_values() -> None:
    p = _evidence_point()
    ev = p.experiment_evidence
    assert ev is not None
    ev.method.mean, ev.method.std = 0.912345, 0.00123456
    ev.baseline = EvidenceArm(seeds=[], n=0, mean=None, std=None)
    ev.p_value = None
    text = render_views(p, "en")["point.md"]
    assert "mean 0.9123; standard deviation 0.001235" in text
    assert "Baseline: seeds —; mean —; standard deviation —" in text
    assert "p = " not in text


def test_evidence_block_is_outside_the_editable_markers() -> None:
    point = _evidence_point()
    text = render_views(point, "en")["point.md"]
    _header, fields = parse_point_md(text)
    assert set(fields) == {"title", "problem", "hypothesis", "motivation", "method"}
    assert "## Experiment evidence" in text
    # the evidence block is not an editable section, so syncing never imports it
    assert "experiment_evidence" not in fields


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_critique_md_renders_revisions(svc: PointService, locale: str) -> None:
    pid = _rich_point(svc)
    svc.update_fields(
        pid,
        {
            "hypothesis": "Restarted Arnoldi lowers spectral error on non-symmetric advection-diffusion operators.",
            "revisions": [
                {
                    "previous": {
                        "hypothesis": "Lanczos reduces spectral error on all PDE operators.",
                        "method": "Apply symmetric Lanczos directly.",
                    },
                    "reviews": [
                        {
                            "model": "openai:gpt-5",
                            "family": "gpt",
                            "passed": False,
                            "rationale": "Lanczos needs a symmetric operator.",
                        }
                    ],
                    "changes": [
                        {
                            "objection": "Lanczos needs a symmetric operator.",
                            "response": "Switched to restarted Arnoldi and narrowed to non-symmetric advection-diffusion.",
                        }
                    ],
                    "model": "deepseek:deepseek-v3.2",
                    "ts": "2026-12-27T12:00:00Z",
                }
            ],
        },
        actor=Actor.agent("explorer"),
    )
    crit = render_views(svc.get(pid), locale)["critique.md"]
    if locale == "en":
        assert "## Revisions" in crit
        assert "Revised once after the review." in crit
        assert "**Earlier hypothesis:**" in crit
    else:
        assert "## 修订记录" in crit
        assert "评审后修订了一次。" in crit
        assert "**修订前的假设：**" in crit
    assert "deepseek:deepseek-v3.2" in crit
    assert "Lanczos needs a symmetric operator." in crit
    assert "Switched to restarted Arnoldi" in crit
    assert "Lanczos reduces spectral error on all PDE operators." in crit

