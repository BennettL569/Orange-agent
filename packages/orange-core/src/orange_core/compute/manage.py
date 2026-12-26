"""Managing compute servers in ``~/.orange/config.toml`` (``[compute.backends.<id>]``).

Pure functions over :class:`~orange_core.config.AppConfig`: they return a new config and never save
it (the server does, with its read-modify-write ``edit_app_config``). Passwords and private keys
are never accepted: SSH uses the user's agent, ``~/.ssh/config`` or the key file named by
``identity_file`` (a path).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orange_core.compute.backend import CheckReport, ComputeBackend
from orange_core.compute.errors import (
    BackendExists,
    BackendNotFound,
    BuiltinBackend,
    InvalidBackendConfig,
    UnknownBackendKind,
)
from orange_core.compute.local import LOCAL_BACKEND_ID
from orange_core.compute.registry import available_kinds, create_backend, local_backend
from orange_core.config import BACKEND_ID_RE, AppConfig, ComputeBackendConfig, ProjectConfig

__all__ = [
    "BackendView",
    "backend_view",
    "check_backend",
    "get_backend",
    "known_backend_ids",
    "list_backends",
    "project_default_backend",
    "remove_backend",
    "save_backend",
]

_FIELDS = (
    "kind",
    "host",
    "user",
    "port",
    "identity_file",
    "jump_host",
    "remote_workdir",
    "connect_timeout_s",
    "label",
    "notes",
)


class BackendView(BaseModel):
    """What ``orange compute list`` and the settings page show (never a secret: there are none)."""

    model_config = ConfigDict(frozen=True)

    id: str
    kind: str
    label: str | None = None
    host: str | None = None
    user: str | None = None
    port: int | None = None
    identity_file: str | None = None
    jump_host: str | None = None
    remote_workdir: str | None = None
    connect_timeout_s: int | None = None
    notes: str | None = None
    builtin: bool = False
    configured: bool = False
    kind_available: bool = True
    """False when the kind's plugin is not installed / failed to load."""
    execution: str = "planned"
    """``planned``: Orange does not run experiments on it (import results instead; the value name is historical)."""
    is_default: bool = False
    """The project's ``[executors] default`` (only when a project is given)."""
    extra: dict[str, Any] = Field(default_factory=dict)


def _check_id(backend_id: str) -> str:
    if backend_id == LOCAL_BACKEND_ID:
        raise BuiltinBackend("'local' is this computer; it is built in", details={"backend": backend_id})
    if not BACKEND_ID_RE.match(backend_id or ""):
        raise InvalidBackendConfig(
            "backend ids are lower-case letters, digits, '-' and '_' (at most 64)",
            details={"backend": backend_id, "field": "id", "reason": "invalid_id"},
        )
    return backend_id


def backend_view(
    backend_id: str, cfg: ComputeBackendConfig | None, *, default: str | None = None
) -> BackendView:
    if cfg is None:
        return BackendView(
            id=LOCAL_BACKEND_ID,
            kind="local",
            builtin=True,
            configured=False,
            is_default=default == LOCAL_BACKEND_ID,
        )
    kinds = available_kinds()
    info = kinds.get(cfg.kind)
    return BackendView(
        id=backend_id,
        kind=cfg.kind,
        label=cfg.label,
        host=cfg.host,
        user=cfg.user,
        port=cfg.port,
        identity_file=cfg.identity_file,
        jump_host=cfg.jump_host,
        remote_workdir=cfg.remote_workdir,
        connect_timeout_s=cfg.connect_timeout_s,
        notes=cfg.notes,
        configured=True,
        kind_available=bool(info and info.available),
        is_default=default == backend_id,
        extra=dict(cfg.model_extra or {}),
    )


def project_default_backend(project: ProjectConfig | None) -> str:
    """``[executors] default`` of a project (``local`` without a project)."""
    return project.executors.default if project is not None else LOCAL_BACKEND_ID


