"""Durable job endpoints (ARCHITECTURE.md §7, docs/dev/API-WEB-EXPECTATIONS.md), mounted under ``/api``.

| Method & path | Purpose |
|---|---|
| GET ``/workspaces/{ws}/jobs?kind=&state=`` | ``{items: [Job]}`` (newest first) |
| POST ``/workspaces/{ws}/jobs`` | ``{kind: explore|verify|scan|analyze, params}`` -> 202 Job |
| GET ``/workspaces/{ws}/jobs/{jid}`` | Job |
| POST ``/workspaces/{ws}/jobs/{jid}/{pause|resume|cancel}`` | Job |
| GET ``/workspaces/{ws}/jobs/{jid}/report`` | ``text/markdown`` (404 ``report.not_found``) |
| POST ``/workspaces/{ws}/direction/scan`` | ``{models?}`` -> 202 Job (domain-scan job) |
| POST ``/workspaces/{ws}/points:verify`` | ``{ids, depth?, models?}`` -> 202 Job (batch verification) |
| GET ``/jobs/orphaned`` | ``{items: [orphan]}`` jobs whose workspace was unreachable at recovery |
| POST ``/jobs/orphaned/{ws_id}/{jid}/{resume|abandon}`` | orphan decision (also possible with the |
| | workspace job routes ``resume`` / ``cancel`` once the folder is reachable) |

Explore params: ``{hours, budget, max_rounds (1..50), depth: quick|standard|deep, top_k?,
gpu_hours?, prevent_sleep}``; verify params: ``{ids | point_ids, depth?}``; scan / analyze: ``{}``
(``analyze`` - the clarification checklist of the direction - is also started by ``PUT …/direction``).
Every kind also takes ``models``: task-level routing (plan §5.7) ``{role: "provider:model", judge:
[...]}`` for this job only; a malformed entry is ``jobs.invalid_params``, one the routing refuses
(local-only project, judge panel too small / single-family, reviewer of the writer's family) its
routing error (422) - both before a job exists.
Job JSON is ``JobView.api_dict()`` (web ``Job``: ``progress: null`` while empty, ``has_report``;
``progress.phase`` is a stable key - ``explore.phase.<phase>`` - and ``progress.agents[]`` are
``{role, activity, activity_key, args}`` - ``explore.activity.<activity_key>`` rendered with ``args``).
A second exploration while one is active - orphaned included - is refused with 409
``job.already_running`` (``details.job_id``). Orphaned jobs are not finished: ``resume`` or ``cancel``
them.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from orange_core.secrets import redact
from pydantic import BaseModel, Field

from orange_server.jobs.errors import JobsUnavailable
from orange_server.routes import ActorDep, StateDep, WorkspaceDep, items

__all__ = ["job_json", "router"]

router = APIRouter(tags=["jobs"])
log = logging.getLogger(__name__)


class StartJobRequest(BaseModel):
    kind: str = Field(description="explore | verify | scan | analyze")
    params: dict[str, Any] = Field(default_factory=dict)


class BatchVerifyRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)
    depth: Literal["quick", "standard", "deep"] | None = None
    models: dict[str, str | list[str]] | None = Field(
        default=None,
        max_length=40,
        description=(
            'Task-level model routing (plan §5.7): role -> "provider:model", the judge panel -> a list of '
            "models; this job only, on top of the project / app routing"
        ),
    )


class ScanRequest(BaseModel):
    models: dict[str, str | list[str]] | None = Field(
        default=None,
        max_length=40,
        description=(
            'Task-level model routing (plan §5.7): role -> "provider:model", the judge panel -> a list of '
            "models; this job only, on top of the project / app routing"
        ),
    )


def job_json(job: Any) -> dict[str, Any]:
    """Web ``Job`` shape of a ``JobView`` (or a plain ``JobInfo``)."""
    api_dict = getattr(job, "api_dict", None)
    if callable(api_dict):
        return api_dict()
    data = job.model_dump(mode="json")
    data["progress"] = data.get("progress") or None
    data.setdefault("has_report", False)
    return data


def _jobs(ow: Any) -> Any:
    service = ow.jobs
    if service is None:
        raise JobsUnavailable("job tracking is not available in this installation")
    return service


async def _reconcile_once(ow: Any) -> None:
    from orange_server.jobs.host import get_host
    from orange_server.jobs.runner import reconcile_workspace

    host = get_host()
    if host is None or host.shutting_down or ow.id in host.reconciled:
        return
    try:
        await reconcile_workspace(host, ow)
    except Exception as exc:  # reconciliation is best effort; the listing must still work
        log.warning("job reconciliation of %s failed: %s", ow.id, redact(str(exc))[:200])


async def _start(state: Any, ow: Any, kind: str, params: dict[str, Any], actor: Any) -> dict[str, Any]:
    from orange_server.jobs.runner import start_job

    _jobs(ow)
    job = await start_job(state, ow, kind, params, actor=actor)
    return job_json(job)


# --- workspace jobs ---------------------------------------------------------------------------------


@router.get("/workspaces/{ws}/jobs")
async def list_jobs(
    ow: WorkspaceDep,
    kind: Annotated[str | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Jobs of the workspace, newest first (optional ``kind`` / ``state`` filters)."""
    service = _jobs(ow)
    await _reconcile_once(ow)
    jobs = await run_in_threadpool(service.list, kind, state)
    return items([job_json(j) for j in jobs])


