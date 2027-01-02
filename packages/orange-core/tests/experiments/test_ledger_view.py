"""The ledger view (``ExperimentService.ledger_view``): filters incl. mark, pagination, total."""

from __future__ import annotations

from pathlib import Path

import pytest
from orange_core.experiments import ExperimentService, InvalidRunMark
from orange_core.workspace import Workspace

from .test_run_import import make_source


@pytest.fixture
def svc(workspace: Workspace) -> ExperimentService:
    return ExperimentService(workspace)


def _seed_runs(svc: ExperimentService, tmp_path: Path) -> None:
    from orange_core.points.service import PointService

    PointService(svc.ws).add_user_point("Rank matters")  # P0001
    # R0001: for_paper, point P0001, metrics acc + loss
    svc.import_run(
        make_source(tmp_path / "a", metrics=[{"name": "acc", "value": 0.5}, {"name": "loss", "value": 1.0}]),
        title="A",
        point_id="P0001",
        mark="for_paper",
    )
    # R0002: unmarked, no point, metric acc
    svc.import_run(make_source(tmp_path / "b", metrics=[{"name": "acc", "value": 0.9}]), title="B")
    # R0003: void, point P0001, metric acc
    svc.import_run(
        make_source(tmp_path / "c", metrics=[{"name": "acc", "value": 0.1}]),
        title="C",
        point_id="P0001",
    )
    svc.mark_run("R0003", "void", reason="bug")


def test_ledger_view_filters_and_total(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    _seed_runs(svc, tmp_path)
    view = svc.ledger_view()
    assert view["total"] == 4  # acc, loss (R0001), acc (R0002), acc (R0003)
    assert [e["run_id"] for e in view["items"]] == ["R0001", "R0001", "R0002", "R0003"]  # oldest first
    assert view["items"][0]["mark"] == "for_paper" and view["items"][0]["citable"] is True
    assert view["items"][2]["mark"] == "none"
    assert view["items"][3]["mark"] == "void" and view["items"][3]["citable"] is False
    assert view["items"][0]["experiment_id"] == "E0001" and view["items"][0]["point_id"] == "P0001"
    # metric filter (exact)
    assert [e["name"] for e in svc.ledger_view(metric="acc")["items"]] == ["acc", "acc", "acc"]
    assert svc.ledger_view(metric="ac")["items"] == []
    # run / experiment / point filters
    assert svc.ledger_view(run="r2")["total"] == 1
    assert svc.ledger_view(experiment="E0001")["total"] == 2
    assert svc.ledger_view(point="P0001")["total"] == 3
    # citable filter
    assert svc.ledger_view(citable=True)["total"] == 3
    assert svc.ledger_view(citable=False)["total"] == 1
    # mark filter
    assert svc.ledger_view(mark="for_paper")["total"] == 2
    assert svc.ledger_view(mark="none")["total"] == 1
    assert svc.ledger_view(mark="void")["total"] == 1
    with pytest.raises(InvalidRunMark):
        svc.ledger_view(mark="maybe")


def test_a_line_that_is_not_text_is_skipped(svc: ExperimentService, tmp_path: Path) -> None:
    """As a line that is no JSON: one bad byte does not take the results away."""
    _seed_runs(svc, tmp_path)
    whole = svc.ledger_path.read_bytes()
    first, rest = whole.split(b"\n", 1)
    svc.ledger_path.write_bytes(first + b"\n\xff\xfe garbage\n{broken\n\n" + rest)
    assert svc.ledger_view()["total"] == 4


def test_ledger_view_pagination(svc: ExperimentService, tmp_path: Path) -> None:
    _seed_runs(svc, tmp_path)
    page = svc.ledger_view(limit=2, offset=1)
    assert page["total"] == 4
    assert [e["name"] for e in page["items"]] == ["loss", "acc"]
    assert svc.ledger_view(limit=2, offset=5)["items"] == []


def test_ledger_view_bad_ids(svc: ExperimentService, tmp_path: Path) -> None:
    from orange_core.experiments import ExperimentNotFound, ExperimentPointNotFound, RunNotFound

    _seed_runs(svc, tmp_path)
    with pytest.raises(ExperimentNotFound):
        svc.ledger_view(experiment="garbage")
    with pytest.raises(ExperimentPointNotFound):
        svc.ledger_view(point="garbage")
    with pytest.raises(RunNotFound):
        svc.ledger_view(run="garbage")
    assert svc.ledger_view(run="R0099")["items"] == []
