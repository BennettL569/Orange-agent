"""Open workspaces of the server process (one :class:`OpenWorkspace` per workspace id, thread-safe).

The server opens each workspace once and shares the :class:`~orange_core.workspace.Workspace` object
(and its event-log lock, projection and subscribers) between all requests, SSE streams and durable
jobs. Domain services are built once per workspace:

* ``points`` (:class:`~orange_core.points.PointService`, target weights from the venue registry),
  ``questions``, ``budget`` — always available;
* ``jobs`` / ``direction`` — from the exploration engine (``orange_core.explore.jobs`` /
  ``.direction``); ``None`` while that engine is not installed;
* ``services`` — :func:`orange_core.explore.services.build_services` with the server's runtime,
  built lazily on first use (raises ``server.feature_unavailable`` without the engine).

Workspaces are found through the machine registry ``~/.orange/workspaces.json`` (opening / creating
one registers it).
"""

from __future__ import annotations

import importlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.budget import BudgetService
from orange_core.config import load_app_config
from orange_core.points import PointService
from orange_core.questions import QuestionService
from orange_core.venues.loader import VenueRegistry
from orange_core.workspace import (
    Workspace,
    WorkspaceNotFound,
    init_workspace,
    list_registered_workspaces,
    open_workspace,
)

from orange_server.errors import FeatureUnavailable

if TYPE_CHECKING:
    from orange_server.state import AppState

__all__ = [
    "OpenWorkspace",
    "ServiceFactories",
    "WorkspaceManager",
    "optional_import",
    "weight_profile_for",
]

log = logging.getLogger(__name__)

_UNSET: Any = object()


def optional_import(module: str, attr: str | None = None) -> Any:
    """``import module`` (and ``getattr(module, attr)``), or ``None`` when *that* module (or one of its
    parent packages) does not exist yet. Any other import error propagates."""
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing and (module == missing or module.startswith(missing + ".")):
            return None
        raise
    if attr is None:
        return mod
    return getattr(mod, attr, None)


@dataclass
class ServiceFactories:
    """How the exploration-engine services of a workspace are built (tests inject fakes).

    ``jobs`` / ``direction``: ``(workspace) -> service``; ``services``: ``(open_workspace,
    app_state) -> ExploreServices``. ``None`` = not available.
    """

    jobs: Callable[[Workspace], Any] | None = None
    direction: Callable[[Workspace], Any] | None = None
    services: Callable[[OpenWorkspace, AppState], Any] | None = None

    @classmethod
    def default(cls) -> ServiceFactories:
        job_service = optional_import("orange_core.explore.jobs", "JobService")
        direction_service = optional_import("orange_core.explore.direction", "DirectionService")
        build = optional_import("orange_core.explore.services", "build_services")

        services = None
        if build is not None:

            def services(open_ws: OpenWorkspace, state: AppState) -> Any:
                return build(
                    open_ws.workspace,
                    runtime=state.runtime_factory(),
                    app_config=state.app_config,
                    secrets=state.secrets,
                    venues=open_ws.venues,
                )

        return cls(jobs=job_service, direction=direction_service, services=services)


def weight_profile_for(registry: VenueRegistry, target_id: str) -> str:
    """Score-weight profile (``top`` / ``standard`` / ``entry``) of a target venue or tier class.

    Ranked evaluation systems decide: best tier → ``top``, worst tier of a ladder with ≥ 3 tiers →
    ``entry``, anything else → ``standard`` (the best system wins). Workshop / preprint classes are
    ``entry``; unknown targets and membership-only profiles (EI, 北大核心) are ``standard``.
    """
    from orange_core.venues.errors import VenueNotFound
    from orange_core.venues.systems import SystemKind, get_system, tier_index

    try:
        profile = registry.get(target_id)
    except VenueNotFound:
        return "standard"
    except Exception:  # a broken profile must not break scoring
        log.warning("cannot load venue profile %r for score weights", target_id, exc_info=True)
        return "standard"
    order = {"top": 0, "standard": 1, "entry": 2}
    best: str | None = None
    for system_id, rank in profile.systems.items():
        try:
            system = get_system(system_id)
            if system.kind is not SystemKind.RANKED or len(system.tiers) < 2:
                continue
            idx = tier_index(system_id, rank.tier)
        except Exception:
            continue
        n = len(system.tiers)
        name = "top" if idx == 0 else ("entry" if n >= 3 and idx == n - 1 else "standard")
        if best is None or order[name] < order[best]:
            best = name
    if best is not None:
        return best
    slug = profile.id.split("/", 1)[-1]
    if any(word in slug for word in ("workshop", "preprint")):
        return "entry"
    return "standard"


