"""Cost in run summaries: imported from ``run.json`` into ``run.imported``, projected tolerantly."""

from __future__ import annotations

from pathlib import Path

import pytest
from orange_core.events import Actor, NewEvent
from orange_core.experiments import ExperimentService
from orange_core.workspace import Workspace

from .test_run_import import make_source


@pytest.fixture
def svc(workspace: Workspace) -> ExperimentService:
    return ExperimentService(workspace)


def test_import_carries_cost_into_summary_and_list(svc: ExperimentService, tmp_path: Path) -> None:
    src = make_source(
        tmp_path / "priced",
        run={"exit_code": 0, "cost": {"amount": 12.5, "currency": "CNY", "gpu_hours": 2.5}},
    )
    out = svc.import_run(src, title="Priced run")
    cost = out.run.cost
    assert cost is not None and (cost.amount, cost.currency, cost.gpu_hours) == (12.5, "CNY", 2.5)
    assert out.run.as_json()["cost"] == {"amount": 12.5, "currency": "CNY", "gpu_hours": 2.5}
    listed = svc.list_runs()
    assert listed[0].cost == cost
    # only the fields that were recorded travel in the event
    events = [e for e in svc.ws.events.read_all() if e.type == "run.imported"]
    assert events[-1].data["cost"] == {"amount": 12.5, "currency": "CNY", "gpu_hours": 2.5}


def test_import_without_cost_omits_the_key(svc: ExperimentService, tmp_path: Path) -> None:
    out = svc.import_run(make_source(tmp_path / "free", run={"exit_code": 0}), title="Own server")
    assert out.run.cost is None
    events = [e for e in svc.ws.events.read_all() if e.type == "run.imported"]
    assert "cost" not in events[-1].data
    # an empty cost object is omitted too
    out2 = svc.import_run(
        make_source(tmp_path / "empty-cost", run={"exit_code": 0, "cost": {}}), title="Empty"
    )
    assert out2.run.cost is None


def _imported_event(rid: str, data: dict) -> NewEvent:
    return NewEvent(
        type="run.imported",
        actor=Actor.user("cli"),
        subject=rid,
        data={
            "display_id": rid,
            "experiment_id": "E0001",
            "dir": f"experiments/E0001/runs/{rid}",
            "status": "succeeded",
            **data,
        },
    )


def test_old_and_malformed_cost_events_still_project_the_run(workspace: Workspace) -> None:
    svc = ExperimentService(workspace)
    with workspace.transaction():
        workspace.commit(
            NewEvent(
                type="experiment.created",
                actor=Actor.user("cli"),
                subject="E0001",
                data={"display_id": "E0001", "title": "Old", "dir": "experiments/E0001"},
            )
        )
        workspace.commit(_imported_event("R0001", {}))  # an event written before cost existed
        workspace.commit(_imported_event("R0002", {"cost": "12.5 CNY"}))  # not a dict
        workspace.commit(_imported_event("R0003", {"cost": {"amount": -1}}))  # invalid value
        workspace.commit(_imported_event("R0004", {"cost": {"gpu_hours": 3.0}}))
    assert svc.get_run("R0001").cost is None
    assert svc.get_run("R0002").cost is None
    assert svc.get_run("R0003").cost is None
    cost = svc.get_run("R0004").cost
    assert cost is not None and cost.gpu_hours == 3.0 and cost.amount is None
    assert len(svc.list_runs()) == 4  # no run was dropped


def test_an_unknown_start_check_still_projects_the_run(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later Orange may write another word. This one then knows nothing about the time, and keeps the run."""
    monkeypatch.delenv("ORANGE_STRICT_EVENT_PAYLOADS", raising=False)
    svc = ExperimentService(workspace)
    with workspace.transaction():
        workspace.commit(
            NewEvent(
                type="experiment.created",
                actor=Actor.user("cli"),
                subject="E0001",
                data={"display_id": "E0001", "title": "Old", "dir": "experiments/E0001"},
            )
        )
        for rid, check in (("R0001", "zoned"), ("R0002", "by_the_moon"), ("R0003", ["zoned"])):
            workspace.commit(_imported_event(rid, {"start_check": check}))
    assert [svc.get_run(rid).start_check for rid in ("R0001", "R0002", "R0003")] == ["zoned", None, None]
