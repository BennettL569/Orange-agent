"""``GET/PUT /workspaces/{ws}/direction`` and ``POST …/direction/subdirections``.

Backed by ``orange_core.explore.direction.DirectionService`` (``get`` / ``set_text`` /
``select_subdirections``, ``expected_revision`` → 409 ``conflict``). The view is normalised to the
web shape: ``{text, checklist: [{item, present, value, evidence}], kind: rough|detailed|null,
revision, updated_at, last_scan_job_id, subdirections: [{id, title, summary, heat, competition,
compute, venue_match, selected, key_works}]}`` (the engine's ``coarse`` is reported as ``rough``,
``compute_need`` as ``compute``). ``POST …/direction/scan`` starts a job and lives with the job routes.

``PUT …/direction`` that changes the text starts an ``analyze`` job (server-jobs) so the clarification
checklist fills in: the response is the updated direction right away (``analysis_pending: true``,
``analyze_job_id``); the analysis arrives as the SSE event ``direction.analyzed``. Without durable
jobs (or an empty text) no analysis is started. A failure to start it never fails the edit.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Body
from fastapi.concurrency import run_in_threadpool
from orange_core.events import Actor
from orange_core.secrets import redact
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, StateDep, WorkspaceDep
from orange_server.state import AppState
from orange_server.workspaces import OpenWorkspace, optional_import

router = APIRouter(tags=["direction"])
log = logging.getLogger(__name__)

_RUNNER = "orange_server.jobs.runner"

CHECKLIST_ITEMS = ("domain", "problem", "method", "data", "metric", "compute")
_KIND = {"coarse": "rough", "rough": "rough", "detailed": "detailed"}


class PutDirectionRequest(BaseModel):
    text: str = Field(max_length=200_000)
    revision: int = Field(ge=0, description="The revision the edit was based on (stale → 409 conflict)")


class SelectSubdirectionsRequest(BaseModel):
    selected: list[str] = Field(description="Ids of the ticked sub-directions (replaces the selection)")
    revision: int = Field(ge=0)


def _plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def _checklist(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    entries: list[dict[str, Any]] = []
    if isinstance(raw, Mapping):
        ordered = [k for k in CHECKLIST_ITEMS if k in raw] + [k for k in raw if k not in CHECKLIST_ITEMS]
        for key in ordered:
            value = raw[key]
            entry = dict(value) if isinstance(value, Mapping) else {"present": bool(value)}
            entry.setdefault("item", key)
            entries.append(entry)
    else:
        for value in raw:
            if isinstance(value, Mapping):
                entries.append(dict(value))
    return [
        {
            "item": str(e.get("item") or e.get("id") or ""),
            "present": bool(e.get("present", False)),
            "value": e.get("value"),
            "evidence": e.get("evidence"),
        }
        for e in entries
    ]


def _subdirection(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    out = dict(raw)
    out["id"] = str(raw.get("id") or index + 1)
    out["title"] = str(raw.get("title") or "")
    out.setdefault("summary", None)
    out.setdefault("heat", None)
    out.setdefault("competition", None)
    out["compute"] = raw.get("compute", raw.get("compute_need"))
    out.setdefault("venue_match", None)
    out["selected"] = bool(raw.get("selected", False))
    return out


def direction_json(view: Any) -> dict[str, Any]:
    """Web ``Direction`` shape of a DirectionView (its ``api_dict()`` when it has one; tolerant to
    plain dicts and older field names)."""
    data = view.api_dict() if hasattr(view, "api_dict") else _plain(view)
    if not isinstance(data, dict):
        data = {}
    kind = data.get("kind")
    subs = data.get("subdirections") or []
    out = dict(data)
    out.update(
        {
            "text": data.get("text") or "",
            "checklist": _checklist(data.get("checklist")),
            "kind": _KIND.get(str(kind), None) if kind else None,
            "revision": int(data.get("revision") or 0),
            "updated_at": data.get("updated_at"),
            "last_scan_job_id": data.get("last_scan_job_id"),
            "subdirections": [_subdirection(s, i) for i, s in enumerate(subs) if isinstance(s, Mapping)],
        }
    )
    return out


@router.get("/workspaces/{ws}/direction")
def get_direction(ow: WorkspaceDep) -> dict[str, Any]:
    """Direction text, clarification checklist, kind and the scan's sub-directions."""
    return direction_json(ow.require_direction().get())


def _text_key(view: Any) -> str | None:
    """What identifies the direction text of a view: its sha256 (engine) or the text itself."""
    data = view.api_dict() if hasattr(view, "api_dict") else _plain(view)
    if not isinstance(data, dict):
        return None
    sha = data.get("text_sha256")
    if sha:
        return str(sha)
    text = str(data.get("text") or "")
    return text if text.strip() else None


async def start_analysis(state: AppState, ow: OpenWorkspace, actor: Actor) -> str | None:
    """Start an ``analyze`` job for the current direction text; its id, or ``None`` when durable jobs
    are not running here. Failures are logged, never raised (the edit itself succeeded)."""
    runner = optional_import(_RUNNER)
    if runner is None or not state.jobs_enabled or ow.jobs is None:
        return None
    host_module = optional_import("orange_server.jobs.host")
    if host_module is None or host_module.get_host() is None:
        return None
    try:
        job = await runner.start_job(state, ow, "analyze", {}, actor=actor)
    except Exception as exc:
        log.warning("cannot start the direction analysis of %s: %s", ow.id, redact(str(exc))[:200])
        return None
    return str(job.id)


@router.put("/workspaces/{ws}/direction")
async def put_direction(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[PutDirectionRequest, Body()]
) -> dict[str, Any]:
    """Replace ``direction/direction.md`` (409 ``conflict`` when ``revision`` is stale). A changed,
    non-empty text starts the clarification analysis in the background (``analyze`` job)."""
    service = ow.require_direction()

    def edit() -> tuple[Any, Any]:
        before = service.get()
        return before, service.set_text(body.text, expected_revision=body.revision, actor=actor)

    before, view = await run_in_threadpool(edit)
    out = direction_json(view)
    after_key = _text_key(view)
    job_id: str | None = None
    if after_key is not None and after_key != _text_key(before):
        job_id = await start_analysis(state, ow, actor)
    out["analysis_pending"] = job_id is not None
    out["analyze_job_id"] = job_id
    return out


@router.post("/workspaces/{ws}/direction/subdirections")
def select_subdirections(
    ow: WorkspaceDep, actor: ActorDep, body: Annotated[SelectSubdirectionsRequest, Body()]
) -> dict[str, Any]:
    """Tick the sub-directions exploration should cover (``direction.subdirections_selected``)."""
    ids = list(dict.fromkeys(s for s in body.selected if s))
    view = ow.require_direction().select_subdirections(ids, expected_revision=body.revision, actor=actor)
    return direction_json(view)