class OpenWorkspace:
    """One open workspace and its domain services (see module docstring)."""

    def __init__(self, workspace: Workspace, manager: WorkspaceManager) -> None:
        self.workspace = workspace
        self.id = workspace.id
        self.lock = threading.RLock()
        self._manager = manager
        self.venues = VenueRegistry.for_workspace(workspace)
        self._profiles: dict[str, str] = {}
        self.points = PointService(workspace, profile_for=self.profile_for)
        self.questions = QuestionService(workspace)
        self.budget = BudgetService(workspace)
        self._jobs: Any = _UNSET
        self._direction: Any = _UNSET
        self._services: Any = _UNSET

    def __repr__(self) -> str:
        return f"<OpenWorkspace {self.id} {self.workspace.root}>"

    @property
    def root(self) -> Path:
        return self.workspace.root

    def profile_for(self, target_id: str) -> str:
        cached = self._profiles.get(target_id)
        if cached is None:
            cached = weight_profile_for(self.venues, target_id)
            self._profiles[target_id] = cached
        return cached

    def reload_venues(self) -> None:
        """Forget cached venue profiles (after a profile import or a ``venue.*`` event)."""
        with self.lock:
            self.venues.reload()
            self._profiles.clear()

    def _lazy(self, name: str, build: Callable[[], Any]) -> Any:
        value = getattr(self, name)
        if value is _UNSET:
            with self.lock:
                value = getattr(self, name)
                if value is _UNSET:
                    value = build()
                    setattr(self, name, value)
        return value

    @property
    def jobs(self) -> Any:
        """``orange_core.explore.jobs.JobService`` for this workspace, or ``None`` if not installed."""
        factory = self._manager.factories.jobs
        return self._lazy("_jobs", lambda: factory(self.workspace) if factory is not None else None)

    @property
    def direction(self) -> Any:
        """``orange_core.explore.direction.DirectionService``, or ``None`` if not installed."""
        factory = self._manager.factories.direction
        return self._lazy("_direction", lambda: factory(self.workspace) if factory is not None else None)

    @property
    def services(self) -> Any:
        """``ExploreServices`` (built on first use with the server's runtime factory)."""
        factory = self._manager.factories.services
        if factory is None:
            raise FeatureUnavailable(
                "the exploration engine is not available in this installation",
                details={"feature": "explore"},
            )
        state = self._manager.app_state
        return self._lazy("_services", lambda: factory(self, state))

    def require_direction(self) -> Any:
        service = self.direction
        if service is None:
            raise FeatureUnavailable(
                "research directions are not available in this installation", details={"feature": "direction"}
            )
        return service

    def close(self) -> None:
        self.workspace.close()


