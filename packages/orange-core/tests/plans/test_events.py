"""The slice ``plans``: replay, payloads it cannot use, a deleted point, a rollback."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

import pytest
from orange_core.events import Actor, NewEvent
from orange_core.history import list_snapshots, rollback
from orange_core.plans import PlanService
from orange_core.plans.files import subscribe_plan_files
from orange_core.points.service import PointService
from orange_core.snapshots import snapshot
from orange_core.workspace import Workspace, init_workspace, open_workspace

from .example_plan import PLAN, add_point, bring_run, lock, plan

USER = Actor.user("cli")


def test_replay_gives_the_same_state(workspace: Workspace, tmp_path: Path) -> None:
    pid = add_point(workspace)
    rid = bring_run(workspace, tmp_path / "a", pid)
    lock(workspace, pid, count_earlier_runs=True)
    service = PlanService(workspace)
    seq = service.get(pid).plan_seq
    service.match(pid, plan_seq=seq, runs={rid: {"kind": "method"}}, values={"accuracy": [{"name": "acc"}]})
    service.judge(pid, "reached", note="clearly")
    lock(workspace, pid, plan(seeds=5), reason="more seeds")
    service.save_draft(pid, plan(seeds=6), draft_seq=service.get(pid).draft_seq)
    before = service.get(pid)
    workspace.close()

    again = open_workspace(workspace.root, strict_reducers=True)
    try:
        after = again.state.plans.of(pid)
        assert after == before
        assert [v.version for v in after.versions] == [1, 2] and after.draft is not None
        assert after.draft_seq > after.versions[1].seq and after.versions[1].locked_by == Actor.user().id
        assert after.runs[rid].kind == "method" and after.verdict is not None and after.verdict.version == 1
    finally:
        again.close()


def _locked_data(**changes: Any) -> dict[str, Any]:
    data = {
        "version": 1,
        "plan": PLAN,
        "contract": "text",
        "sha256": hashlib.sha256(b"text").hexdigest(),
        "locked_at": "2027-01-01T10:00:00Z",
        "experiment_id": "E0001",
        "dir": "experiments/E0001-x",
    }
    return {**data, **changes}


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 2},
        {"version": "first"},
        {"plan": None},
        {"plan": {"seeds": 1000}},
        {"sha256": "0" * 64},
        {"dir": "../elsewhere"},
        {"dir": "/tmp/x"},
        {"dir": "experiments/../../x"},
        {"dir": "papers/P0001"},
        {"locked_at": "yesterday"},
    ],
    ids=str,
)
def test_a_lock_that_cannot_be_used_is_skipped(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    """The log of an imported project is not trusted: above all not with the folder Orange writes into."""
    monkeypatch.setenv("ORANGE_STRICT_EVENT_PAYLOADS", "0")
    ws = init_workspace(tmp_path / "ws", name="t", git=False, strict_reducers=True)
    try:
        ws.commit(NewEvent(type="plan.locked", actor=USER, subject="P0001", data=_locked_data(**changes)))
        assert ws.state.plans.of("P0001").versions == ()
        ws.commit(NewEvent(type="plan.locked", actor=USER, subject="P0001", data=_locked_data()))
        assert len(ws.state.plans.of("P0001").versions) == 1
    finally:
        ws.close()


def test_malformed_answers_are_skipped_one_by_one(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORANGE_STRICT_EVENT_PAYLOADS", "0")
    ws = init_workspace(tmp_path / "ws", name="t", git=False, strict_reducers=True)

    def put(type_: str, data: dict[str, Any]) -> None:
        ws.commit(NewEvent(type=type_, actor=USER, subject="P0001", data=data))

    try:
        put("plan.matched", {"runs": {"R0001": {"kind": "method"}}})
        put("plan.judged", {"version": 1, "verdict": "reached"})
        assert ws.state.plans.plans == {}  # nothing was locked
        put("plan.saved", {"plan": "text"})
        put("plan.locked", _locked_data())
        put("plan.matched", {"runs": {"R0001": {"kind": "other"}, "R0002": "x", "R0003": {"kind": "method"}}})
        put("plan.matched", {"runs": [], "values": {"accuracy": "maybe", "peak memory": "not_measured"}})
        put("plan.judged", {"version": 1, "verdict": "perhaps"})
        state = ws.state.plans.of("P0001")
        assert list(state.runs) == ["R0003"] and list(state.values) == ["peak memory"] and state.verdict is None
    finally:
        ws.close()


def test_a_field_of_a_newer_orange_is_ignored(workspace: Workspace) -> None:
    data = {"plan": {**PLAN, "priority": "high", "metrics": [{"name": "accuracy", "unit": "%"}]}}
    workspace.commit(NewEvent(type="plan.saved", actor=USER, subject="P0001", data=data))
    draft = workspace.state.plans.of("P0001").draft
    assert draft is not None and draft.metrics[0].name == "accuracy"


def test_a_deleted_point_has_no_plan(workspace: Workspace) -> None:
    pid = add_point(workspace)
    lock(workspace, pid)
    points = PointService(workspace)
    points.archive(pid)
    assert pid in workspace.state.plans.plans
    points.purge(pid)
    assert pid not in workspace.state.plans.plans


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_a_rollback_takes_the_plan_back_and_frees_the_key(tmp_path: Path, orange_home: Path) -> None:
    ws = init_workspace(tmp_path / "ws", name="t", git=True, strict_reducers=True)
    try:
        subscribe_plan_files(ws)
        pid = add_point(ws)
        assert snapshot(ws.root, "Orange snapshot: P0001 changed") == "committed"
        first = list_snapshots(ws.root)[1][0]
        contract = ws.root / lock(ws, pid).versions[0].dir / "contract.yaml"
        assert snapshot(ws.root, "Orange snapshot: plan P0001 locked") == "committed"

        rollback(ws, first.short, actor=USER)
        assert ws.state.plans.of(pid).versions == () and ws.state.plans.of(pid).plan_seq == 0
        assert not contract.exists()

        again = lock(ws, pid, plan(seeds=5))
        assert again.locked is not None and again.locked.version == 1 and again.locked.plan.seeds == 5
        assert (ws.root / again.locked.dir / "contract.yaml").read_text("utf-8") == again.locked.contract
    finally:
        ws.close()
