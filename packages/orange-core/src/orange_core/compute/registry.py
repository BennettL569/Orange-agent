"""Backend kinds: the built-ins (``local``, ``ssh``) and plugins (entry-point group
``orange.compute_backends``).

Plugin contract
---------------
A distribution adds a backend kind by declaring an entry point in the group
``orange.compute_backends``; the entry-point **name is the kind**, its value an importable factory::

    [project.entry-points."orange.compute_backends"]
    slurm = "orange_slurm:create_backend"

    # orange_slurm/__init__.py
    def create_backend(backend_id: str, config: ComputeBackendConfig) -> ComputeBackend: ...

``config`` is the validated ``[compute.backends.<id>]`` table (:class:`~orange_core.config.
ComputeBackendConfig`); plugin-specific keys are in ``config.model_extra``. The returned object must
satisfy :class:`~orange_core.compute.backend.ComputeBackend` (``describe``, ``check``, and the
execution methods — which may raise :class:`~orange_core.compute.errors.ExecutionNotAvailable`).

Rules: kind names are lower-case (``[a-z][a-z0-9_-]*``); a plugin can never replace a built-in kind
(``local``, ``ssh``); a plugin that fails to import is reported (``KindInfo.error``) and never
breaks Orange; plugins are discovered once per process (``refresh=True`` re-reads them).
Installing a plugin is installing code: only install plugins you trust.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata
from typing import TYPE_CHECKING, Any

from orange_core.compute.backend import ComputeBackend
from orange_core.compute.errors import BackendPluginFailed, UnknownBackendKind
from orange_core.compute.local import LOCAL_BACKEND_ID, LocalBackend
from orange_core.compute.ssh import SshBackend

if TYPE_CHECKING:
    from orange_core.config import ComputeBackendConfig

__all__ = [
    "BUILTIN_KINDS",
    "ENTRY_POINT_GROUP",
    "BackendFactory",
    "KindInfo",
    "available_kinds",
    "create_backend",
    "local_backend",
    "register_kind",
    "unregister_kind",
]

log = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "orange.compute_backends"
BUILTIN_KINDS = ("local", "ssh")
_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

BackendFactory = Callable[[str, "ComputeBackendConfig"], ComputeBackend]


@dataclass(frozen=True)
class KindInfo:
    """One backend kind."""

    kind: str
    builtin: bool
    factory: BackendFactory | None
    source: str | None = None
    """Distribution name (plugins) or ``orange-core``."""
    error: str | None = None
    """Why a plugin could not be loaded (``factory`` is then ``None``)."""

    @property
    def available(self) -> bool:
        return self.factory is not None


def _ssh_factory(backend_id: str, config: ComputeBackendConfig) -> ComputeBackend:
    return SshBackend(backend_id, config)


def _local_factory(backend_id: str, config: ComputeBackendConfig) -> ComputeBackend:
    return LocalBackend(backend_id)


_BUILTINS: dict[str, KindInfo] = {
    "local": KindInfo("local", True, _local_factory, "orange-core"),
    "ssh": KindInfo("ssh", True, _ssh_factory, "orange-core"),
}

_lock = threading.Lock()
_plugins: dict[str, KindInfo] | None = None
_registered: dict[str, KindInfo] = {}


def _entry_points() -> list[Any]:
    try:
        return list(metadata.entry_points(group=ENTRY_POINT_GROUP))
    except Exception as exc:  # broken metadata of an unrelated distribution
        log.warning("could not read entry points %s: %s", ENTRY_POINT_GROUP, exc)
        return []


def _discover() -> dict[str, KindInfo]:
    found: dict[str, KindInfo] = {}
    for ep in _entry_points():
        name = str(getattr(ep, "name", ""))
        dist = getattr(getattr(ep, "dist", None), "name", None)
        if not _KIND_RE.match(name):
            log.warning("ignoring compute backend plugin with invalid kind %r (%s)", name, dist)
            continue
        if name in _BUILTINS:
            log.warning("ignoring plugin %s: it may not replace the built-in kind %r", dist, name)
            continue
        if name in found:
            log.warning(
                "compute backend kind %r is provided twice; keeping the first (%s)", name, found[name].source
            )
            continue
        try:
            factory = ep.load()
        except Exception as exc:
            log.warning("compute backend plugin %r (%s) failed to load: %s", name, dist, exc)
            found[name] = KindInfo(name, False, None, dist, f"{type(exc).__name__}: {exc}")
            continue
        if not callable(factory):
            found[name] = KindInfo(name, False, None, dist, "the entry point is not callable")
            continue
        found[name] = KindInfo(name, False, factory, dist)
    return found


def available_kinds(*, refresh: bool = False) -> dict[str, KindInfo]:
    """Built-in kinds, then plugins (entry points + :func:`register_kind`), keyed by kind."""
    global _plugins
    with _lock:
        if _plugins is None or refresh:
            _plugins = _discover()
        plugins = dict(_plugins)
        registered = dict(_registered)
    return {**_BUILTINS, **plugins, **{k: v for k, v in registered.items() if k not in _BUILTINS}}


def register_kind(kind: str, factory: BackendFactory, *, source: str | None = None) -> None:
    """Add a kind programmatically (tests, embedding); built-in kinds cannot be replaced."""
    if not _KIND_RE.match(kind):
        raise ValueError(f"invalid backend kind {kind!r}")
    if kind in _BUILTINS:
        raise ValueError(f"{kind!r} is a built-in backend kind")
    with _lock:
        _registered[kind] = KindInfo(kind, False, factory, source or "registered")


def unregister_kind(kind: str) -> None:
    with _lock:
        _registered.pop(kind, None)


def local_backend() -> ComputeBackend:
    """This computer (``local``)."""
    return LocalBackend(LOCAL_BACKEND_ID)


def create_backend(backend_id: str, config: ComputeBackendConfig) -> ComputeBackend:
    """Build the backend for ``[compute.backends.<backend_id>]``.

    Raises :class:`UnknownBackendKind` (no such kind), :class:`BackendPluginFailed` (plugin broken).
    """
    kinds = available_kinds()
    info = kinds.get(config.kind)
    if info is None:
        raise UnknownBackendKind(
            f"no backend kind {config.kind!r} is available",
            details={"backend": backend_id, "kind": config.kind, "known": sorted(kinds)},
        )
    if info.factory is None:
        raise BackendPluginFailed(
            f"the plugin for backend kind {config.kind!r} could not be loaded",
            details={"backend": backend_id, "kind": config.kind, "plugin": info.source, "error": info.error},
        )
    try:
        backend = info.factory(backend_id, config)
    except Exception as exc:
        if info.builtin and hasattr(exc, "code"):
            raise
        raise BackendPluginFailed(
            f"the plugin for backend kind {config.kind!r} failed: {exc}",
            details={"backend": backend_id, "kind": config.kind, "plugin": info.source, "error": str(exc)},
        ) from exc
    if not isinstance(backend, ComputeBackend):
        raise BackendPluginFailed(
            f"the plugin for backend kind {config.kind!r} returned an object that is not a compute backend",
            details={"backend": backend_id, "kind": config.kind, "plugin": info.source},
        )
    return backend
