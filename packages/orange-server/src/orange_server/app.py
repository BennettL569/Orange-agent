"""The ASGI application: :func:`create_app`.

Layers, outermost first: Starlette's error middleware → :class:`~orange_server.security.SecurityMiddleware`
(Host / Origin / CSRF header / auth) → :class:`~orange_server.errors.InternalErrorMiddleware` (generic
500 envelope) → FastAPI (domain error handlers, routers under ``/api``, SSE) → the static web UI
catch-all.

With ``enable_jobs`` the routers of server-jobs (``orange_server.routes.jobs`` / ``.chat``) are
included and ``orange_server.jobs.runner.jobs_lifespan(app_state)`` runs inside the app lifespan;
both are imported lazily and skipped (with a log line) only while those modules do not exist.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI
from orange_core.components import LOCAL_PROVIDER_ID
from orange_core.events import load_all_slices
from orange_core.paths import ENV_ORANGE_HOME, orange_home
from orange_core.runtime_api import AgentRuntime

from orange_server import API_VERSION, __version__
from orange_server.auth import AuthState
from orange_server.errors import InternalErrorMiddleware, install_error_handlers
from orange_server.routes import api_routers
from orange_server.routes.components import attach as attach_components
from orange_server.security import SecurityMiddleware
from orange_server.settings import ServerSettings, apply_privacy_env
from orange_server.state import AppState
from orange_server.webui import web_router
from orange_server.workspaces import WorkspaceManager, optional_import

__all__ = ["API_PREFIX", "MAX_BODY_BYTES", "create_app"]

log = logging.getLogger(__name__)

API_PREFIX = "/api"
MAX_BODY_BYTES = 16 * 1024 * 1024

_JOBS_ROUTERS = (
    "orange_server.routes.jobs",
    "orange_server.routes.chat",
    "orange_server.routes.conversations",
)
_JOBS_RUNNER = "orange_server.jobs.runner"
_RUNTIME_SELECT = "orange_server.jobs.runtime_select"


def _demo_runtime_factory(state: AppState) -> Callable[[], AgentRuntime] | None:
    """Demo mode (``ORANGE_RUNTIME=demo``): server-jobs' ``make_runtime_factory(app_state)``."""
    module = optional_import(_RUNTIME_SELECT)
    make = getattr(module, "make_runtime_factory", None) if module is not None else None
    if make is None:
        log.warning(
            "ORANGE_RUNTIME=demo but %s.make_runtime_factory is not available; using the real runtime",
            _RUNTIME_SELECT,
        )
        return None
    return make(state)


def _use_home(settings: ServerSettings) -> None:
    """Make ``settings.home`` the Orange home of the whole process.

    The domain layer (workspace registry, knowledge base, skills, venue imports …) finds the home
    through ``ORANGE_HOME``; a server whose ``settings.home`` differs would otherwise split its state
    between two homes (config and keys in one, token, lock and job database in the other).
    """
    if settings.home != orange_home(create=False):
        log.info("using %s as the Orange home (%s)", settings.home, ENV_ORANGE_HOME)
        os.environ[ENV_ORANGE_HOME] = str(settings.home)


def create_app(
    settings: ServerSettings | None = None,
    *,
    runtime_factory: Callable[[], AgentRuntime] | None = None,
    enable_jobs: bool = True,
    workspaces: WorkspaceManager | None = None,
    auth: AuthState | None = None,
    app_state: AppState | None = None,
) -> FastAPI:
    """Build the server application (no I/O besides reading ``~/.orange/config.toml``).

    ``runtime_factory`` overrides the agent runtime (tests pass a FakeRuntime factory); otherwise
    demo mode asks server-jobs and real mode builds a ``PydanticAIRuntime``. ``app_state`` replaces
    the whole state (advanced tests).
    """
    apply_privacy_env()
    load_all_slices()
    settings = settings or ServerSettings()
    _use_home(settings)
    state = app_state or AppState.create(
        settings, workspaces=workspaces, runtime_factory=runtime_factory, auth=auth
    )
    if app_state is None and runtime_factory is None and settings.runtime_mode == "demo":
        demo = _demo_runtime_factory(state)
        if demo is not None:
            state.runtime_factory = demo
    if settings.llm_cache != "off":
        log.warning(
            "LLM request cache is ON (ORANGE_LLM_CACHE=%s, store %s): background model answers may come "
            "from recordings. This is for tests, evals and development only.",
            settings.llm_cache,
            settings.llm_cache_dir or "<workspace>/.orange-cache/llm",
        )
    attach_components(state)  # the server's component manager; its processes stop at shutdown
    if LOCAL_PROVIDER_ID in state.app_config.providers:
        log.warning(
            "[providers.%s] in %s uses the id reserved for Orange's own local models: its models are hidden "
            "and 'local:' routes now mean Orange's models; add it again under another id (see orange doctor)",
            LOCAL_PROVIDER_ID,
            state.config_path,
        )

    extra_routers: list[Any] = []
    jobs_lifespan: Callable[[AppState], Any] | None = None
    if enable_jobs:
        for name in _JOBS_ROUTERS:
            module = optional_import(name)
            if module is None:
                log.info("%s is not available yet; its endpoints are disabled", name)
                continue
            extra_routers.append(module.router)
        runner = optional_import(_JOBS_RUNNER)
        if runner is None:
            log.info("%s is not available yet; durable jobs are disabled", _JOBS_RUNNER)
        else:
            jobs_lifespan = runner.jobs_lifespan
    state.jobs_enabled = jobs_lifespan is not None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            if jobs_lifespan is not None:
                await stack.enter_async_context(jobs_lifespan(state))
            watcher = None
            if state.extras.get("kb_watch", True):
                from orange_server.knowledge import kb_watch_loop

                watcher = asyncio.get_running_loop().create_task(kb_watch_loop(state), name="orange-kb-watch")
            checker = None
            if state.extras.get("update_check", True):
                from orange_server.routes.updates import update_check_loop

                # does nothing unless [updates] auto_check is on (off by default: no request)
                checker = asyncio.get_running_loop().create_task(
                    update_check_loop(state), name="orange-update-check"
                )
            try:
                yield
            finally:
                state.begin_shutdown()
                state.auth.revoke_all()
                for task in (watcher, checker):
                    if task is None:
                        continue
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
        state.workspaces.close_all()

    app = FastAPI(
        title="Orange",
        version=__version__,
        summary=f"Orange local server API (api_version {API_VERSION})",
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
            "auto_configure": False,
        },
        # no max_body_size here: SecurityMiddleware enforces MAX_BODY_BYTES itself, so a too-large
        # request gets the JSON error envelope (Starlette's limiter answers in plain text)
    )
    app.state.orange = state
    install_error_handlers(app)
    for router in api_routers():
        app.include_router(router, prefix=API_PREFIX)
    for router in extra_routers:
        app.include_router(router, prefix=API_PREFIX)
    app.include_router(web_router(settings.effective_web_root))
    # add_middleware: the last one added is the outermost.
    app.add_middleware(InternalErrorMiddleware)
    app.add_middleware(SecurityMiddleware, app_state=state, max_body_bytes=MAX_BODY_BYTES)
    return app
