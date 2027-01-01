"""REST routes (ARCHITECTURE.md §7, docs/dev/API-WEB-EXPECTATIONS.md), all mounted under ``/api``.

Shared FastAPI dependencies live here:

* :func:`get_state` — the :class:`~orange_server.state.AppState`;
* :func:`get_workspace` — the :class:`~orange_server.workspaces.OpenWorkspace` for the ``{ws}`` path
  parameter (404 ``workspace.not_found``);
* :func:`get_actor` — ``Actor.user(via=<X-Orange-Client>)`` for events written on behalf of the user.

Handlers that call domain services are plain ``def`` (FastAPI runs them in its thread pool): domain
calls may block on the workspace event-log lock.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from orange_core.events import Actor
from pydantic import AfterValidator, Field

from orange_server.state import AppState
from orange_server.workspaces import OpenWorkspace

__all__ = [
    "ActorDep",
    "LocalPath",
    "StateDep",
    "WorkspaceDep",
    "api_routers",
    "get_actor",
    "get_state",
    "get_workspace",
    "items",
]

_KNOWN_CLIENTS = frozenset({"cli", "web"})


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("the path contains a NUL character")
    return value


LocalPath = Annotated[str, Field(min_length=1, max_length=4096), AfterValidator(_no_nul)]
"""A file-system path in a request body (no NUL: ``os`` calls would raise ``ValueError``)."""


def get_state(request: Request) -> AppState:
    return request.app.state.orange


def get_workspace(
    request: Request, ws: Annotated[str, Path(description="Workspace id (registry UUID)")]
) -> OpenWorkspace:
    """The open workspace of the request. A hand edit of its ``orange.toml`` is taken in first
    (:meth:`OpenWorkspace.check_config_file`; what it took in is left in
    ``request.state.config_taken_in`` for ``POST …/config/reload``)."""
    ow = get_state(request).workspaces.get(ws)
    taken = ow.check_config_file()
    if taken is not None:
        request.state.config_taken_in = taken
    ow.check_venue_files()
    return ow


def get_actor(request: Request) -> Actor:
    client = getattr(request.state, "orange_client", None)
    return Actor.user(client if client in _KNOWN_CLIENTS else "api")


StateDep = Annotated[AppState, Depends(get_state)]
WorkspaceDep = Annotated[OpenWorkspace, Depends(get_workspace)]
ActorDep = Annotated[Actor, Depends(get_actor)]


def items(values: list[Any], **extra: Any) -> dict[str, Any]:
    """List response ``{"items": [...]}`` (plus optional extra keys)."""
    return {"items": values, **extra}


def api_routers() -> list[APIRouter]:
    """Every server-core router, in registration order (all are mounted under ``/api``)."""
    from orange_server.routes import (
        apis,
        app_config,
        budget,
        components,
        compute,
        config,
        datasets,
        direction,
        doctor,
        history,
        judgement,
        kb,
        meta,
        models,
        papers,
        plans,
        points,
        privacy,
        providers,
        questions,
        references,
        repro,
        results,
        runs,
        skills,
        storage,
        updates,
        venue_profiles,
        venues,
        workspaces,
    )
    from orange_server.sse import router as sse_router

    return [
        meta.router,
        workspaces.router,
        app_config.router,
        config.router,
        direction.router,
        judgement.router,  # before ``/points/{pid}/{action}``, which would take ``/points/{pid}/rating``
        points.router,
        plans.router,  # two segments after the point: ``/points/{pid}/{action}`` does not take them
        questions.router,
        venues.router,
        venue_profiles.router,
        budget.router,
        runs.router,
        datasets.router,
        results.router,
        repro.router,
        papers.router,
        references.router,
        sse_router,
        models.router,
        providers.router,
        apis.router,
        privacy.router,
        compute.router,
        components.router,
        kb.router,
        skills.router,
        doctor.router,
        history.router,
        storage.router,
        updates.router,
    ]
