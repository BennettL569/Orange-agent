"""Experiments, runs and the evidence ledger of a workspace (plan §5.10).

* ``GET …/experiments`` → ``{items: [Experiment + runs]}``
* ``GET …/runs?experiment=&point=&mark=`` → ``{items: [RunSummary + citable]}`` (newest first)
* ``GET …/runs/{rid}`` → the summary plus ``record`` (the run's ``run.json``), ``ledger`` (its
  ledger entries) and ``data_manifest`` ``{recorded, current, status: match | differs | not_recorded |
  no_manifest}`` (the run's recorded ``data/MANIFEST.sha256`` hash against the current one)
* ``GET …/runs/{rid}/curves?metric=`` → ``{run, source: {file, sha256} | null, metrics, series:
  [{name, split, seed, unit, x: step | index, points: [[x, y], …], count, downsampled}], truncated,
  skipped, lines}`` — the run's own ``metrics.jsonl`` read only (no event, no file written);
  ``metric`` optional and repeatable (≤ 50 names, each ≤ 200 characters), default every metric.
  A missing / linked / special ``metrics.jsonl`` → ``series: []``, ``source: null``. Void runs can
  be viewed (void only forbids citing)
* ``GET …/ledger?experiment=&point=&run=&metric=&citable=&mark=&limit=&offset=`` → ``{items: [ledger
  entry + citable, mark, experiment_id, point_id], total}`` in ledger (append) order, oldest first;
  ``limit`` default 200, max 2 000, ``offset`` ≥ 0; ``metric`` matches the entry's metric name exactly;
  ``mark`` (``for_paper`` / ``none`` / ``void``) only entries of runs with that mark
* ``POST …/runs:import`` ``{path, experiment?, title?, point?, backend?, labels?, mark?, mark_reason?,
  allow_duplicate?}`` → 201 ``{run, experiment, experiment_created, ledger_entries, warnings, plan}``.
  ``path`` is a folder on this machine chosen by the (authenticated) user; it must be absolute (or
  start with ``~``). The folder is validated (no links that leave it, size limits) and copied into
  ``experiments/E<NNNN>-<slug>/runs/R<NNNN>/``. ``backend`` names where it ran (``local`` or a
  configured compute server; its host is recorded). The answer comes once everything is copied
  (up to the 4 GiB import limit): clients use no read timeout. The same files imported again (e.g.
  a retry after a client gave up) → 409 ``run.already_imported`` with ``details.run``, unless
  ``allow_duplicate``. When the research point has a locked experiment plan, ``point`` without ``experiment`` and
  ``title`` adds the run to the experiment of the plan, and ``plan`` says what the run is in it and what is still
  to run: ``{version, item: {kind, name, source}, datasets, not_counted, got, wanted, to_run, questions}`` (as in the
  ``comparison`` of ``GET …/points/{pid}/plan``); null without a plan.
* ``POST …/runs/{rid}/mark`` ``{mark: for_paper|void|none, reason?, revision?}`` → the run. ``void``
  needs a reason and is final; void runs can never be cited. Voiding a run used as experiment
  evidence invalidates that evidence and refreshes the card conclusions in the same transaction.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from orange_core.compute import LOCAL_BACKEND_ID, BackendRef
from orange_core.compute.errors import BackendNotFound
from orange_core.experiments import RunSummary, normalize_display_id
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, LocalPath, StateDep, WorkspaceDep, items
from orange_server.state import AppState
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["experiments"])
log = logging.getLogger(__name__)


class ImportRunRequest(BaseModel):
    path: LocalPath = Field(description="Folder with run.json / metrics.jsonl / stdout.log / artifacts")
    experiment: str | None = Field(default=None, max_length=16, description="Add to this experiment (E0001)")
    title: str | None = Field(default=None, max_length=300, description="Title of a new experiment")
    point: str | None = Field(default=None, max_length=16, description="Research point (P0007)")
    backend: str | None = Field(default=None, max_length=64, description="Where it ran: local or a server id")
    labels: dict[str, str] = Field(default_factory=dict, max_length=64)
    mark: Literal["for_paper", "none"] | None = None
    mark_reason: str | None = Field(default=None, max_length=2_000)
    allow_duplicate: bool = Field(
        default=False, description="Import even if the same files were already imported as another run"
    )


class MarkRunRequest(BaseModel):
    mark: str = Field(min_length=1, max_length=32, description="for_paper | void | none")
    reason: str | None = Field(default=None, max_length=2_000)
    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")


def _backend_ref(state: AppState, backend_id: str | None) -> BackendRef | None:
    if not backend_id:
        return None
    if backend_id == LOCAL_BACKEND_ID:
        return BackendRef(id=LOCAL_BACKEND_ID, kind="local")
    cfg = state.app_config.compute.backends.get(backend_id)
    if cfg is None:
        raise BackendNotFound(
            f"no compute server {backend_id!r} is configured", details={"backend": backend_id}
        )
    return BackendRef(id=backend_id, kind=cfg.kind, host=cfg.host)


def experiment_json(exp: Any) -> dict[str, Any]:
    data = exp.model_dump(mode="json")
    data["runs"] = len(exp.run_ids)
    return data


@router.get("/workspaces/{ws}/experiments")
def list_experiments(ow: WorkspaceDep) -> dict[str, Any]:
    return items([experiment_json(e) for e in ow.experiments.list_experiments()])


@router.get("/workspaces/{ws}/runs")
def list_runs(
    ow: WorkspaceDep,
    experiment: Annotated[str | None, Query(description="Only runs of this experiment (E0001)")] = None,
    point: Annotated[str | None, Query(description="Only runs of this research point (P0007)")] = None,
    mark: Annotated[Literal["for_paper", "void", "none"] | None, Query()] = None,
) -> dict[str, Any]:
    runs = ow.experiments.list_runs(experiment_id=experiment, point_id=point, mark=mark)
    return items([r.as_json() for r in runs], total=len(runs))


@router.get("/workspaces/{ws}/runs/{rid}")
def get_run(ow: WorkspaceDep, rid: str) -> dict[str, Any]:
    svc = ow.experiments
    run = svc.get_run(rid)
    record = svc.run_record(run.id)
    data = run.as_json()
    data["record"] = record.model_dump(mode="json", exclude_none=True) if record is not None else None
    data["data_manifest"] = svc.data_manifest(run.id, record)
    data["ledger"] = [e.model_dump(mode="json", exclude_none=True) for e in svc.ledger(run_id=run.id)]
    return data


@router.get("/workspaces/{ws}/runs/{rid}/curves")
def run_curves(
    ow: WorkspaceDep,
    rid: str,
    metric: Annotated[
        list[Annotated[str, Field(max_length=200)]] | None,
        Query(max_length=50, description="Only these metrics (repeatable); default every metric"),
    ] = None,
) -> dict[str, Any]:
    """Metric curves of the run's own ``metrics.jsonl`` (read-only; see the module docstring)."""
    return ow.experiments.curves(rid, metric)


