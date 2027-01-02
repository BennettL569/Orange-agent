"""Open workspaces of the server process (one :class:`OpenWorkspace` per workspace id, thread-safe).

The server opens each workspace once and shares the :class:`~orange_core.workspace.Workspace` object
(and its event-log lock, projection and subscribers) between all requests, SSE streams and durable
jobs. Domain services are built once per workspace:

* ``points`` (:class:`~orange_core.points.PointService`, target weights from the venue registry),
  ``questions``, ``budget``, ``experiments`` (imported runs and the ledger), ``plans`` (experiment plans),
  ``papers`` (paper projects) — always available;
* ``jobs`` / ``direction`` — from the exploration engine (``orange_core.explore.jobs`` /
  ``.direction``); ``None`` while that engine is not installed;
* ``kb`` — the knowledge base (:mod:`orange_server.knowledge`: embedder / reranker roles, kept
  indexed), passed to ``services`` and so to the agents' knowledge tools;
* ``services`` — :func:`orange_core.explore.services.build_services` with the server's runtime,
  built lazily on first use (raises ``server.feature_unavailable`` without the engine) and rebuilt
  after every app-config change (:meth:`OpenWorkspace.invalidate_services`): the bundle captures the
  app config (routing, catalog, literature API settings). Other bundles derived from the app config
  (e.g. the demo-mode services of server-jobs) are cached with :meth:`OpenWorkspace.cached_service`
  and dropped by the same invalidation.

Generated point views (``points/<id>-<slug>/point.md`` …, :mod:`orange_core.points.views`) are kept
current while a workspace is open: they are written for every point when it is opened and rewritten
after every commit that changes a point, so ``orange point sync`` always finds them.

Target score weights use the engine's mapping (:func:`orange_core.explore.services.tier_weight_profile`)
so REST, jobs and conclusions always rank points the same way.

Workspaces are found through the machine registry ``~/.orange/workspaces.json`` (opening / creating
one registers it). An id belongs to one folder, the one on that list: opening a *copy* (same ``workspace_id``
in another folder) is refused with ``workspace.duplicate_id`` (409), whether or not the original is open, as
long as the listed folder still holds the project (:func:`orange_core.workspace.ensure_not_a_copy`). A request
that names an id therefore never reaches a copy. When the listed folder is gone, the project was moved and
the list follows it.

Maintenance (:meth:`WorkspaceManager.maintenance`: rolling back to an earlier version, moving the cache)
needs the workspace closed in this process: it is refused while a job is active
(``workspace.jobs_active``, 409) or a chat answer is being written (``workspace.chat_active``, 409: a chat run
keeps writing its conversation and budget markers into the cache folder it found when it started, see
:meth:`WorkspaceManager.begin_chat`); otherwise the workspace is taken out of service (requests get
``workspace.busy``, 503), closed (views, snapshots and the job host's subscription are dropped; SSE streams
end so clients reconnect; writes through a stale reference raise ``workspace.closed``), the operation runs on
the folder, and the workspace is opened again - also when the operation failed. Before the operation runs,
the knowledge-base refreshes of the workspace (``orange_server.knowledge``) are stopped and waited for: they
write the index into the cache folder; a refresh that does not stop within :data:`KB_STOP_TIMEOUT_S` gives
the maintenance up (``workspace.kb_busy``, 409).
"""

from __future__ import annotations

import importlib
import logging
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.budget import BudgetService
from orange_core.config import load_app_config
from orange_core.datasets import DatasetService
from orange_core.errors import ConflictError, OrangeError, ValidationFailed
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.explore.scores_seen import start_record
from orange_core.papers import PaperService
from orange_core.plans import PlanService
from orange_core.plans.files import subscribe_plan_files, write_plan_files
from orange_core.points import PointService
from orange_core.points.views import subscribe_views, write_all_views
from orange_core.questions import QuestionService
from orange_core.secrets import redact
from orange_core.snapshots import hold_snapshots, subscribe_snapshots
from orange_core.venues.loader import VenueRegistry
from orange_core.workspace import (
    DuplicateWorkspaceId,
    Workspace,
    WorkspaceJobsActive,
    WorkspaceNotFound,
    ensure_not_a_copy,
    folder_holds_workspace,
    folder_workspace_id,
    init_workspace,
    list_registered_workspaces,
    open_workspace,
    register_workspace,
    same_folder,
    unregister_workspace,
    workspace_home_cache,
)

from orange_server.errors import ConversationActive, ConversationDeleting, FeatureUnavailable

if TYPE_CHECKING:
    from orange_server.state import AppState

__all__ = [
    "KB_STOP_TIMEOUT_S",
    "DuplicateWorkspaceId",
    "OpenWorkspace",
    "ServiceFactories",
    "WorkspaceBusy",
    "WorkspaceChatActive",
    "WorkspaceKbBusy",
    "WorkspaceManager",
    "WorkspaceMovedBusy",
    "WorkspacePathChanged",
    "WorkspacePathNotAbsolute",
    "WorkspaceRemoveJobsActive",
    "WorkspaceRemoveWouldCancelJobs",
    "optional_import",
    "weight_profile_for",
]


class WorkspacePathNotAbsolute(ValidationFailed):
    """``POST /workspaces`` with a relative path (422)."""

    code = "workspace.path_not_absolute"


log = logging.getLogger(__name__)

#: ``orange.toml`` sections whose change can alter scores, targets or conclusions.
_CONCLUSION_SECTIONS = ("venues.", "budget.")

_UNSET: Any = object()


