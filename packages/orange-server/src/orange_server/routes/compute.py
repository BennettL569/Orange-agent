"""Compute servers (plan D7, §5.10): ``[compute.backends.<id>]`` of the app config + the connection test.

* ``GET /compute/backends?workspace=`` → ``{items: [BackendView], kinds: [...], default?}``;
  ``local`` (this computer) is always first. With ``workspace`` the project's ``[executors] default``
  is marked (``is_default``) and returned as ``default``.
* ``PUT /compute/backends/{id}`` ``{kind?, host, user?, port?, identity_file?, jump_host?,
  remote_workdir?, connect_timeout_s?, label?, notes?, replace?}`` → the saved server (create or
  replace; ``replace: false`` → 409 ``compute.backend_exists``). There is no password or key field:
  SSH uses the user's agent / ``~/.ssh/config`` / the key file named by ``identity_file`` (a path).
* ``DELETE /compute/backends/{id}`` → 204 (``local`` → 422 ``compute.builtin_backend``).
* ``POST /compute/backends/{id}/test`` → :class:`~orange_core.compute.CheckReport` JSON. Connection
  problems are a normal answer (``ok: false`` + ``code``), not an HTTP error. It can take up to
  ``connect_timeout_s`` per connection (server + jump hops) plus 20 s.
* ``PUT /workspaces/{ws}/compute/default`` ``{backend}`` → ``{default}``: writes ``[executors]
  default`` of ``orange.toml`` (unknown id → 404 ``compute.backend_not_found``).

Orange does not run experiments: every backend reports ``execution: "planned"`` (a historical value).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Query, Response
from orange_core.compute import (
    available_kinds,
    check_backend,
    known_backend_ids,
    list_backends,
    remove_backend,
    save_backend,
)
from orange_core.compute.errors import BackendNotFound
from orange_core.config import patch_config
from pydantic import BaseModel, ConfigDict, Field

from orange_server.routes import ActorDep, StateDep, WorkspaceDep, items

router = APIRouter(tags=["compute"])


class SaveBackendRequest(BaseModel):
    """No password / key field on purpose: unknown fields (``password`` …) are refused (422)."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field("ssh", max_length=32)
    host: str | None = Field(default=None, max_length=253)
    user: str | None = Field(default=None, max_length=64)
    port: int | None = Field(default=None, ge=1, le=65535)
    identity_file: str | None = Field(default=None, max_length=4096)
    jump_host: str | None = Field(default=None, max_length=1024)
    remote_workdir: str | None = Field(default=None, max_length=4096)
    connect_timeout_s: int | None = Field(default=None, ge=1, le=120)
    label: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=5_000)
    replace: bool = True


class DefaultBackendRequest(BaseModel):
    backend: str = Field(min_length=1, max_length=64)


def _kinds() -> list[dict[str, Any]]:
    return [
        {"kind": k.kind, "builtin": k.builtin, "available": k.available, "source": k.source, "error": k.error}
        for k in available_kinds().values()
    ]


@router.get("/compute/backends")
def get_backends(
    state: StateDep,
    workspace: Annotated[str | None, Query(description="Mark this project's default backend")] = None,
) -> dict[str, Any]:
    """``local`` plus the configured compute servers; never contains a secret (there are none)."""
    project = state.workspaces.get(workspace).workspace.config if workspace else None
    views = list_backends(state.app_config, project)
    extra: dict[str, Any] = {"kinds": _kinds()}
    if project is not None:
        extra["default"] = project.executors.default
    return items([v.model_dump(mode="json") for v in views], **extra)


@router.put("/compute/backends/{backend_id}")
def put_backend(
    state: StateDep, backend_id: str, body: Annotated[SaveBackendRequest, Body()]
) -> dict[str, Any]:
    """Create or replace ``[compute.backends.<backend_id>]`` in ``config.toml``."""
    values = body.model_dump(exclude={"replace"})
    if values.get("connect_timeout_s") is None:
        values.pop("connect_timeout_s")
    updated = state.edit_app_config(
        lambda current: save_backend(current, backend_id, values, replace=body.replace)
    )
    view = next(v for v in list_backends(updated) if v.id == backend_id)
    return view.model_dump(mode="json")


@router.delete("/compute/backends/{backend_id}", status_code=204, response_class=Response)
def delete_backend(state: StateDep, backend_id: str) -> Response:
    state.edit_app_config(lambda current: remove_backend(current, backend_id))
    return Response(status_code=204)


@router.post("/compute/backends/{backend_id}/test")
def test_backend(state: StateDep, backend_id: str) -> dict[str, Any]:
    """Connection check (``ssh -o BatchMode=yes …`` for SSH servers). Bounded by
    ``ConnectTimeout`` per connection (server + jump hops) plus 20 s for the probe: 30 s with the
    defaults, at most ``orange_core.compute.ssh.MAX_CHECK_SECONDS`` (620 s)."""
    return check_backend(state.app_config, backend_id).model_dump(mode="json")


@router.put("/workspaces/{ws}/compute/default")
def put_default_backend(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[DefaultBackendRequest, Body()]
) -> dict[str, Any]:
    """Set the project's ``[executors] default`` (``local`` or a configured server id)."""
    if body.backend not in known_backend_ids(state.app_config):
        raise BackendNotFound(
            f"no compute server {body.backend!r} is configured", details={"backend": body.backend}
        )
    ws = ow.workspace
    with ws.transaction():
        ws.save_config(patch_config(ws.config, {"executors": {"default": body.backend}}), actor=actor)
    return {"default": ws.config.executors.default}