def list_backends(app: AppConfig, project: ProjectConfig | None = None) -> list[BackendView]:
    """``local`` first, then the configured servers in config order."""
    default = project_default_backend(project) if project is not None else None
    out = [backend_view(LOCAL_BACKEND_ID, None, default=default)]
    out.extend(backend_view(bid, cfg, default=default) for bid, cfg in app.compute.backends.items())
    return out


def get_backend(app: AppConfig, backend_id: str) -> ComputeBackend:
    """The backend object for ``backend_id`` (``local`` or a configured server)."""
    if backend_id == LOCAL_BACKEND_ID:
        return local_backend()
    cfg = app.compute.backends.get(backend_id)
    if cfg is None:
        raise BackendNotFound(
            f"no compute server {backend_id!r} is configured", details={"backend": backend_id}
        )
    return create_backend(backend_id, cfg)


def check_backend(app: AppConfig, backend_id: str) -> CheckReport:
    """Run the connection check of one backend (never raises for connection problems)."""
    return get_backend(app, backend_id).check()


def save_backend(
    app: AppConfig, backend_id: str, values: dict[str, Any], *, replace: bool = True
) -> AppConfig:
    """Add or (with ``replace``) overwrite ``[compute.backends.<backend_id>]``; returns the new config.

    ``values`` holds the fields of :class:`~orange_core.config.ComputeBackendConfig`; empty strings
    mean "not set". Raises :class:`InvalidBackendConfig` with ``details.field`` for a bad value,
    :class:`UnknownBackendKind`, :class:`BackendExists` (``replace=False``) or :class:`BuiltinBackend`.
    """
    _check_id(backend_id)
    unknown = sorted(set(values) - set(_FIELDS))
    if unknown:
        raise InvalidBackendConfig(
            f"unknown field(s): {', '.join(unknown)}",
            details={"backend": backend_id, "field": unknown[0], "reason": "unknown_field"},
        )
    data = {k: (v.strip() if isinstance(v, str) else v) for k, v in values.items()}
    data = {k: v for k, v in data.items() if v not in (None, "")}
    kind = str(data.get("kind") or "ssh")
    kinds = available_kinds()
    if kind not in kinds or kind == "local":
        raise UnknownBackendKind(
            f"no backend kind {kind!r} is available",
            details={"backend": backend_id, "kind": kind, "known": sorted(k for k in kinds if k != "local")},
        )
    existing = app.compute.backends.get(backend_id)
    if existing is not None and not replace:
        raise BackendExists(
            f"a compute server named {backend_id!r} already exists", details={"backend": backend_id}
        )
    extra = dict(existing.model_extra or {}) if existing is not None and existing.kind == kind else {}
    try:
        cfg = ComputeBackendConfig.model_validate({**extra, **data, "kind": kind})
    except ValidationError as exc:
        err = exc.errors(include_url=False)[0]
        field = ".".join(str(p) for p in err["loc"]) or "config"
        raise InvalidBackendConfig(
            f"{field}: {err['msg']}",
            details={"backend": backend_id, "field": field, "reason": "invalid", "message": err["msg"]},
        ) from None
    backends = {**app.compute.backends, backend_id: cfg}
    return app.model_copy(update={"compute": app.compute.model_copy(update={"backends": backends})})


def remove_backend(app: AppConfig, backend_id: str) -> AppConfig:
    """Remove ``[compute.backends.<backend_id>]``; raises :class:`BackendNotFound` / :class:`BuiltinBackend`."""
    if backend_id == LOCAL_BACKEND_ID:
        raise BuiltinBackend(
            "'local' is this computer; it cannot be removed", details={"backend": backend_id}
        )
    if backend_id not in app.compute.backends:
        raise BackendNotFound(
            f"no compute server {backend_id!r} is configured", details={"backend": backend_id}
        )
    backends = {k: v for k, v in app.compute.backends.items() if k != backend_id}
    section = app.compute.model_copy(update={"backends": backends})
    return app.model_copy(update={"compute": section})


def known_backend_ids(app: AppConfig) -> list[str]:
    return [LOCAL_BACKEND_ID, *app.compute.backends]
