"""Rollbacks keep the event log append-only (``orange_core.events.rollback``, plan §8 Q17)."""

from __future__ import annotations

import json

import pytest
from orange_core.budget import BudgetService
from orange_core.budget.events import ChargeData
from orange_core.events import Actor, NewEvent
from orange_core.events.rollback import (
    ROLLED_BACK,
    effective_predicate,
    effective_ranges_at,
    merge_ranges,
    parse_ranges,
)
from orange_core.experiments import ExperimentService
from orange_core.points import PointService
from orange_core.workspace import open_workspace

USER = Actor.user("cli")


def _add(ws, text: str) -> str:
    return PointService(ws).add_user_point(text, actor=USER).id


def _rollback(ws, seq: int) -> None:
    effective = effective_ranges_at(ws.events.rollbacks(), seq)
    ws.commit(
        NewEvent(
            type=ROLLED_BACK,
            actor=USER,
            subject=ws.id,
            data={"to_commit": "c" * 40, "to_seq": seq, "before_commit": "b" * 40, "effective": effective},
        )
    )


def _points(ws) -> set[str]:
    return set(ws.state.points.points)


def _mirror_points(ws) -> set[str]:
    return {row["id"] for row in ws.query_entities("point")}


def test_ranges_helpers():
    assert merge_ranges([[5, 7], [1, 3], [4, 4], [10, 9]]) == [[1, 7]]
    assert parse_ranges([[1, 3], "x", [5, True], [6, 8]]) == [[1, 3], [6, 8]]
    assert effective_ranges_at([], 7) == [[1, 7]]


def test_rollback_voids_later_events_but_keeps_counters(workspace):
    p1 = _add(workspace, "First idea about retrieval")
    seq = workspace.state.last_seq
    p2 = _add(workspace, "Second idea about distillation")
    assert _points(workspace) == {p1, p2}
    _rollback(workspace, seq)
    assert _points(workspace) == {p1}
    assert _mirror_points(workspace) == {p1}
    # a display id is never handed out twice
    p3 = _add(workspace, "Third idea after the rollback")
    assert p3 not in {p1, p2}
    assert _points(workspace) == {p1, p3}
    # a fresh replay gives the same state
    again = open_workspace(workspace.root, register=False)
    try:
        assert _points(again) == {p1, p3}
        assert _mirror_points(again) == {p1, p3}
        assert again.state.workspace.last_rollback["to_seq"] == seq
    finally:
        again.close()


def test_the_number_of_an_imported_run_is_not_used_again_after_a_rollback(workspace, tmp_path):
    runs = []
    for n in range(3):
        (folder := tmp_path / f"run-{n}").mkdir()
        (folder / "metrics.json").write_text(json.dumps({"acc": n}), encoding="utf-8")
        runs.append(ExperimentService(workspace).import_run(folder, title="t").run.id)
        if n == 0:
            seq = workspace.state.last_seq
        if n == 1:
            _rollback(workspace, seq)
    assert runs == ["R0001", "R0002", "R0003"]
    assert set(workspace.state.experiments.runs) == {"R0001", "R0003"}


def test_budget_survives_a_rollback(workspace):
    budget = BudgetService(workspace)
    seq = workspace.state.last_seq
    budget.record_charge(ChargeData(cost_usd=1.5, role="judge", model="demo/m"))
    spent = budget.spent("project").usd
    assert spent == pytest.approx(1.5)
    _rollback(workspace, seq)
    assert budget.spent("project").usd == pytest.approx(1.5)


def test_nested_rollbacks_and_undo(workspace):
    p1 = _add(workspace, "Idea one")
    s1 = workspace.state.last_seq
    p2 = _add(workspace, "Idea two")
    s2 = workspace.state.last_seq
    p3 = _add(workspace, "Idea three")
    _rollback(workspace, s1)  # back to {p1}
    assert _points(workspace) == {p1}
    r1 = workspace.state.last_seq
    p4 = _add(workspace, "Idea four")
    _rollback(workspace, s2)  # back to {p1, p2} (before the first rollback)
    assert _points(workspace) == {p1, p2}
    _rollback(workspace, r1)  # undo: the state right after the first rollback
    assert _points(workspace) == {p1}
    undo_of_undo = workspace.state.last_seq - 1  # right after the rollback to s2
    _rollback(workspace, undo_of_undo)
    assert _points(workspace) == {p1, p2}
    assert p3 not in _points(workspace) and p4 not in _points(workspace)
    again = open_workspace(workspace.root, register=False)
    try:
        assert _points(again) == _points(workspace)
    finally:
        again.close()


def test_rollback_seen_by_another_process(workspace):
    p1 = _add(workspace, "Idea one")
    seq = workspace.state.last_seq
    other = open_workspace(workspace.root, register=False)
    try:
        p2 = _add(other, "Idea two")
        workspace.refresh()
        assert _points(workspace) == {p1, p2}
        _rollback(other, seq)
        state_object = workspace.state
        applied = workspace.refresh()
        assert any(e.type == ROLLED_BACK for e in applied)
        assert workspace.state is state_object  # replayed in place
        assert _points(workspace) == {p1}
        assert _mirror_points(workspace) == {p1}
    finally:
        other.close()


def test_incremental_equals_full_replay(workspace):
    ids = [_add(workspace, f"Idea number {i}") for i in range(4)]
    seq = workspace.state.last_seq
    _add(workspace, "Idea number 4")
    _rollback(workspace, seq - 2)
    _add(workspace, "Idea number 5")
    incremental = {pid: p.status.value for pid, p in workspace.state.points.points.items()}
    rebuilt = workspace.rebuild_state()
    assert {pid: p.status.value for pid, p in rebuilt.points.points.items()} == incremental
    assert ids[0] in incremental


def test_effective_predicate_uses_only_the_last_rollback(workspace):
    _add(workspace, "Idea one")
    seq = workspace.state.last_seq
    _add(workspace, "Idea two")
    _rollback(workspace, seq)
    last = workspace.events.last_rollback()
    assert last is not None
    in_effect = effective_predicate(last)
    assert in_effect(seq) and in_effect(last.seq) and in_effect(last.seq + 5)
    assert not in_effect(seq + 1)
    # the log is append-only: every event is still there
    lines = [json.loads(x) for f in workspace.events.files() for x in f.read_text().splitlines() if x]
    assert [e["seq"] for e in lines] == list(range(1, workspace.state.last_seq + 1))
