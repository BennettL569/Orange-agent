"""The sheet to read, print or hand on (``orange_core.plans.sheet``)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from orange_core.clock import frozen_clock
from orange_core.plans import PlanService, PlanVersionNotFound
from orange_core.points.service import PointService
from orange_core.workspace import Workspace

from .example_plan import PLAN, TITLE, add_point, lock, plan


def _headings(text: str) -> list[str]:
    return [line[3:] for line in text.splitlines() if line.startswith("## ")]


def test_the_sheet_has_everything_in_order(workspace: Workspace) -> None:
    pid = add_point(workspace)
    full = plan(budget="1 GPU", limits="One dataset only.")
    with frozen_clock(datetime(2027, 1, 1, 9, 12, 40, tzinfo=UTC)):
        locked = lock(workspace, pid, full)
    service = PlanService(workspace)
    name, text = service.export(pid, locale="en")
    assert name == f"{pid}-plan-v1.md" and text.startswith(f"# Experiment plan: {TITLE}\n")
    assert _headings(text) == [
        "Hypothesis", "What to do", "What to run", "Metrics", "What counts as success", "When to stop", "Budget",
        "What the result will not show", "How to hand in the results", "Changes during the work",
    ]  # fmt: skip
    local = locked.versions[0].locked_at.astimezone()
    assert f"- Locked: {local:%Y-%m-%d %H:%M} (UTC" in text and locked.versions[0].sha256 in text
    assert "DRAFT" not in text
    assert "Use the same seeds in every row, for example 1, 2, 3." in text
    call = '`write_run_json(..., plan="method", dataset="CIFAR-100")`'
    assert f"| Our method | CIFAR-100 | [ ] [ ] [ ] | {call} |" in text
    assert '| Ablation: without the gate | any | [ ] | `write_run_json(..., plan="without the gate")` |' in text
    assert "- peak memory: lower is better; GB, training" in text
    assert '`"labels": {"plan": "method", "dataset": "CIFAR-100"}`' in text
    assert str(workspace.root) not in text and str(workspace.root.parent) not in text


def test_the_sheet_in_chinese(workspace: Workspace) -> None:
    pid = add_point(workspace)
    lock(workspace, pid)
    text = PlanService(workspace).export(pid, locale="zh-CN")[1]
    assert _headings(text) == [
        "假设", "具体做法", "要做的运行", "指标", "怎样算成功", "什么时候停止", "结果怎么交", "过程中的改动",
    ]  # fmt: skip
    assert "各行使用相同的随机种子，例如 1、2、3。" in text and "| 日期 | 改了什么 | 原因 |" in text
    # a script never needs a Chinese string
    assert '| 本文方法 | CIFAR-100 | [ ] [ ] [ ] | `write_run_json(..., plan="method", dataset="CIFAR-100")` |' in text


@pytest.mark.parametrize(("locale", "mark"), [("en", "DRAFT, not locked"), ("zh-CN", "草稿，尚未定稿")])
def test_a_draft_says_so_and_shows_what_is_open(workspace: Workspace, locale: str, mark: str) -> None:
    pid = add_point(workspace)
    service = PlanService(workspace)
    name, text = service.export(pid, locale=locale)  # nothing written yet: what the card says
    assert name == f"{pid}-plan-draft.md" and f"**{mark}**" in text
    assert text.count("(not filled in yet)" if locale == "en" else "（还没有填写）") >= 4
    service.save_draft(pid, {"metrics": [{"name": "accuracy"}], "seeds": "none"}, draft_seq=0)
    text = service.export(pid, locale=locale)[1]
    assert "accuracy" in text and "SHA-256" not in text
    with pytest.raises(PlanVersionNotFound):
        service.export(pid, version=1)


def test_a_later_draft_does_not_replace_the_locked_sheet(workspace: Workspace) -> None:
    pid = add_point(workspace)
    service = PlanService(workspace)
    lock(workspace, pid)
    lock(workspace, pid, plan(seeds=12), reason="a reviewer\nasked")
    assert service.export(pid, draft=True) == service.export(pid)  # no draft: the locked sheet, not marked as one
    service.save_draft(pid, plan(seeds=5), draft_seq=service.get(pid).draft_seq)
    text = service.export(pid, locale="en")[1]
    assert "- Version: 2" in text and "- Why this version: a reviewer asked" in text
    assert "| 12 × [ ] |" in text and "1, 2, ..., 12" in text
    old = service.export(pid, version=1, locale="en")[1]
    assert "[ ] [ ] [ ] |" in old
    # contract.yaml is another version by now: the checksum names the file it belongs to
    sha256 = service.version(pid, 1).sha256
    assert f"- Checksum (SHA-256 of contract-v1.yaml): `{sha256}`" in old
    name, draft = service.export(pid, draft=True, locale="en")
    assert name.endswith("-draft.md") and "DRAFT" in draft and "| [ ] [ ] [ ] [ ] [ ] |" in draft


def test_the_hypothesis_of_the_card_is_shown_when_it_is_another_one(workspace: Workspace) -> None:
    pid = add_point(workspace)
    card = PointService(workspace)
    service = PlanService(workspace)
    card.update_fields(pid, {"hypothesis": f"{PLAN['hypothesis']}\n", "method": "Top-k keys."})
    lock(workspace, pid)
    assert "on the card" not in service.export(pid, locale="en")[1]
    card.update_fields(pid, {"hypothesis": "Sparse loses at most two points."})
    lock(workspace, pid, reason="the card says it differently now")
    text = service.export(pid, locale="en")[1]
    assert f"## Hypothesis\n\n{PLAN['hypothesis']}\n" in text
    assert "## Hypothesis on the card of the research point\n\nSparse loses at most two points.\n" in text
    assert "## Method\n\nTop-k keys.\n" in text
    assert "## 研究点卡片里的假设" in service.export(pid, locale="zh-CN")[1]
    assert "card_hypothesis: Sparse loses at most two points.\n" in service.version(pid).contract
    assert "card_hypothesis" not in service.version(pid, 1).contract


def test_special_characters_do_not_break_the_table(workspace: Workspace) -> None:
    pid = add_point(workspace, "A | B")
    content = plan(
        baselines=[{"name": 'say "a|b" \\ `c`', "note": "line one\nline | two"}],
        datasets=[{"name": "D1"}, {"name": "D2"}],
        seeds="none",
        ablations=[],
    )
    lock(workspace, pid, content)
    text = PlanService(workspace).export(pid, locale="en")[1]
    assert "Nothing is random: one finished run per row is enough." in text
    rows = [line for line in text.splitlines() if line.startswith("| say")]
    assert rows == [
        '| say "a\\|b" \\ `c` (line one line \\| two) | D1 | [ ] | '
        '`` write_run_json(..., plan="say \\"a\\|b\\" \\\\ `c`", dataset="D1") `` |',
        '| say "a\\|b" \\ `c` | D2 | [ ] | '
        '`` write_run_json(..., plan="say \\"a\\|b\\" \\\\ `c`", dataset="D2") `` |',
    ]


def test_a_plan_without_ablations_or_steps_has_no_empty_sections(workspace: Workspace) -> None:
    pid = add_point(workspace)
    content = {k: v for k, v in PLAN.items() if k not in ("ablations", "steps")}
    lock(workspace, pid, content)
    text = PlanService(workspace).export(pid, locale="en")[1]
    assert "What to do" not in text and "Ablation" not in text and "Budget" not in text
