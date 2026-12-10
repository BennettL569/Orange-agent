"""Experiments, runs and the evidence ledger of a workspace (plan §5.10).

* ``GET …/experiments`` → ``{items: [Experiment + runs]}``
* ``GET …/runs?experiment=&point=&mark=`` → ``{items: [RunSummary + citable]}`` (newest first)
* ``GET …/runs/{rid}`` → the summary plus ``record`` (the run's ``run.json``), ``ledger`` (its
  ledger entries) and ``data_manifest`` ``{recorded, current, status: match | differs | not_recorded |
  no_manifest}`` (the run's recorded ``data/MANIFEST.sha256`` hash against the current one)
* ``POST …/runs:import`` ``{path, experiment?, title?, point?, backend?, labels?, mark?, mark_reason?,
  allow_duplicate?}`` → 201 ``{run, experiment, experiment_created, ledger_entries, warnings}``.
  ``path`` is a folder on this machine chosen by the (authenticated) user; it must be absolute (or
  start with ``~``). The folder is validated (no links that leave it, size limits) and copied into
  ``experiments/E<NNNN>-<slug>/runs/R<NNNN>/``. ``backend`` names where it ran (``local`` or a
  configured compute server; its host is recorded). The answer comes once everything is copied
  (up to the 4 GiB import limit): clients use no read timeout. The same files imported again (e.g.
  a retry after a client gave up) → 409 ``run.already_imported`` with ``details.run``, unless
  ``allow_duplicate``.
* ``POST …/runs/{rid}/mark`` ``{mark: for_paper|void|none, reason?, revision?}`` → the run. ``void``
  needs a reason and is final; void runs can never be cited.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from orange_core.compute import LOCAL_BACKEND_ID, BackendRef
from orange_core.compute.errors import BackendNotFound
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, LocalPath, StateDep, WorkspaceDep, items
from orange_server.state import AppState

router = APIRouter(tags=["experiments"])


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


@router.post("/workspaces/{ws}/runs:import", status_code=201)
def import_run(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[ImportRunRequest, Body()]
) -> dict[str, Any]:
    """Import a folder of results computed elsewhere (see the module docstring)."""
    outcome = ow.experiments.import_run(
        body.path,
        experiment_id=body.experiment,
        title=body.title,
        point_id=body.point,
        backend=_backend_ref(state, body.backend),
        labels=body.labels,
        mark=body.mark,
        mark_reason=body.mark_reason,
        actor=actor,
        allow_duplicate=body.allow_duplicate,
    )
    return outcome.as_json()


@router.post("/workspaces/{ws}/runs/{rid}/mark")
def mark_run(
    ow: WorkspaceDep, actor: ActorDep, rid: str, body: Annotated[MarkRunRequest, Body()]
) -> dict[str, Any]:
    run = ow.experiments.mark_run(
        rid, body.mark, reason=body.reason, expected_revision=body.revision, actor=actor
    )
    return run.as_json()
