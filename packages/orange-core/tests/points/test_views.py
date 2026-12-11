"""Generated Markdown views and ``orange point sync`` (plan §5.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from orange_core.config import patch_config
from orange_core.events import Actor, NewEvent
from orange_core.points import PointNotFound, PointService
from orange_core.points.states import Action
from orange_core.points.views import (
    VIEW_FILES,
    PointViewMissing,
    has_unsynced_edits,
    parse_point_md,
    remove_views,
    render_views,
    slugify,
    subscribe_views,
    sync_from_markdown,
    views_dir,
    write_all_views,
    write_views,
)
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