class WorkspaceManager:
    """Opens workspaces on demand and keeps them open for the life of the server (thread-safe)."""

    def __init__(
        self, *, factories: ServiceFactories | None = None, strict_reducers: bool | None = None
    ) -> None:
        self.factories = factories if factories is not None else ServiceFactories.default()
        self._strict = strict_reducers
        self._open: dict[str, OpenWorkspace] = {}
        self._lock = threading.RLock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._app_state: AppState | None = None
        self.on_open: list[Callable[[OpenWorkspace], None]] = []
        """Callbacks run once when a workspace is opened (e.g. the durable-job runner)."""

    def bind(self, app_state: AppState) -> None:
        self._app_state = app_state

    @property
    def app_state(self) -> AppState:
        if self._app_state is None:
            raise RuntimeError("WorkspaceManager is not bound to an AppState")
        return self._app_state

    def _key_lock(self, key: str) -> threading.Lock:
        with self._lock:
            return self._key_locks.setdefault(key, threading.Lock())

    def opened(self) -> list[OpenWorkspace]:
        with self._lock:
            return list(self._open.values())

    def _find_open_by_root(self, root: Path) -> OpenWorkspace | None:
        with self._lock:
            for ow in self._open.values():
                if ow.root == root:
                    return ow
        return None

    def _register(self, workspace: Workspace) -> OpenWorkspace:
        with self._lock:
            existing = self._open.get(workspace.id)
            if existing is not None:
                if existing.workspace is not workspace:
                    workspace.close()
                return existing
            ow = OpenWorkspace(workspace, self)
            self._open[workspace.id] = ow
        for callback in list(self.on_open):
            try:
                callback(ow)
            except Exception:
                log.exception("workspace on_open callback %r failed", callback)
        return ow

    def get(self, ws_id: str) -> OpenWorkspace:
        """The open workspace ``ws_id`` (opened from the registry on first use).

        Raises ``workspace.not_found`` (404) when the id is not registered or its folder is gone.
        """
        with self._lock:
            ow = self._open.get(ws_id)
        if ow is not None:
            return ow
        entry = next((w for w in list_registered_workspaces() if w.id == ws_id), None)
        if entry is None:
            raise WorkspaceNotFound(f"no registered workspace {ws_id!r}", details={"workspace_id": ws_id})
        if not entry.exists:
            raise WorkspaceNotFound(
                f"workspace {ws_id!r} is registered but its folder is missing",
                details={"workspace_id": ws_id, "path": entry.path, "missing": True},
            )
        with self._key_lock(entry.path):
            with self._lock:
                ow = self._open.get(ws_id)
            if ow is not None:
                return ow
            root = Path(entry.path).expanduser().resolve()
            ow = self._find_open_by_root(root)
            if ow is not None:
                return ow
            ws = open_workspace(root, strict_reducers=self._strict)
            return self._register(ws)

    def open_or_init(
        self, path: str | Path, *, init: bool, name: str | None = None, locale: str | None = None
    ) -> OpenWorkspace:
        """Open the workspace at ``path`` or, with ``init``, create it there.

        ``init`` on a folder that already holds a workspace raises ``workspace.already_exists``
        (409); opening a folder without one raises ``workspace.not_found`` (404).
        """
        root = Path(path).expanduser().resolve()
        with self._key_lock(str(root)):
            ow = self._find_open_by_root(root)
            if ow is not None and not init:
                return ow
            if init:
                if locale is None:
                    try:
                        locale = load_app_config().locale.ui_locale
                    except Exception:  # a broken app config must not block creating a workspace
                        locale = "en"
                ws = init_workspace(root, name=name, locale=locale, strict_reducers=self._strict)
            else:
                ws = open_workspace(root, strict_reducers=self._strict)
            return self._register(ws)

    def list(self) -> list[dict[str, Any]]:
        """Registered workspaces (most recently opened first) with open-state information."""
        with self._lock:
            open_by_id = dict(self._open)
        items: list[dict[str, Any]] = []
        for entry in list_registered_workspaces():
            ow = open_by_id.get(entry.id)
            item: dict[str, Any] = {
                "id": entry.id,
                "name": entry.name or Path(entry.path).name,
                "path": entry.path,
                "missing": not entry.exists,
                "open": ow is not None,
                "last_opened_at": entry.last_opened.isoformat() if entry.last_opened else None,
                "ui_locale": None,
                "read_only": False,
            }
            if ow is not None:
                item["name"] = ow.workspace.name
                item["ui_locale"] = ow.workspace.config.locale.ui_locale
                item["read_only"] = ow.workspace.read_only
            items.append(item)
        return items

    def close_all(self) -> None:
        with self._lock:
            items = list(self._open.values())
            self._open.clear()
        for ow in items:
            try:
                ow.close()
            except Exception:
                log.exception("closing workspace %s failed", ow.id)
