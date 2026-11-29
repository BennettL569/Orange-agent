"""Shared helpers of the paper-project tests: a workspace with a point, library entries and runs."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.experiments import ExperimentService
from orange_core.literature import Library, Work, WorkIds
from orange_core.literature.model import Author
from orange_core.literature.service import (
    IssueCode,
    VerificationIssue,
    VerificationMethod,
    VerificationRecord,
)
from orange_core.points import PointService
from orange_core.workspace import Workspace


def record(
    key: str, *, verified: bool = True, issues: tuple[VerificationIssue, ...] = ()
) -> VerificationRecord:
    return VerificationRecord(
        verified=verified,
        exists=True,
        method=VerificationMethod.ARXIV if key.startswith("arxiv:") else VerificationMethod.DOI,
        work_key=key,
        issues=list(issues),
        checked_at=datetime(2026, 11, 20, tzinfo=UTC),
    )


def work(doi: str | None, title: str, *, retracted: bool | None = None, arxiv: str | None = None) -> Work:
    return Work(
        ids=WorkIds(doi=doi, arxiv=arxiv),
        title=title,
        authors=[Author(family="Lovelace", given="Ada")],
        year=2024,
        venue="Journal of Tests",
        retracted=retracted,
    )


def run_folder(root: Path, name: str, metrics: dict[str, float], *, seed: int = 3) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    run_json = {
        "seed": seed,
        "commit": "0123456789abcdef0123456789abcdef01234567",
        "started_at": "2026-11-27T10:00:00Z",
        "ended_at": "2026-11-27T11:00:00Z",
        "exit_code": 0,
    }
    (folder / "run.json").write_text(json.dumps(run_json), encoding="utf-8")
    (folder / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    return folder


@pytest.fixture
def paper_ws(workspace: Workspace, tmp_path: Path) -> dict[str, Any]:
    """A point, four library entries (verified, retraction unknown, retracted, unverified) and four
    runs of the point: for_paper, unmarked, void, and an unmarked run of another experiment."""
    points = PointService(workspace)
    point = points.add_user_point("Graph transfer for molecules", hypothesis="It transfers.", method="GIN")
    lib = Library.for_workspace(workspace)
    good = lib.add(
        work("10.1000/good", "Good work", retracted=False),
        citekey="lovelace2024good",
        verification=record("doi:10.1000/good"),
    )
    maybe = lib.add(
        work(None, "Preprint work", arxiv="2401.00001"),
        citekey="lovelace2024preprint",
        verification=record(
            "arxiv:2401.00001", issues=(VerificationIssue(code=IssueCode.RETRACTION_UNCHECKED),)
        ),
    )
    gone = lib.add(
        work("10.1000/gone", "Retracted work", retracted=True),
        citekey="lovelace2024gone",
        verification=record("doi:10.1000/gone"),
    )
    raw = lib.add(work("10.1000/raw", "Unverified work"), citekey="lovelace2024raw")
    exp = ExperimentService(workspace)
    runs = tmp_path / "runs"
    marked = exp.import_run(
        run_folder(runs, "a", {"acc": 0.8134, "bleu": 31.5}), title="Sweep", point_id=point.id
    )
    exp.mark_run(marked.run.id, "for_paper")
    unmarked = exp.import_run(
        run_folder(runs, "b", {"acc": 0.79}), experiment_id=marked.experiment.id, point_id=point.id
    )
    void = exp.import_run(
        run_folder(runs, "c", {"acc": 0.99}), experiment_id=marked.experiment.id, point_id=point.id
    )
    exp.mark_run(void.run.id, "void", reason="leaked test split")
    other = exp.import_run(run_folder(runs, "d", {"loss": 0.125}), title="Other")
    return {
        "point": point.id,
        "experiment": marked.experiment.id,
        "other_experiment": other.experiment.id,
        "for_paper": marked.run.id,
        "unmarked": unmarked.run.id,
        "void": void.run.id,
        "other": other.run.id,
        "good": good.citekey,
        "maybe": maybe.citekey,
        "gone": gone.citekey,
        "raw": raw.citekey,
    }


@pytest.fixture
def make_run(workspace: Workspace, tmp_path: Path) -> Callable[..., Any]:
    """``make_run(name, metrics, point_id=?, experiment_id=?, mark=?)`` → the imported run summary."""
    exp = ExperimentService(workspace)

    def make(name: str, metrics: dict[str, float], **kwargs: Any) -> Any:
        mark = kwargs.pop("mark", None)
        outcome = exp.import_run(
            run_folder(tmp_path / "more-runs", name, metrics), title=kwargs.pop("title", "Runs"), **kwargs
        )
        if mark:
            exp.mark_run(outcome.run.id, mark, reason="test" if mark == "void" else None)
        return exp.get_run(outcome.run.id)

    return make


@pytest.fixture
def make_entry(workspace: Workspace) -> Callable[..., Any]:
    """``make_entry(citekey, doi, *, verified=True, retracted=False, issues=())`` → library entry."""
    lib = Library.for_workspace(workspace)

    def make(
        citekey: str,
        doi: str,
        *,
        verified: bool = True,
        retracted: bool | None = False,
        issues: tuple[Any, ...] = (),
    ) -> Any:
        verification = record(f"doi:{doi}", issues=issues) if verified else None
        return lib.add(
            work(doi, f"Work {citekey}", retracted=retracted), citekey=citekey, verification=verification
        )

    return make
