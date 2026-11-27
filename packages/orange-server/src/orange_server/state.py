"""Process state of the server: ``app.state.orange`` is an :class:`AppState`.

Shared by server-core (REST, SSE) and server-jobs (durable jobs, chat):

* ``settings`` — :class:`~orange_server.settings.ServerSettings`;
* ``app_config`` — ``~/.orange/config.toml`` (:class:`~orange_core.config.AppConfig`); replace it with
  :meth:`AppState.update_app_config` so the provider resolver follows;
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
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from orange_core.clock import utcnow
from orange_core.config import AppConfig, load_app_config, save_app_config
from orange_core.models import ProviderResolverImpl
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


@dataclass
class AppState:
    """See the module docstring."""

    settings: ServerSettings
    app_config: AppConfig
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
    _resolver: ProviderResolverImpl | None = field(default=None, repr=False)
    _config_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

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
            app_config=app_config if app_config is not None else load_app_config(),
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
    def provider_resolver(self) -> ProviderResolverImpl:
        with self._config_lock:
            if self._resolver is None:
                self._resolver = ProviderResolverImpl(self.app_config, self.secrets)
            return self._resolver

    # --- app config ---------------------------------------------------------------------------
    def update_app_config(self, new_config: AppConfig, *, save: bool = True) -> AppConfig:
        """Replace (and by default persist) the app config; the provider resolver follows."""
        with self._config_lock:
            if save:
                save_app_config(new_config)
            self.app_config = new_config
            if self._resolver is not None:
                self._resolver.reload(new_config)
            return new_config

    def reload_app_config(self) -> AppConfig:
        """Re-read ``~/.orange/config.toml`` (after a hand edit)."""
        return self.update_app_config(load_app_config(), save=False)


def _unset_runtime() -> AgentRuntime:  # pragma: no cover - replaced in AppState.create
    raise RuntimeError("no runtime factory configured")
