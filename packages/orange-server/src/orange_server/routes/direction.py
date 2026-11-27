"""``GET/PUT /workspaces/{ws}/direction`` and ``POST …/direction/subdirections``.

Backed by ``orange_core.explore.direction.DirectionService`` (``get`` / ``set_text`` /
``select_subdirections``, ``expected_revision`` → 409 ``conflict``). The view is normalised to the
web shape: ``{text, checklist: [{item, present, value, evidence}], kind: rough|detailed|null,
revision, updated_at, last_scan_job_id, subdirections: [{id, title, summary, heat, competition,
compute, venue_match, selected, key_works}]}`` (the engine's ``coarse`` is reported as ``rough``,
``compute_need`` as ``compute``). ``POST …/direction/scan`` starts a job and lives with the job routes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Body
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, WorkspaceDep

router = APIRouter(tags=["direction"])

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


@router.put("/workspaces/{ws}/direction")
def put_direction(
    ow: WorkspaceDep, actor: ActorDep, body: Annotated[PutDirectionRequest, Body()]
) -> dict[str, Any]:
    """Replace ``direction/direction.md`` (409 ``conflict`` when ``revision`` is stale)."""
    view = ow.require_direction().set_text(body.text, expected_revision=body.revision, actor=actor)
    return direction_json(view)


@router.post("/workspaces/{ws}/direction/subdirections")
def select_subdirections(
    ow: WorkspaceDep, actor: ActorDep, body: Annotated[SelectSubdirectionsRequest, Body()]
) -> dict[str, Any]:
    """Tick the sub-directions exploration should cover (``direction.subdirections_selected``)."""
    ids = list(dict.fromkeys(s for s in body.selected if s))
    view = ow.require_direction().select_subdirections(ids, expected_revision=body.revision, actor=actor)
    return direction_json(view)
