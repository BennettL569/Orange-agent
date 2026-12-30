"""``GET/POST /workspaces`` and ``GET/DELETE /workspaces/{ws}``."""

from __future__ import annotations

import logging
from collections import Counter
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query, Response
from orange_core.jobs import JobInfo
from pydantic import BaseModel, Field

from orange_server.routes import LocalPath, StateDep, WorkspaceDep, items
from orange_server.routes.budget import budget_summary
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["workspaces"])
log = logging.getLogger(__name__)

#: Jobs listed as ``running_jobs`` of the summary: every job that is not finished - an orphaned job
#: included (it is resumed or cancelled; ``orange_core.explore.jobs.ACTIVE_STATES``).
ACTIVE_JOB_STATES = frozenset({"pending", "running", "waiting_input", "paused", "orphaned"})


class OpenWorkspaceRequest(BaseModel):
    path: LocalPath = Field(description="Folder of the workspace")
    init: bool = Field(default=False, description="Create a new workspace in the folder")
    name: str | None = Field(default=None, max_length=200)
    locale: Literal["en", "zh-CN"] | None = None


def job_json(info: Any) -> dict[str, Any]:
    """Web ``Job`` shape of an ``orange_core.jobs.JobInfo`` (``progress: null`` while empty)."""
    if hasattr(info, "api_dict"):
        data = info.api_dict()
    elif isinstance(info, JobInfo) or hasattr(info, "model_dump"):
        data = info.model_dump(mode="json")
    else:
        data = dict(info)
    progress = data.get("progress")
    data["progress"] = progress or None
    data.setdefault("has_report", bool(data.get("report_path") or data.get("has_report")))
    return data


def workspace_ref(ow: OpenWorkspace) -> dict[str, Any]:
    ws = ow.workspace
    cfg = ws.config
    return {
        "id": ws.id,
        "name": ws.name,
        "path": str(ws.root),
        "ui_locale": cfg.locale.ui_locale,
        "agent_language": cfg.locale.agent_language,
        "paper_language": cfg.locale.paper_language,
        "missing": False,
        "open": True,
        "read_only": ws.read_only,
        "read_only_reason": ws.read_only_reason,
        "schema_version": cfg.schema_version,
        "storage_warnings": list(ws.storage_warnings),
        "cache_location": "home" if ws.paths.cache_relocated else "workspace",
    }


def running_jobs(ow: OpenWorkspace) -> list[dict[str, Any]]:
    service = ow.jobs
    if service is None:
        return []
    try:
        infos = service.running()
    except Exception:  # the summary must render even if the job slice misbehaves
        log.exception("listing running jobs of %s failed", ow.id)
        return []
    return [job_json(i) for i in infos if str(getattr(i, "state", "running")) in ACTIVE_JOB_STATES]


def workspace_summary(ow: OpenWorkspace) -> dict[str, Any]:
    ws = ow.workspace
    # last_seq first: everything after it arrives over SSE, so the UI never misses an event.
    last_seq = ws.state.last_seq
    counts = Counter(p.status.value for p in list(ws.state.points.points.values()))
    inbox = ow.questions.summary()
    return {
        **workspace_ref(ow),
        "last_seq": last_seq,
        "counts_by_status": dict(counts),
        "points_total": sum(counts.values()),
        "open_questions": inbox.open,
        "blocking_questions": inbox.open_blocking,
        "running_jobs": running_jobs(ow),
        "budget": budget_summary(ow),
    }


@router.get("/workspaces")
def list_workspaces(state: StateDep) -> dict[str, Any]:
    """Registered workspaces, most recently opened first."""
    return items(state.workspaces.list())


@router.post("/workspaces")
def open_workspace(
    state: StateDep, response: Response, body: Annotated[OpenWorkspaceRequest, Body()]
) -> dict[str, Any]:
    """Open the workspace in ``path`` or (``init: true``) create one there."""
    ow = state.workspaces.open_or_init(body.path, init=body.init, name=body.name, locale=body.locale)
    response.status_code = 201 if body.init else 200
    return workspace_ref(ow)


@router.get("/workspaces/{ws}")
def get_workspace_summary(ow: WorkspaceDep) -> dict[str, Any]:
    """Counts by status, open / blocking questions, running jobs, budget and ``last_seq``."""
    return workspace_summary(ow)


@router.delete("/workspaces/{ws}")
def remove_workspace(
    ws: str,
    state: StateDep,
    path: Annotated[
        str | None,
        Query(description="Registered path shown to the user; refuses if the entry moved meanwhile"),
    ] = None,
    cancel_jobs: Annotated[
        bool,
        Query(
            description="True when the caller confirmed that unfinished jobs of a missing folder may be cancelled"
        ),
    ] = False,
) -> dict[str, Any]:
    """Remove a workspace from the local registry without touching any file in its folder."""
    return state.workspaces.unregister(ws, expected_path=path, cancel_jobs=cancel_jobs)
