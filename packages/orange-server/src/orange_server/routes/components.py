"""Optional components (plan §5.16, D8, D10; ``docs/dev/COMPONENTS.md``).

* ``GET /components`` → ``{items: [ComponentView]}``;
* ``GET /components/{id}`` → one view with ``progress``, ``log_tail``, ``error``, ``record``;
* ``POST /components/{id}/install`` ``{accept_license?}`` → 202 + the view (``installing``). The download
  runs in the background; poll ``GET /components/{id}``. Refusals: ``components.unknown`` (404),
  ``components.unsupported_platform`` / ``components.license_not_accepted`` (422),
  ``components.install_running`` (409), ``components.uv_missing`` / ``components.docker_unavailable``
  (424), ``components.disk_space`` (507);
* ``POST /components/{id}/cancel`` → the view;
* ``DELETE /components/{id}`` → 204 (idempotent; 409 while installing);
* ``POST /components/{id}/check`` → ``{ok, component, details}`` (runs the self-test / inspects the image).

This is the only place that starts downloads of components, and only on an explicit request. The
server owns one :class:`~orange_core.components.ComponentManager` (its Orange home, its live app
settings); its workers and the GROBID container stop when the server shuts down.
"""

from __future__ import annotations

import threading
from typing import Annotated, Any

from fastapi import APIRouter, Body, Response
from orange_core.components import ComponentManager, set_default_manager, shutdown_all
from pydantic import BaseModel, ConfigDict

from orange_server.routes import StateDep, items
from orange_server.state import AppState

router = APIRouter(tags=["components"])

_KEY = "component_manager"
_LOCK = threading.Lock()


class InstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accept_license: bool = False
    """Accept the licence of a component that needs it (MinerU)."""


def attach(state: AppState, manager: ComponentManager | None = None) -> ComponentManager:
    """Give ``state`` its component manager (tests pass one with a fake runner) and stop the component
    processes at shutdown."""
    with _LOCK:
        existing = state.extras.get(_KEY)
        if existing is not None and manager is None:
            return existing
        manager = manager or ComponentManager(state.settings.home, app_config=lambda: state.app_config)
        state.extras[_KEY] = manager
        set_default_manager(manager)
        state.on_shutdown(manager.shutdown)
        state.on_shutdown(shutdown_all)
        return manager


def component_manager(state: AppState) -> ComponentManager:
    return state.extras.get(_KEY) or attach(state)


def _view(manager: ComponentManager, component_id: str) -> dict[str, Any]:
    return manager.status(component_id).model_dump(mode="json")


@router.get("/components")
def list_components(state: StateDep) -> dict[str, Any]:
    """Every optional component with its state (no download, no check run)."""
    manager = component_manager(state)
    return items([v.model_dump(mode="json") for v in manager.list()])


@router.get("/components/{component_id}")
def get_component(state: StateDep, component_id: str) -> dict[str, Any]:
    return _view(component_manager(state), component_id)


@router.post("/components/{component_id}/install", status_code=202)
def install_component(
    state: StateDep, component_id: str, body: Annotated[InstallRequest | None, Body()] = None
) -> dict[str, Any]:
    """Start downloading and installing ``component_id`` (background; poll ``GET /components/{id}``)."""
    manager = component_manager(state)
    accept = body.accept_license if body is not None else False
    return manager.install(component_id, accept_license=accept).model_dump(mode="json")


@router.post("/components/{component_id}/cancel")
def cancel_component(state: StateDep, component_id: str) -> dict[str, Any]:
    manager = component_manager(state)
    return manager.cancel(component_id).model_dump(mode="json")


@router.delete("/components/{component_id}", status_code=204, response_class=Response)
def remove_component(state: StateDep, component_id: str) -> Response:
    component_manager(state).remove(component_id)
    return Response(status_code=204)


@router.post("/components/{component_id}/check")
def check_component(state: StateDep, component_id: str) -> dict[str, Any]:
    """Is the installed component usable? (uv: loads the model offline and runs one request; docker:
    the image is present — GROBID also starts and answers.) Can take a minute."""
    return component_manager(state).check(component_id)