class WorkspaceBusy(OrangeError):
    """The workspace is being rolled back or its cache moved (:meth:`WorkspaceManager.maintenance`)."""

    code = "workspace.busy"
    http_status = 503


class WorkspaceChatActive(ConflictError):
    """Maintenance was refused: a chat answer is still being written (:meth:`WorkspaceManager.begin_chat`)."""

    code = "workspace.chat_active"


class WorkspaceKbBusy(ConflictError):
    """Maintenance was given up: a knowledge-base refresh of the workspace did not stop within
    :data:`KB_STOP_TIMEOUT_S` (it was writing its index); nothing was changed."""

    code = "workspace.kb_busy"


class WorkspaceRemoveJobsActive(ConflictError):
    """Removing a workspace from the list was refused: jobs are still running or waiting for an
    answer (``details.jobs``: active job ids; ``details.ids``: the same as text)."""

    code = "workspace.remove_jobs_active"


class WorkspaceRemoveWouldCancelJobs(ConflictError):
    """Removing a workspace whose folder is now unreachable was refused because the caller did not
    confirm cancelling its unfinished jobs (``cancel_jobs=true``; ``details.jobs`` / ``details.ids``)."""

    code = "workspace.remove_would_cancel_jobs"


class WorkspacePathChanged(ConflictError):
    """Removing a workspace from the list was refused: the registered path changed meanwhile
    (e.g. a moved folder was reopened at its new place)."""

    code = "workspace.path_changed"


class WorkspaceMovedBusy(ConflictError):
    """The project was moved while a job or chat answer of it is still active in the server."""

    code = "workspace.moved_busy"


#: How long maintenance waits for the knowledge-base refreshes of the closed workspace to stop.
KB_STOP_TIMEOUT_S = 60.0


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
                    runtime=with_llm_cache(state.runtime_factory(), open_ws.workspace, state.settings),
                    app_config=state.app_config,
                    secrets=state.secrets,
                    venues=open_ws.venues,
                    kb=open_ws.kb,
                )

        return cls(jobs=job_service, direction=direction_service, services=services)


def with_llm_cache(runtime: Any, workspace: Workspace, settings: Any) -> Any:
    """``runtime`` behind the LLM request cache when ``settings.llm_cache`` is not ``off`` (tests,
    evals, development only; :mod:`orange_core.llm_cache`). The store is ``settings.llm_cache_dir``
    or the workspace's ``.orange-cache/llm``. The budget wrapper goes around it (``build_services``)."""
    mode = getattr(settings, "llm_cache", "off")
    if mode == "off":
        return runtime
    from orange_core.llm_cache import CachingRuntime, LlmCacheStore

    root = getattr(settings, "llm_cache_dir", None) or workspace.paths.llm_cache
    return CachingRuntime(runtime, LlmCacheStore(root), mode)