@router.get("/workspaces/{ws}/ledger")
def list_ledger(
    ow: WorkspaceDep,
    experiment: Annotated[str | None, Query(description="Only entries of this experiment (E0001)")] = None,
    point: Annotated[str | None, Query(description="Only entries of this research point (P0007)")] = None,
    run: Annotated[str | None, Query(description="Only entries of this run (R0003)")] = None,
    metric: Annotated[str | None, Query(max_length=200, description="Exact metric name")] = None,
    citable: Annotated[bool | None, Query(description="Only entries of citable / void runs")] = None,
    mark: Annotated[Literal["for_paper", "none", "void"] | None, Query(description="Only entries of runs with this mark")] = None,
    limit: Annotated[int, Query(ge=1, le=2_000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """The workspace's evidence ledger, oldest first (see the module docstring)."""
    return ow.experiments.ledger_view(
        experiment=experiment, point=point, run=run, metric=metric, citable=citable, mark=mark,
        limit=limit, offset=offset,
    )


def _plan_after_import(ow: OpenWorkspace, run: RunSummary) -> dict[str, Any] | None:
    """What ``run`` is in the experiment plan of its research point, and what is still to run."""
    try:
        view = ow.plans.view(run.point_id) if run.point_id else None
    except Exception as exc:  # the import happened; the answer must not fail because of this
        log.warning("cannot compare %s with the experiment plan: %s", run.id, exc)
        return None
    if view is None or view.current is None or view.comparison is None:
        return None
    now = view.comparison.model_dump(mode="json")
    own = next((row for row in now["runs"] if row["run"] == run.id), None)
    if own is None:
        return None
    return {
        "version": view.current.version,
        "item": {key: own[key] for key in ("kind", "name", "source")},
        "datasets": own["datasets"],
        "not_counted": own["not_counted"],
        **{key: now[key] for key in ("got", "wanted", "to_run", "questions")},
    }


@router.post("/workspaces/{ws}/runs:import", status_code=201)
def import_run(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[ImportRunRequest, Body()]
) -> dict[str, Any]:
    """Import a folder of results computed elsewhere (see the module docstring)."""
    experiment = body.experiment
    if body.point and not experiment and not body.title:
        plan = ow.workspace.state.plans.of(normalize_display_id(body.point, "P") or "").locked
        experiment = plan.experiment_id if plan else None
    outcome = ow.experiments.import_run(
        body.path,
        experiment_id=experiment,
        title=body.title,
        point_id=body.point,
        backend=_backend_ref(state, body.backend),
        labels=body.labels,
        mark=body.mark,
        mark_reason=body.mark_reason,
        actor=actor,
        allow_duplicate=body.allow_duplicate,
    )
    return {**outcome.as_json(), "plan": _plan_after_import(ow, outcome.run)}


@router.post("/workspaces/{ws}/runs/{rid}/mark")
def mark_run(
    ow: WorkspaceDep, actor: ActorDep, rid: str, body: Annotated[MarkRunRequest, Body()]
) -> dict[str, Any]:
    run = ow.experiments.mark_run(
        rid, body.mark, reason=body.reason, expected_revision=body.revision, actor=actor
    )
    return run.as_json()
