"""Process state of the server: ``app.state.orange`` is an :class:`AppState`.

Shared by server-core (REST, SSE) and server-jobs (durable jobs, chat):

* ``settings`` — :class:`~orange_server.settings.ServerSettings`;
* ``app_config`` — ``<home>/config.toml`` (:class:`~orange_core.config.AppConfig`). Reading it re-loads
  the file when it changed on disk (``orange config set --app``, hand edits), so the server never
  works from a stale copy; change it with :meth:`AppState.edit_app_config` (read-modify-write of the
  file as it is on disk, under one lock). Every change reloads the provider resolver and drops the
  cached exploration services of the open workspaces (the next job / chat turn rebuilds them);
* ``secrets`` — the :class:`~orange_core.secrets.SecretStore` (keyring by default);
* ``workspaces`` — :class:`~orange_server.workspaces.WorkspaceManager`;
* ``runtime_factory`` — ``() -> AgentRuntime`` (real: :class:`orange_runtime.runtime.PydanticAIRuntime`
  over :class:`~orange_core.models.ProviderResolverImpl`; demo: set by server-jobs);
* ``auth`` — :class:`~orange_server.auth.AuthState` (token, one-time codes, sessions);
* ``on_answer`` — hook ``(ws_id, question) -> None | Awaitable`` called after an inbox answer was
  committed (server-jobs delivers it to waiting durable workflows); default no-op.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.clock import utcnow
from orange_core.config import AppConfig, load_app_config, save_app_config
from orange_core.models import ProviderResolverImpl
from orange_core.paths import HomePaths
from orange_core.runtime_api import AgentRuntime
from orange_core.secrets import SecretStore

from orange_server.auth import AuthState
from orange_server.settings import ServerSettings
from orange_server.workspaces import WorkspaceManager

if TYPE_CHECKING:
    from orange_core.questions import Question

__all__ = ["AnswerHook", "AppState", "ServerSettings", "default_runtime_factory"]

log = logging.getLogger(__name__)

AnswerHook = Callable[[str, "Question"], "Awaitable[None] | None"]


def _noop_answer(ws_id: str, question: Question) -> None:
    return None


def default_runtime_factory(state: AppState) -> Callable[[], AgentRuntime]:
    """``() -> PydanticAIRuntime`` resolving credentials through the state's current app config.

    ``orange_runtime`` (and with it pydantic-ai) is imported on first use only.
    """
    lock = threading.Lock()
    cache: dict[str, Any] = {}

    def factory() -> AgentRuntime:
        with lock:
            runtime = cache.get("runtime")
            if runtime is None:
                from orange_runtime.runtime import PydanticAIRuntime

                runtime = PydanticAIRuntime(state.provider_resolver)
                cache["runtime"] = runtime
            return runtime

    return factory


_FileSignature = tuple[int, int, int]


class _LiveAppConfig:
    """Descriptor of :attr:`AppState.app_config`: reading it calls :meth:`AppState.refresh_app_config`
    (re-load ``config.toml`` when it changed on disk); assigning it replaces the in-memory config
    without saving (:meth:`AppState.set_app_config`).

    Raising ``AttributeError`` on class access tells ``dataclasses`` that the field has no default,
    and the generated ``__init__`` passes the value to :meth:`__set__`.
    """

    def __get__(self, obj: AppState | None, objtype: type | None = None) -> AppConfig:
        if obj is None:
            raise AttributeError("app_config")
        return obj.refresh_app_config()

    def __set__(self, obj: AppState, value: AppConfig) -> None:
        if "_config_lock" not in obj.__dict__:  # dataclass __init__: later fields are not set yet
            obj.__dict__["_app_config_value"] = value
        else:
            obj.set_app_config(value)


@dataclass
class AppState:
    """See the module docstring."""

    settings: ServerSettings
    app_config: AppConfig = _LiveAppConfig()  # type: ignore[assignment]
    secrets: SecretStore
    workspaces: WorkspaceManager
    runtime_factory: Callable[[], AgentRuntime]
    auth: AuthState
    started_at: datetime = field(default_factory=utcnow)
    on_answer: AnswerHook = _noop_answer
    bound_port: int | None = None
    socket_path: str | None = None
    jobs_enabled: bool = False
    extras: dict[str, Any] = field(default_factory=dict)
    """Free-form slots for other server areas (e.g. ``extras["jobs_runner"]``)."""
    shutting_down: threading.Event = field(default_factory=threading.Event, repr=False)
    """Set when the server begins to shut down (:meth:`begin_shutdown`); SSE streams end then."""
    _shutdown_callbacks: list[Callable[[], None]] = field(default_factory=list, repr=False)
    _resolver: ProviderResolverImpl | None = field(default=None, repr=False)
    _config_sig: _FileSignature | None = field(default=None, init=False, repr=False)
    _bad_sig: _FileSignature | None = field(default=None, init=False, repr=False)
    _config_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _shutdown_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        self._config_sig = self._file_signature()

    @classmethod
    def create(
        cls,
        settings: ServerSettings,
        *,
        app_config: AppConfig | None = None,
        secrets: SecretStore | None = None,
        workspaces: WorkspaceManager | None = None,
        runtime_factory: Callable[[], AgentRuntime] | None = None,
        auth: AuthState | None = None,
    ) -> AppState:
        state = cls(
            settings=settings,
            app_config=app_config
            if app_config is not None
            else load_app_config(HomePaths(settings.home).config_toml),
            secrets=secrets if secrets is not None else SecretStore(),
            workspaces=workspaces if workspaces is not None else WorkspaceManager(),
            runtime_factory=runtime_factory or (lambda: _unset_runtime()),
            auth=auth
            if auth is not None
            else AuthState(code_ttl_s=settings.code_ttl_s, session_ttl_s=settings.session_ttl_s),
        )
        if runtime_factory is None:
            state.runtime_factory = default_runtime_factory(state)
        state.workspaces.bind(state)
        return state

    # --- derived ------------------------------------------------------------------------------
    @property
    def port(self) -> int:
        """The bound TCP port (or the configured one before binding; 0 = unknown)."""
        return self.bound_port if self.bound_port is not None else int(self.settings.port)

    @property
    def base_url(self) -> str:
        host = self.settings.host
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    @property
    def config_path(self) -> Path:
        """``config.toml`` of this server's Orange home (``settings.home``)."""
        return HomePaths(self.settings.home).config_toml

    @property
    def provider_resolver(self) -> ProviderResolverImpl:
        """The provider resolver over the current app config (re-loaded first if the file changed)."""
        self.refresh_app_config()  # reloads the resolver too when config.toml changed
        resolver = self._resolver
        if resolver is None:
            with self._config_lock:
                if self._resolver is None:
                    self._resolver = ProviderResolverImpl(self.refresh_app_config(), self.secrets)
                resolver = self._resolver
        return resolver

    # --- app config ---------------------------------------------------------------------------
    def _file_signature(self) -> _FileSignature | None:
        """``(inode, mtime_ns, size)`` of ``config.toml`` (atomic saves always change the inode)."""
        try:
            st = os.stat(self.config_path)
        except FileNotFoundError:
            return None
        except OSError:
            return self._config_sig  # unreadable right now: treat as unchanged
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _apply_app_config(self, config: AppConfig, signature: _FileSignature | None) -> None:
        """Install ``config`` (caller holds the config lock): resolver, signature, cached services."""
        previous = self.__dict__.get("_app_config_value")
        self.__dict__["_app_config_value"] = config
        self._config_sig = signature
        if self._resolver is not None:
            self._resolver.reload(config)
        if previous is None or previous != config:
            self.workspaces.invalidate_services()

    def refresh_app_config(self) -> AppConfig:
        """The current app config; ``config.toml`` is re-read first when it changed on disk since the
        server last loaded or saved it. An unreadable / invalid file keeps the previous config (logged
        once per change of the file).

        Lock-free while the file is unchanged, so readers never wait for a writer that is, say,
        blocked on a keychain prompt while storing a key."""
        signature = self._file_signature()
        if signature == self._config_sig or signature == self._bad_sig:
            current: AppConfig = self.__dict__["_app_config_value"]
            return current
        with self._config_lock:
            signature = self._file_signature()
            if signature != self._config_sig and signature != self._bad_sig:
                try:
                    fresh = load_app_config(self.config_path) if signature is not None else AppConfig()
                except Exception as exc:
                    log.warning(
                        "%s changed but cannot be loaded (%s); keeping the previous settings",
                        self.config_path,
                        type(exc).__name__,
                    )
                    self._bad_sig = signature  # do not retry (and log) until the file changes again
                else:
                    log.info("%s changed on disk; settings reloaded", self.config_path)
                    self._apply_app_config(fresh, signature)
            config: AppConfig = self.__dict__["_app_config_value"]
            return config

    def _load_for_edit(self) -> AppConfig:
        """Like :meth:`refresh_app_config`, but an invalid file raises (``config.invalid``): a write must
        never replace the user's (broken) edits with the server's older copy."""
        signature = self._file_signature()
        if signature != self._config_sig:
            fresh = load_app_config(self.config_path) if signature is not None else AppConfig()
            self._apply_app_config(fresh, signature)
        config: AppConfig = self.__dict__["_app_config_value"]
        return config

    def edit_app_config(self, edit: Callable[[AppConfig], AppConfig]) -> AppConfig:
        """Read-modify-write of ``config.toml``: under the config lock, re-load the file if it changed
        on disk (the provider resolver follows), call ``edit(current) -> new`` and save the result.

        ``edit`` may call the provider resolver's management methods (they work on ``current``).
        """
        with self._config_lock:
            current = self._load_for_edit()
            if self._resolver is not None:
                self._resolver.reload(current)
            try:
                new_config = edit(current)
            except BaseException:
                if self._resolver is not None:  # a failed edit may have changed the resolver's copy
                    self._resolver.reload(current)
                raise
            return self.update_app_config(new_config)

    def update_app_config(self, new_config: AppConfig, *, save: bool = True) -> AppConfig:
        """Replace (and by default persist) the app config; the provider resolver follows and the
        cached exploration services of open workspaces are dropped. Prefer :meth:`edit_app_config`
        for changes (it starts from the file on disk)."""
        with self._config_lock:
            if save:
                try:
                    save_app_config(new_config, self.config_path)
                except BaseException:
                    if self._resolver is not None:
                        self._resolver.reload(self.__dict__["_app_config_value"])
                    raise
            self._apply_app_config(new_config, self._file_signature())
            return new_config

    def set_app_config(self, new_config: AppConfig) -> AppConfig:
        """Replace the in-memory app config without saving (kept until ``config.toml`` changes)."""
        return self.update_app_config(new_config, save=False)

    def reload_app_config(self) -> AppConfig:
        """Re-read ``config.toml`` now (raises ``config.invalid`` when it does not validate)."""
        with self._config_lock:
            signature = self._file_signature()
            fresh = load_app_config(self.config_path) if signature is not None else AppConfig()
            self._apply_app_config(fresh, signature)
            return fresh

    # --- shutdown -----------------------------------------------------------------------------
    def on_shutdown(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Run ``callback`` (from any thread) when the server begins to shut down; returns a function
        that removes it again. Runs immediately when shutdown has already begun."""
        with self._shutdown_lock:
            if not self.shutting_down.is_set():
                self._shutdown_callbacks.append(callback)

                def remove() -> None:
                    with self._shutdown_lock:
                        if callback in self._shutdown_callbacks:
                            self._shutdown_callbacks.remove(callback)

                return remove
        callback()
        return lambda: None

    def begin_shutdown(self) -> None:
        """Signal shutdown (idempotent): long-lived responses such as SSE streams end promptly."""
        with self._shutdown_lock:
            if self.shutting_down.is_set():
                return
            self.shutting_down.set()
            callbacks = list(self._shutdown_callbacks)
            self._shutdown_callbacks.clear()
        for callback in callbacks:
            try:
                callback()
            except Exception:
                log.exception("shutdown callback %r failed", callback)


def _unset_runtime() -> AgentRuntime:  # pragma: no cover - replaced in AppState.create
    raise RuntimeError("no runtime factory configured")