def weight_profile_for(registry: VenueRegistry, target_id: str) -> str:
    """Score-weight profile (``top`` / ``standard`` / ``entry``) of a target venue or tier class.

    The exploration engine's mapping (:func:`orange_core.explore.services.tier_weight_profile`, also
    used by ``ExploreServices.profile_for``), so REST and jobs rank and conclude alike. Unknown or
    unreadable targets are ``standard``; without the engine only workshop / preprint classes are
    ``entry``.
    """
    from orange_core.venues.errors import VenueNotFound

    try:
        profile = registry.get(target_id)
    except VenueNotFound:
        return "standard"
    except Exception:  # a broken profile must not break scoring
        log.warning("cannot load venue profile %r for score weights", target_id, exc_info=True)
        return "standard"
    mapping = optional_import("orange_core.explore.services", "tier_weight_profile")
    if mapping is not None:
        return str(mapping(profile.systems, profile.id))
    if "workshop" in profile.id or "preprint" in profile.id:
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
        self._venue_signature: Any = _UNSET
        self._venue_failed: Any = _UNSET
        self._venue_watch_lock = threading.Lock()
        self._profiles: dict[str, str] = {}
        self.points = PointService(workspace, profile_for=self.profile_for)
        self.questions = QuestionService(workspace)
        self.budget = BudgetService(workspace)
        self.experiments = ExperimentService(workspace)
        self.plans = PlanService(workspace)
        self.datasets = DatasetService(workspace)
        self.papers = PaperService(workspace, venues=self.venues)
        self._jobs: Any = _UNSET
        self._direction: Any = _UNSET
        self._services: Any = _UNSET
        self._derived: dict[str, Any] = {}
        self._services_gen = 0
        self._services_gen_lock = threading.Lock()
        self._unsubscribe_views: Callable[[], None] | None = None
        self._unsubscribe_plan_files: Callable[[], None] | None = None
        self._unsubscribe_snapshots: Callable[[], None] | None = None
        self._config_watch_lock = threading.Lock()
        self.log_generation = workspace.events.generation
        """The log these services were built for (:attr:`EventStore.generation`)."""
        self.active_chats = 0
        """Chat runs in progress (:meth:`WorkspaceManager.begin_chat`; changed under the manager's lock)."""
        self.active_chat_threads: Counter[str] = Counter()
        """Chat runs in progress per AG-UI ``threadId`` (same lock as ``active_chats``); a conversation
        with a run registered here cannot be deleted (``chat.conversation_active``)."""
        self.deleting_threads: set[str] = set()
        """Conversations whose delete is in progress (same lock); a new chat run of one is refused
        (``chat.conversation_deleting``) until the delete releases it."""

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

    def check_venue_files(self) -> bool:
        """Notice a change of the own venue profiles (a form, the CLI, a hand edit, another project) and
        mark the verdicts that no longer match (``point.verdicts_outdated``). Called for every request that
        resolves this workspace: one folder listing each when nothing changed. Never raises. Returns
        whether something changed since the last look."""
        signature: Any = None
        try:
            signature = self.venues.signature()
            if signature == self._venue_signature:
                return False
            with self._venue_watch_lock:
                if signature == self._venue_signature:
                    return False
                if self._venue_signature is _UNSET:
                    # something (a recovered job) may have read the files before an edit
                    changed = self.venues.refresh()
                    if changed:
                        self._profiles.clear()
                else:
                    changed = True
                    self.reload_venues()
                if not self.workspace.read_only:
                    with self.workspace.transaction():
                        marked = self.points.outdate_profile_verdicts(self.venues)
                        if changed:
                            self.points.refresh_conclusions(actor=Actor.system("venues"))
                    if (marked or changed) and self._unsubscribe_views is not None:
                        write_all_views(self.workspace)
                self._venue_signature = signature  # only now: a failure is tried again
            return changed
        except Exception:
            if signature != self._venue_failed:  # logged once per state of the files
                self._venue_failed = signature
                log.warning("cannot take in a change of the venue profiles of %s", self.id, exc_info=True)
            return False

    def after_config_change(self, old: Any, changed: list[str], *, actor: Any = None) -> list[str]:
        """Apply a saved / reloaded ``orange.toml`` change (``old``: the config before it, ``changed``:
        its dotted keys): venue profiles and card conclusions are refreshed when targets, budgets or
        weights moved, points whose verification depends on a changed key are flagged ``stale``
        (plan §5.2: ``targets_changed`` / ``config_changed``), and after a ``venues.*`` change every
        point's views are rewritten (the per-target scores of ``venue-fit.md`` moved). Returns the ids
        of the points flagged now. Never raises: the config is already saved; a failure is logged."""
        if not changed or self.workspace.read_only:
            return []
        stale: list[str] = []
        try:
            if any(k.startswith(_CONCLUSION_SECTIONS) for k in changed):
                self.reload_venues()
                self.points.refresh_conclusions(actor=actor)
            stale = self.points.mark_stale_for_config(old, self.workspace.config)
        except Exception:
            log.exception("applying the config change of %s failed", self.id)
        if any(k.startswith("venues.") for k in changed) and self._unsubscribe_views is not None:
            try:
                write_all_views(self.workspace)
            except Exception:
                log.exception("rewriting the point views of %s after a target change failed", self.id)
        return stale

    def reload_config_file(self, *, actor: Any = None) -> dict[str, list[str]]:
        """Take in ``orange.toml`` as it is on disk (a hand edit; ``POST …/config/reload`` and the
        automatic check of :meth:`check_config_file`): ``{"changed": dotted keys, "stale_points": ids}``.
        Raises what :meth:`Workspace.reload_config` raises for a file that cannot be read."""
        ws = self.workspace
        if ws.read_only:  # nothing can be written: the file is only followed
            return {"changed": ws.reload_config(actor=actor), "stale_points": []}
        with hold_snapshots(ws.root):  # the version holds the rewritten point views too
            with ws.transaction():
                old = ws.config
                changed = ws.reload_config(actor=actor)
            stale = self.after_config_change(old, changed, actor=actor)
        return {"changed": changed, "stale_points": stale}

    def check_config_file(self) -> dict[str, list[str]] | None:
        """Pick up a hand edit of ``orange.toml`` (plan §5.1: the file is user-editable; affected points
        become stale). Called for every request that resolves this workspace: one ``stat`` when nothing
        changed. A file that cannot be read (TOML / validation error, newer ``schema_version``) never
        breaks a request: the last valid settings stay, the problem is logged once per version of the
        file. Returns what :meth:`reload_config_file` took in, ``None`` when nothing was."""
        ws = self.workspace
        if not ws.config_file_changed():
            return None
        with self._config_watch_lock:
            if not ws.config_file_changed():  # another request took it in meanwhile
                return None
            try:
                result = self.reload_config_file(actor=Actor.system("config_watch"))
            except Exception as exc:
                ws.mark_config_file_seen()
                log.warning(
                    "workspace %s: orange.toml was edited but cannot be taken in; the last valid settings stay: %s",
                    self.id,
                    redact(str(exc))[:300],
                )
                return None
        if result["changed"]:
            log.info("workspace %s: took in a hand edit of orange.toml (%s)", self.id, ", ".join(result["changed"]))
        return result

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
        """``ExploreServices`` (built on first use with the server's runtime factory; rebuilt after an
        app-config change — running jobs keep the bundle they already hold)."""
        factory = self._manager.factories.services
        if factory is None:
            raise FeatureUnavailable(
                "the exploration engine is not available in this installation",
                details={"feature": "explore"},
            )
        state = self._manager.app_state
        state.refresh_app_config()  # picks up edits of config.toml made outside the server
        value = self._services
        if value is not _UNSET:
            return value
        with self.lock:
            value = self._services
            if value is not _UNSET:
                return value
            generation = self._services_gen
            value = factory(self, state)
            with self._services_gen_lock:
                if self._services_gen == generation:  # not invalidated while building
                    self._services = value
            return value

    @property
    def kb(self) -> Any:
        """The knowledge base of this workspace (:class:`orange_server.knowledge.LiveKnowledgeBase`: a
        stable handle on the knowledge base built from the current ``embedder`` / ``reranker`` routing)."""
        handle = self.__dict__.get("_kb_handle")
        if handle is None:
            from orange_server.knowledge import LiveKnowledgeBase

            with self.lock:
                handle = self.__dict__.get("_kb_handle")
                if handle is None:
                    handle = LiveKnowledgeBase(self, self._manager.app_state)
                    self.__dict__["_kb_handle"] = handle
        return handle

    def cached_service(self, name: str, build: Callable[[], Any]) -> Any:
        """A bundle derived from the app config, built once by ``build()`` and cached under ``name``
        until :meth:`invalidate_services` (like :attr:`services`)."""
        self._manager.app_state.refresh_app_config()  # an edit on disk invalidates first
        value = self._derived.get(name, _UNSET)
        if value is not _UNSET:
            return value
        with self.lock:
            value = self._derived.get(name, _UNSET)
            if value is not _UNSET:
                return value
            generation = self._services_gen
            value = build()
            with self._services_gen_lock:
                if self._services_gen == generation:  # not invalidated while building
                    self._derived[name] = value
            return value

    def invalidate_services(self) -> None:
        """Forget the cached ``ExploreServices`` and every :meth:`cached_service` bundle (the app
        config changed). Never blocks on a build in progress; a build that started before this call
        is not cached."""
        with self._services_gen_lock:
            self._services_gen += 1
            self._services = _UNSET
            self._derived = {}

    # --- generated point views ----------------------------------------------------------------
    def start_views(self) -> None:
        """Write the views of every point and the files of every experiment plan, and keep them current
        (writable workspaces only; a failure is logged and never prevents opening the workspace)."""
        ws = self.workspace
        if ws.read_only or self._unsubscribe_views is not None:
            return
        try:
            self._unsubscribe_views = subscribe_views(ws, composites=self.points.composites)
        except Exception:
            log.exception("cannot keep the point views of %s current", self.id)
            return
        try:
            write_all_views(ws)
        except Exception:
            log.exception("cannot write the point views of %s", self.id)
        try:
            self._unsubscribe_plan_files = subscribe_plan_files(ws)
            write_plan_files(ws)
        except Exception:
            log.exception("cannot keep the experiment plan files of %s current", self.id)
        try:
            # [git] auto_commit: a snapshot after each job, direction change and user point edit
            self._unsubscribe_snapshots = subscribe_snapshots(ws)
        except Exception:
            log.exception("cannot take automatic snapshots of %s", self.id)

    def require_direction(self) -> Any:
        service = self.direction
        if service is None:
            raise FeatureUnavailable(
                "research directions are not available in this installation", details={"feature": "direction"}
            )
        return service

    def stop_views(self) -> None:
        """Unsubscribe generated point views, plan files and automatic git snapshots (idempotent)."""
        for name in ("_unsubscribe_views", "_unsubscribe_plan_files", "_unsubscribe_snapshots"):
            unsubscribe = getattr(self, name)
            setattr(self, name, None)
            if unsubscribe is not None:
                unsubscribe()

    def close(self) -> None:
        self.stop_views()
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
        self.on_close: list[Callable[[OpenWorkspace], None]] = []
        """Callbacks run when an open workspace is closed for maintenance (before it is closed)."""
        self._maintenance: dict[str, Path] = {}
        self._removed: set[str] = set()
        self.host_active_jobs: Callable[[str], list[str]] = lambda _ws: []
        self.host_live_jobs: Callable[[str], list[str]] = lambda _ws: []
        self.host_abandon_jobs: Callable[[str, bool], list[str]] = lambda _ws, _cancel=False: []

    @property
    def strict_reducers(self) -> bool | None:
        """``strict_reducers`` the workspaces are opened with (``None``: the environment decides)."""
        return self._strict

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
            for ws_id, busy_root in self._maintenance.items():
                if same_folder(busy_root, root):
                    raise self._busy(ws_id)
            matches = [ow for ow in self._open.values() if same_folder(ow.root, root)]
        for ow in matches:
            if folder_holds_workspace(root, ow.id):
                return ow
        return None

    def invalidate_services(self) -> None:
        """Drop the cached exploration services of every open workspace (app config changed)."""
        for ow in self.opened():
            ow.invalidate_services()

    def _busy(self, ws_id: str) -> WorkspaceBusy:
        return WorkspaceBusy(
            "the workspace is being rolled back or its cache moved; try again in a moment",
            details={"workspace_id": ws_id},
        )

    @staticmethod
    def _was_removed(ws_id: str) -> WorkspaceNotFound:
        return WorkspaceNotFound(
            f"workspace {ws_id!r} was removed from the list", details={"workspace_id": ws_id}
        )

    def _drop_moved(self, ws_id: str, root: Path) -> None:
        """A project moved to ``root``: close the object open under this id when its folder is gone and no
        chat or job uses it, so that the new folder can be opened. Nothing is written to the old place."""
        with self._lock:
            ow = self._open.get(ws_id)
        if ow is None or same_folder(ow.root, root) or folder_holds_workspace(ow.root, ow.id):
            return
        self._drop(ow)

    def _drop(self, ow: OpenWorkspace) -> bool:
        """Close ``ow`` unless a job, a chat or a maintenance uses it; returns whether it was closed."""
        if self.host_active_jobs(ow.id):
            return False
        with self._lock:
            if self._open.get(ow.id) is not ow or ow.active_chats or ow.id in self._maintenance:
                return False
            del self._open[ow.id]
        for callback in list(self.on_close):
            try:
                callback(ow)
            except Exception:
                log.exception("workspace on_close callback %r failed", callback)
        ow.close()
        self._stop_indexing(ow)
        return True

    @staticmethod
    def _replaced(ow: OpenWorkspace) -> bool:
        """Whether another copy of the project is now in the folder ``ow`` was opened from (two copies changed
        places, an older one was restored): the same id, but not the log that was read."""
        events = ow.workspace.events
        return folder_holds_workspace(ow.root, ow.id) and (
            events.generation != ow.log_generation or events.replaced()
        )

    def _drop_replaced(self, ow: OpenWorkspace) -> bool:
        """Close ``ow`` when its folder holds another copy now, so that it is opened again: its services were
        built for the other content. While a job or chat uses it, it only takes in the log that is there.
        Call it under the key lock of the folder, so that other requests wait for the new object."""
        if not self._replaced(ow):
            return False
        if self._drop(ow):
            return True
        ow.workspace.refresh()
        return False

    def _refuse_other_folder(self, ws_id: str, root: Path) -> None:
        """Raise when the id is open at another folder than ``root``: ``root`` is a copy, or a chat or job
        still uses the folder the project was moved from."""
        with self._lock:
            existing = self._open.get(ws_id)
        if existing is None or same_folder(existing.root, root):
            return
        details = {"workspace_id": ws_id, "open_path": str(existing.root), "requested_path": str(root)}
        if not folder_holds_workspace(existing.root, ws_id):
            raise WorkspaceMovedBusy(
                f"this project was moved from {existing.root} while a job or chat answer "
                "of it is still active in the server",
                details=details,
            )
        raise DuplicateWorkspaceId(f"two folders have the workspace id {ws_id}", details=details)

    def _register(
        self, workspace: Workspace, *, reopen: bool = False, for_job: bool = False, listed: bool = False
    ) -> OpenWorkspace:
        """Keep ``workspace`` open. ``listed``: also put it on the registry list. ``for_job`` (a
        workflow's gate): refuse a project this process removed from the list."""
        self._drop_moved(workspace.id, workspace.root)
        with self._lock:  # a removal marks the id under this lock: it cannot slip in before the listing
            if workspace.id in self._maintenance and not reopen:
                workspace.close()
                raise self._busy(workspace.id)
            if for_job and workspace.id in self._removed:
                workspace.close()
                raise self._was_removed(workspace.id)
            existing = self._open.get(workspace.id)
            if existing is not None and existing.workspace is not workspace:
                workspace.close()
                self._refuse_other_folder(workspace.id, workspace.root)
            if not for_job and not reopen:
                self._removed.discard(workspace.id)
            if listed:
                try:
                    register_workspace(workspace.id, workspace.root, workspace.name)
                except BaseException:
                    if existing is None:
                        workspace.close()
                    raise
            if existing is not None:
                return existing
            ow = OpenWorkspace(workspace, self)
            self._open[workspace.id] = ow
        start_record(workspace.id)
        ow.start_views()
        for callback in list(self.on_open):
            try:
                callback(ow)
            except Exception:
                log.exception("workspace on_open callback %r failed", callback)
        return ow

    @staticmethod
    def _require_present(ow: OpenWorkspace) -> OpenWorkspace:
        if not folder_holds_workspace(ow.root, ow.id):
            raise WorkspaceNotFound(
                f"workspace {ow.id!r} is open but its folder is missing",
                details={"workspace_id": ow.id, "path": str(ow.root), "missing": True},
            )
        return ow

    def get(self, ws_id: str) -> OpenWorkspace:
        """The open workspace ``ws_id`` (opened from the registry on first use).

        Raises ``workspace.not_found`` (404) when the id is not registered or its folder is gone and
        ``workspace.busy`` (503) during maintenance.
        """
        with self._lock:
            if ws_id in self._maintenance:
                raise self._busy(ws_id)
            ow = self._open.get(ws_id)
        if ow is not None and not self._replaced(ow):
            return self._require_present(ow)
        entry = next((w for w in list_registered_workspaces() if w.id == ws_id), None)
        if entry is None:
            raise WorkspaceNotFound(f"no registered workspace {ws_id!r}", details={"workspace_id": ws_id})
        if not entry.exists:
            raise WorkspaceNotFound(
                f"workspace {ws_id!r} is registered but its folder is missing",
                details={"workspace_id": ws_id, "path": entry.path, "missing": True},
            )
        with self._key_lock(_path_lock_key(entry.path)):
            with self._lock:
                if ws_id in self._maintenance:
                    raise self._busy(ws_id)
                ow = self._open.get(ws_id)
            if ow is not None and not self._drop_replaced(ow):
                return self._require_present(ow)
            # Re-check under the key lock: a concurrent unregister may have removed it meanwhile.
            fresh = next((w for w in list_registered_workspaces() if w.id == ws_id), None)
            if fresh is None:
                raise WorkspaceNotFound(
                    f"no registered workspace {ws_id!r}", details={"workspace_id": ws_id}
                )
            if not fresh.exists:
                raise WorkspaceNotFound(
                    f"workspace {ws_id!r} is registered but its folder is missing",
                    details={"workspace_id": ws_id, "path": fresh.path, "missing": True},
                )
            root = Path(fresh.path).expanduser().resolve()
            ow = self._find_open_by_root(root)
            if ow is not None and ow.id == ws_id:
                return self._require_present(ow)
            ws = open_workspace(root, strict_reducers=self._strict, register=False)
            if ws.id != ws_id:  # the folder was replaced since it was looked at
                ws.close()
                raise WorkspaceNotFound(
                    f"workspace {ws_id!r} is registered but its folder is missing",
                    details={"workspace_id": ws_id, "path": fresh.path, "missing": True},
                )
            return self._register(ws, listed=True)

    def open_or_init(
        self,
        path: str | Path,
        *,
        init: bool,
        name: str | None = None,
        locale: str | None = None,
        for_job: bool = False,
    ) -> OpenWorkspace:
        """Open the workspace at ``path`` or, with ``init``, create it there.

        ``init`` on a folder that already holds a workspace raises ``workspace.already_exists``
        (409); opening a folder without one raises ``workspace.not_found`` (404); a relative path
        (after ``~`` expansion) raises ``workspace.path_not_absolute`` (422). With ``for_job=True``
        (workflow gates), refuses ids removed by this process so a removed project is not re-listed.
        """
        if "\x00" in str(path):
            raise ValidationFailed("the path contains a NUL character", details={"field": "path"})
        try:
            given = Path(path).expanduser()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValidationFailed(
                f"the path cannot be used: {type(exc).__name__}", details={"field": "path"}
            ) from None
        if not given.is_absolute():
            # a relative path would be resolved against the server's working directory - wherever
            # ``orange`` first started it - not the folder the user is looking at
            raise WorkspacePathNotAbsolute(
                "the workspace path must be absolute (or start with ~/)",
                details={"field": "path", "path": str(path)},
            )
        try:
            root = given.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValidationFailed(
                f"the path cannot be used: {type(exc).__name__}", details={"field": "path"}
            ) from None
        with self._key_lock(str(root)):
            ow = self._find_open_by_root(root)
            if ow is not None and not init and not self._drop_replaced(ow):
                return self._require_present(ow)
            if init:
                if locale is None:
                    locale = self._default_locale()
                ws = init_workspace(root, name=name, locale=locale, strict_reducers=self._strict)
                return self._register(ws)
            found_id = folder_workspace_id(root)
            if found_id is not None:  # before anything is created in the folder or its cache is used
                ensure_not_a_copy(found_id, root)
                with self._lock:
                    if found_id in self._maintenance:
                        raise self._busy(found_id)
                    if for_job and found_id in self._removed:
                        raise self._was_removed(found_id)
                self._drop_moved(found_id, root)
                self._refuse_other_folder(found_id, root)
            ws = open_workspace(root, strict_reducers=self._strict, register=False)
            # listed only after a copy of an open workspace (or a removed one, for a job) was refused
            return self._register(ws, for_job=for_job, listed=True)

    def _default_locale(self) -> str:
        """UI locale of the app config (``en`` when it cannot be read)."""
        try:
            if self._app_state is not None:
                return self._app_state.app_config.locale.ui_locale
            return load_app_config().locale.ui_locale
        except Exception:  # a broken app config must not block creating a workspace
            return "en"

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
                "read_only_reason": None,
            }
            if ow is not None:
                item["name"] = ow.workspace.name
                item["ui_locale"] = ow.workspace.config.locale.ui_locale
                item["read_only"] = ow.workspace.read_only
                item["read_only_reason"] = ow.workspace.read_only_reason
            items.append(item)
        return items

    # --- maintenance -------------------------------------------------------------------------
    def in_maintenance(self, ws_id: str) -> bool:
        with self._lock:
            return ws_id in self._maintenance

    def begin_chat(self, ow: OpenWorkspace, thread: str | None = None) -> Callable[[], None]:
        """Register a chat run on ``ow``; returns the function that ends it (call it once the run's response
        is over; extra calls do nothing). While a run is registered, :meth:`maintenance` is refused with
        ``workspace.chat_active``: the run writes its conversation (and the budget markers of its model calls)
        into the cache folder it found when it started. ``thread`` (the AG-UI ``threadId``) also counts the
        run per conversation, so deleting that conversation is refused while it answers
        (``chat.conversation_active``), and a run of a conversation being deleted is refused
        (``chat.conversation_deleting``). Raises ``workspace.busy`` during maintenance or when ``ow``
        was closed for one meanwhile."""
        with self._lock:
            if ow.id in self._maintenance or self._open.get(ow.id) is not ow:
                raise self._busy(ow.id)
            if thread is not None and thread in ow.deleting_threads:
                raise ConversationDeleting(
                    "this conversation is being deleted", details={"conversation_id": thread}
                )
            ow.active_chats += 1
            if thread is not None:
                ow.active_chat_threads[thread] += 1
        done = threading.Event()

        def end() -> None:
            with self._lock:
                if not done.is_set():
                    done.set()
                    ow.active_chats -= 1
                    if thread is not None:
                        ow.active_chat_threads[thread] -= 1
                        if ow.active_chat_threads[thread] <= 0:
                            del ow.active_chat_threads[thread]

        return end

    def begin_conversation_delete(self, ow: OpenWorkspace, thread: str) -> Callable[[], None]:
        """Reserve ``thread`` for deletion; returns the function that releases it (idempotent).

        Under the same lock as :meth:`begin_chat`: refused with ``chat.conversation_active`` (409) while
        a chat run of the thread is registered, otherwise the thread is marked deleting so a new run of
        it is refused (``chat.conversation_deleting``) until the release. The delete route reserves,
        deletes the store record and drops the attachments, then releases in a ``finally``.
        """
        with self._lock:
            if ow.active_chat_threads.get(thread, 0) > 0:
                raise ConversationActive(
                    "this conversation is still answering", details={"conversation_id": thread}
                )
            ow.deleting_threads.add(thread)
        done = threading.Event()

        def release() -> None:
            with self._lock:
                if not done.is_set():
                    done.set()
                    ow.deleting_threads.discard(thread)

        return release

    def maintenance(self, ws_id: str, operation: Callable[[Path], Any]) -> Any:
        """Run ``operation(root)`` with the workspace closed in this process (see the module docstring)
        and return its result. Raises ``workspace.jobs_active`` (409) while a job is active,
        ``workspace.chat_active`` (409) while a chat answer is being written and ``workspace.busy`` (503)
        when another maintenance of the workspace runs, ``workspace.kb_busy`` (409) when a knowledge-base
        refresh did not stop in time (module docstring)."""
        ow = self.get(ws_id)
        with self._lock:
            if ws_id in self._maintenance:
                raise self._busy(ws_id)
            if ow.active_chats:  # checked under the same lock as begin_chat counts: no run slips in
                raise WorkspaceChatActive(
                    "a chat answer is still being written in this workspace; try again when it has finished",
                    details={"workspace_id": ws_id, "chats": ow.active_chats},
                )
            self._maintenance[ws_id] = ow.root  # from here on new requests get workspace.busy
        try:
            # Under the write lock: no commit can slip in between the check and closing, and writers
            # that were waiting for the lock find the workspace closed (``workspace.closed``).
            with ow.workspace.transaction():
                jobs = sorted(set(_active_jobs(ow)) | set(self.host_active_jobs(ws_id)))
                if jobs:
                    raise WorkspaceJobsActive(
                        f"stop or finish the active jobs first ({', '.join(jobs)})",
                        details={"jobs": jobs, "ids": ", ".join(jobs)},
                    )
                ow.workspace.close()
            with self._lock:
                if self._open.get(ws_id) is ow:
                    del self._open[ws_id]
            try:
                for callback in list(self.on_close):
                    try:
                        callback(ow)
                    except Exception:
                        log.exception("workspace on_close callback %r failed", callback)
                ow.close()
                self._stop_indexing(ow)
                return operation(ow.root)
            finally:
                self._reopen(ws_id, ow.root)
        finally:
            with self._lock:
                self._maintenance.pop(ws_id, None)

    def _stop_indexing(self, ow: OpenWorkspace) -> None:
        """Wait for the knowledge-base refreshes of the closed ``ow`` to stop (they write into the cache
        folder the operation moves or rolls back); ``workspace.kb_busy`` when one does not in time."""
        if "_kb_instances" not in ow.__dict__:
            return  # no knowledge base was ever built for it
        from orange_server.knowledge import stop_indexing

        if not stop_indexing(ow, KB_STOP_TIMEOUT_S):
            raise WorkspaceKbBusy(
                "the knowledge base of this workspace is still writing its index; try again in a moment",
                details={"workspace_id": ow.id},
            )

    def _reopen(self, ws_id: str, root: Path) -> None:
        """Open the workspace again after maintenance (``on_open`` callbacks run again). A failure is
        logged, not raised: it must not hide the operation's result or error; the next request opens the
        workspace from the registry and reports the problem then."""
        try:
            ws = open_workspace(root, strict_reducers=self._strict, register=False)
        except Exception:
            log.exception("cannot reopen workspace %s at %s after maintenance", ws_id, root)
            return
        try:
            self._register(ws, reopen=True)
        except Exception:
            log.exception("cannot register workspace %s after maintenance", ws_id)

    def unregister(
        self, ws_id: str, *, expected_path: str | None = None, cancel_jobs: bool = False
    ) -> dict[str, Any]:
        """Remove ``ws_id`` from the workspace registry without touching any project file.

        Works when the project folder is missing: when no ``orange.toml`` exists at the root, live
        and undecided orphaned jobs are abandoned via :attr:`host_abandon_jobs` (when ``cancel_jobs``
        is true; otherwise unfinished jobs refuse with ``workspace.remove_would_cancel_jobs``) and
        reported in ``cancelled_jobs``. When the folder exists, closes an open workspace (under its
        write transaction when writable and present on disk, without recreating missing folders) and
        refuses while a chat answer is in progress (``workspace.chat_active``) or a job is running /
        waiting for an answer (``workspace.remove_jobs_active``, checked via ledger, active tasks
        and :attr:`host_live_jobs`). If ``expected_path`` is given and differs from the registered
        path or open workspace root, refuses with ``workspace.path_changed``. If closing or
        abandoning jobs fails, the entry stays registered.
        """
        entry = next((w for w in list_registered_workspaces() if w.id == ws_id), None)
        if entry is None:
            raise WorkspaceNotFound(f"no registered workspace {ws_id!r}", details={"workspace_id": ws_id})
        with self._key_lock(_path_lock_key(entry.path)):
            entry = next((w for w in list_registered_workspaces() if w.id == ws_id), None)
            if entry is None:
                raise WorkspaceNotFound(
                    f"no registered workspace {ws_id!r}", details={"workspace_id": ws_id}
                )
            if expected_path is not None and not same_folder(entry.path, expected_path):
                raise WorkspacePathChanged(
                    f"workspace {ws_id!r} is now registered at {entry.path}; nothing was removed",
                    details={"workspace_id": ws_id, "expected_path": expected_path, "path": entry.path},
                )
            with self._lock:
                if ws_id in self._maintenance:
                    raise self._busy(ws_id)
                ow = self._open.get(ws_id)
                if (
                    expected_path is not None
                    and ow is not None
                    and not same_folder(ow.root, expected_path)
                    and folder_holds_workspace(ow.root, ow.id)
                ):
                    raise WorkspacePathChanged(
                        f"workspace {ws_id!r} is now registered at {ow.root}; nothing was removed",
                        details={"workspace_id": ws_id, "expected_path": expected_path, "path": str(ow.root)},
                    )
                if ow is not None and ow.active_chats:
                    raise WorkspaceChatActive(
                        "a chat answer is still being written in this workspace; try again when it has finished",
                        details={"workspace_id": ws_id, "chats": ow.active_chats},
                    )
                busy_root = ow.root if ow is not None else Path(_path_lock_key(entry.path))
                self._maintenance[ws_id] = busy_root
                self._removed.add(ws_id)
            succeeded = False
            try:
                cancelled_jobs: list[str] = []
                if ow is not None:
                    folder_exists = folder_holds_workspace(ow.root, ow.id)
                    if folder_exists:
                        # Runs on the event loop; call before entering the workspace write lock.
                        live_jobs = self.host_live_jobs(ws_id)
                        use_txn = (
                            not ow.workspace.read_only
                            and ow.workspace.paths.events_dir.is_dir()
                        )
                        if use_txn:
                            with ow.workspace.transaction():
                                jobs = sorted(
                                    set(_remove_blocking_jobs(ow))
                                    | set(self.host_active_jobs(ws_id))
                                    | set(live_jobs)
                                )
                                if jobs:
                                    raise WorkspaceRemoveJobsActive(
                                        f"stop or finish the running jobs first ({', '.join(jobs)})",
                                        details={"jobs": jobs, "ids": ", ".join(jobs)},
                                    )
                                ow.stop_views()
                                ow.workspace.close()
                        else:
                            jobs = sorted(
                                set(_remove_blocking_jobs(ow))
                                | set(self.host_active_jobs(ws_id))
                                | set(live_jobs)
                            )
                            if jobs:
                                raise WorkspaceRemoveJobsActive(
                                    f"stop or finish the running jobs first ({', '.join(jobs)})",
                                    details={"jobs": jobs, "ids": ", ".join(jobs)},
                                )
                            ow.workspace.close()
                    else:
                        # the folder is gone: its jobs cannot go on, so they are ended (when confirmed)
                        cancelled_jobs = self.host_abandon_jobs(ws_id, cancel_jobs)
                        ow.workspace.close()
                    with self._lock:
                        if self._open.get(ws_id) is ow:
                            del self._open[ws_id]
                    try:
                        for callback in list(self.on_close):
                            try:
                                callback(ow)
                            except Exception:
                                log.exception("workspace on_close callback %r failed", callback)
                        ow.close()
                        self._stop_indexing(ow)
                    except BaseException:
                        if folder_holds_workspace(ow.root, ow.id):
                            self._reopen(ws_id, ow.root)
                        raise
                    name = ow.workspace.name
                    path_str = str(ow.root)
                    missing = not folder_exists
                else:
                    folder_exists = entry.exists
                    if not folder_exists:
                        cancelled_jobs = self.host_abandon_jobs(ws_id, cancel_jobs)
                    else:
                        jobs = sorted(set(self.host_active_jobs(ws_id)) | set(self.host_live_jobs(ws_id)))
                        if jobs:
                            raise WorkspaceRemoveJobsActive(
                                f"stop or finish the running jobs first ({', '.join(jobs)})",
                                details={"jobs": jobs, "ids": ", ".join(jobs)},
                            )
                    name = entry.name or Path(entry.path).name
                    path_str = entry.path
                    missing = not folder_exists
                unregister_workspace(ws_id)
                succeeded = True
                cache = workspace_home_cache(ws_id)
                return {
                    "id": ws_id,
                    "name": name,
                    "path": path_str,
                    "missing": missing,
                    "home_cache": str(cache) if cache is not None else None,
                    "cancelled_jobs": cancelled_jobs,
                }
            finally:
                with self._lock:
                    self._maintenance.pop(ws_id, None)
                    if not succeeded:
                        self._removed.discard(ws_id)

    def close_all(self) -> None:
        with self._lock:
            items = list(self._open.values())
            self._open.clear()
        for ow in items:
            try:
                ow.close()
            except Exception:
                log.exception("closing workspace %s failed", ow.id)


_REMOVE_BLOCKING_JOB_STATES = frozenset({"pending", "running", "waiting_input"})


def _path_lock_key(path: str | Path) -> str:
    try:
        return str(Path(path).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        return str(path)


def _active_jobs(ow: OpenWorkspace) -> list[str]:
    service = ow.jobs
    if service is None:
        return []
    try:
        return sorted(str(job.id) for job in service.running())
    except Exception:  # a broken job ledger must not hide active jobs: refuse to be safe
        log.exception("cannot list the active jobs of %s", ow.id)
        return ["?"]


def _remove_blocking_jobs(ow: OpenWorkspace) -> list[str]:
    """Ledger jobs in ``pending``, ``running``, or ``waiting_input`` (paused/finished do not block)."""
    service = ow.jobs
    if service is None:
        return []
    try:
        return sorted(
            str(job.id)
            for job in service.running()
            if str(getattr(job, "state", "")) in _REMOVE_BLOCKING_JOB_STATES
        )
    except Exception:  # a broken job ledger must not hide active jobs: refuse to be safe
        log.exception("cannot list the active jobs of %s", ow.id)
        return ["?"]