@router.post("/workspaces/{ws}/jobs", status_code=202)
async def create_job(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[StartJobRequest, Body()]
) -> dict[str, Any]:
    """Create a job and start its durable workflow."""
    return await _start(state, ow, body.kind, body.params, actor)


@router.get("/workspaces/{ws}/jobs/{jid}")
async def get_job(ow: WorkspaceDep, jid: str) -> dict[str, Any]:
    service = _jobs(ow)
    return job_json(await run_in_threadpool(service.get, jid))


@router.post("/workspaces/{ws}/jobs/{jid}/{action}")
async def control(
    state: StateDep,
    ow: WorkspaceDep,
    actor: ActorDep,
    jid: str,
    action: Literal["pause", "resume", "cancel"],
) -> dict[str, Any]:
    """Pause (cooperative; immediate while waiting for an answer), resume (new run from the persisted
    state) or cancel a job. Orphaned jobs (folder unreachable at the last restart, reachable now):
    resume continues the interrupted run, cancel ends it; pause is refused once the job shows
    ``orphaned``."""
    from orange_server.jobs.runner import control_job

    _jobs(ow)
    return job_json(await control_job(state, ow, jid, action, actor=actor))


@router.get("/workspaces/{ws}/jobs/{jid}/report", response_class=PlainTextResponse)
async def job_report(ow: WorkspaceDep, jid: str) -> PlainTextResponse:
    """The job's Markdown report (exploration window report, plan §5.5)."""
    service = _jobs(ow)
    text = await run_in_threadpool(service.report_markdown, jid)
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


@router.post("/workspaces/{ws}/direction/scan", status_code=202)
async def scan_direction(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[ScanRequest | None, Body()] = None
) -> dict[str, Any]:
    """Start a domain-scan job for a coarse direction (plan §5.5)."""
    params: dict[str, Any] = {}
    if body is not None and body.models:
        params["models"] = body.models
    return await _start(state, ow, "scan", params, actor)


@router.post("/workspaces/{ws}/points:verify", status_code=202)
async def batch_verify(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[BatchVerifyRequest, Body()]
) -> dict[str, Any]:
    """Verify several points in one background job."""
    params: dict[str, Any] = {"point_ids": body.ids}
    if body.depth is not None:
        params["depth"] = body.depth
    if body.models:
        params["models"] = body.models
    return await _start(state, ow, "verify", params, actor)


# --- orphaned jobs (workspace may be unreachable, so these are not workspace-scoped) ----------------


@router.get("/jobs/orphaned")
async def list_orphaned(state: StateDep) -> dict[str, Any]:
    from orange_server.jobs.runner import list_orphans

    entries = await run_in_threadpool(list_orphans, state)
    return items([e.model_dump(mode="json") for e in entries])


@router.post("/jobs/orphaned/{ws_id}/{jid}/{decision}")
async def decide_orphaned(
    state: StateDep, ws_id: str, jid: str, decision: Literal["resume", "abandon"]
) -> dict[str, Any]:
    """``resume`` (the workspace folder must be reachable again) or ``abandon`` an orphaned job."""
    from orange_server.jobs.runner import decide_orphan

    entry = await decide_orphan(state, ws_id, jid, decision)
    return entry.model_dump(mode="json")
