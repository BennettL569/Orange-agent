"""``POST /api/workspaces/{ws}/chat``: the foreground orchestrator agent over AG-UI (plan D1, §5.6).

* The model is the ``orchestrator`` role's route (task -> project -> app, plan §5.7) with its
  fallbacks; credentials come from the server's provider resolver.
* Tools: ``orange_capabilities.toolset(services)`` over the workspace's ``ExploreServices`` plus the
  host-only ``start_job`` hook (``start_exploration`` asks for approval first). Without the
  capabilities package the agent runs without tools.
* Skills: ``orange_core.skills.skill_dirs(workspace)`` (project -> user -> builtin).
* History is server-held in ``<workspace>/.orange-cache/sessions/conversations.sqlite``
  (``threadId`` = conversation id).
* A run is registered with the workspace manager from the start of the request until its response is over
  (also when the client goes away or the run fails), so moving the cache or rolling back is refused
  meanwhile (``workspace.chat_active``, :meth:`~orange_server.workspaces.WorkspaceManager.begin_chat`).
* Unauthenticated requests never reach this handler (the security middleware answers 401, which the
  web UI needs to notice an expired session).
* Demo mode (``ORANGE_RUNTIME=demo``) answers with a short scripted AG-UI stream that explains the
  mode; no model is contacted.

Test hooks (``AppState.extras``): ``chat_model_factory`` (``(ModelRef, ResolvedProvider) -> Model``)
and ``chat_resolver`` (a ``ProviderResolver``).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from orange_core.i18n import t
from orange_core.runtime_api import CallAttribution
from orange_core.secrets import redact
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from orange_server.routes import StateDep

__all__ = ["CHAT_ROLE", "ORCHESTRATOR_INSTRUCTIONS", "demo_stream", "router"]

router = APIRouter(tags=["chat"])
log = logging.getLogger(__name__)

#: Model-routing role of the foreground chat agent (plan §5.7).
CHAT_ROLE = "orchestrator"

ORCHESTRATOR_INSTRUCTIONS = """\
You are Orange, a research assistant working inside one research project (workspace).
Help the user manage research points, read the inbox, look up literature and venues, and start
background explorations. Use the tools to read the actual project state instead of guessing; never
invent papers, results or citations. Changes to points and starting an exploration need the user's
approval, which the tools request. If something essential is unclear, ask the user a short
multiple-choice question instead of assuming. Keep answers short and concrete."""


def _locale(ow: Any) -> str | None:
    try:
        return ow.workspace.config.locale.ui_locale
    except AttributeError:
        return None


@router.post("/workspaces/{ws}/chat")
async def chat(request: Request, state: StateDep, ws: str) -> Response:
    """One AG-UI run (``RunAgentInput`` JSON in, ``text/event-stream`` out)."""
    ow = await run_in_threadpool(state.workspaces.get, ws)
    locale = _locale(ow)
    if getattr(state.settings, "runtime_mode", "real") == "demo":
        return await demo_stream(request, locale)
    end = state.workspaces.begin_chat(ow)
    try:
        agent = await run_in_threadpool(_build_agent, state, ow)
        from orange_runtime.agui import dispatch_agui
        from orange_runtime.conversations import SqliteConversationStore

        store = SqliteConversationStore.for_workspace(ow.workspace)
        response = await dispatch_agui(request, agent, conversation_store=store, locale=locale)
    except BaseException:
        end()
        raise
    return _EndsChat(response, end)


class _EndsChat(Response):
    """Sends ``inner`` unchanged and ends the chat run once it is over - streamed to the end, failed, or
    cancelled because the client went away (``try``/``finally`` around the whole ASGI call, so the run
    also ends when the stream never started)."""

    def __init__(self, inner: Response, end: Callable[[], None]) -> None:
        # no Response.__init__: status, headers and body are the inner response's
        self.inner = inner
        self._end = end
        self.status_code = inner.status_code
        self.raw_headers = inner.raw_headers
        self.background = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self.inner(scope, receive, send)
        finally:
            self._end()


def _build_agent(state: Any, ow: Any) -> Any:
    from orange_core.models import resolve_role
    from orange_core.skills import skill_dirs
    from orange_runtime.chat import build_chat_agent

    plan = resolve_role(CHAT_ROLE, app=state.app_config, project=ow.workspace.config)
    resolver = state.extras.get("chat_resolver") or state.provider_resolver
    config = ow.workspace.config
    return build_chat_agent(
        model_ref=plan.require_primary(),
        fallback_models=list(plan.fallbacks),
        resolver=resolver,
        tools=_tools(state, ow),
        skill_dirs=skill_dirs(ow.workspace),
        instructions=ORCHESTRATOR_INSTRUCTIONS,
        output_language=config.locale.agent_language,
        attribution=CallAttribution(role=CHAT_ROLE, workspace_id=ow.id, stage="chat"),
        model_factory=state.extras.get("chat_model_factory"),
        name="orange_chat",
    )


def _tools(state: Any, ow: Any) -> list[Any]:
    try:
        from orange_capabilities import ToolServices, toolset
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("orange_capabilities"):
            log.info("orange_capabilities is not available; the chat agent runs without tools")
            return []
        raise
    try:
        services = ow.services
    except Exception as exc:
        log.warning("chat tools unavailable for %s: %s", ow.id, redact(str(exc))[:200])
        return []

    async def start_job(kind: str, params: dict[str, Any]) -> Any:
        from orange_core.events import Actor

        from orange_server.jobs.runner import start_job as _start_job

        return await _start_job(state, ow, kind, params, actor=Actor.agent(CHAT_ROLE))

    return toolset(ToolServices.wrap(services, start_job=start_job))


# --- demo mode ----------------------------------------------------------------------------------------


async def demo_stream(request: Request, locale: str | None = None) -> Response:
    """A scripted AG-UI run explaining demo mode (no model, no tools)."""
    from ag_ui.core import (
        RunFinishedEvent,
        RunStartedEvent,
        TextMessageContentEvent,
        TextMessageEndEvent,
        TextMessageStartEvent,
    )
    from ag_ui.encoder import EventEncoder

    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    thread_id = str(body.get("threadId") or body.get("thread_id") or f"demo-{uuid.uuid4().hex[:12]}")
    run_id = str(body.get("runId") or body.get("run_id") or f"run-{uuid.uuid4().hex[:12]}")
    message_id = f"msg-{run_id}"
    text = t("chat.demo.reply", locale)
    encoder = EventEncoder()

    async def events() -> AsyncIterator[str]:
        yield encoder.encode(RunStartedEvent(thread_id=thread_id, run_id=run_id))
        yield encoder.encode(TextMessageStartEvent(message_id=message_id, role="assistant"))
        for chunk in _chunks(text):
            yield encoder.encode(TextMessageContentEvent(message_id=message_id, delta=chunk))
        yield encoder.encode(TextMessageEndEvent(message_id=message_id))
        yield encoder.encode(RunFinishedEvent(thread_id=thread_id, run_id=run_id))

    return StreamingResponse(
        events(),
        media_type=encoder.get_content_type(),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _chunks(text: str, size: int = 48) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]
