"""``POST /api/workspaces/{ws}/chat``: the foreground orchestrator agent over AG-UI (plan D1, §5.6).

* The model is the ``orchestrator`` role's route (project -> app, plan §5.7) with its fallbacks;
  credentials come from the server's provider resolver.
* Instructions: the versioned prompt ``orchestrator.chat`` (``content/prompts/orchestrator/chat.md``,
  overridable per project / user like every prompt), rendered through the workspace's prompt registry.
* Budget (plan §5.9): a read-only workspace (423 ``workspace.read_only``) or a used-up project budget
  (402 ``budget.exceeded``) refuses the turn before any model is contacted. Every model request of the
  turn is metered (:class:`orange_core.budget.RequestMeter`): checked before it is sent and charged
  after it (``budget.charged``: role ``orchestrator``, stage ``chat``, the prompt reference, the call
  parameters and ``conversation_id`` = the AG-UI ``threadId``). A budget used up during a turn ends it
  with ``RUN_ERROR`` code ``budget.exceeded``.
* Provider quotas: the chat models share each provider's process-wide request limiter with the
  background jobs (``orange_runtime.limits``).
* Tools: ``orange_capabilities.toolset(services)`` over the workspace's ``ExploreServices`` plus the
  host-only ``start_job`` hook (``start_exploration`` asks for approval first). Without the
  capabilities package the agent runs without tools.
* Skills: ``orange_core.skills.skill_dirs(workspace)`` (project -> user -> builtin).
* History is server-held in ``<workspace>/.orange-cache/sessions/conversations.sqlite``
  (``threadId`` = conversation id).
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
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from orange_core.i18n import t
from orange_core.runtime_api import CallAttribution
from orange_core.secrets import redact
from starlette.responses import Response, StreamingResponse

from orange_server.routes import StateDep

__all__ = ["CHAT_MAX_REQUESTS_PER_TURN", "CHAT_PROMPT_ID", "CHAT_ROLE", "CHAT_STAGE", "demo_stream", "router"]

router = APIRouter(tags=["chat"])
log = logging.getLogger(__name__)

#: Model-routing role of the foreground chat agent (plan §5.7).
CHAT_ROLE = "orchestrator"
#: Ledger stage of chat model requests.
CHAT_STAGE = "chat"
#: The chat agent's versioned instructions (``content/prompts/orchestrator/chat.md``).
CHAT_PROMPT_ID = "orchestrator.chat"
#: Model requests one chat turn may send (on top of the conversation's earlier ones).
CHAT_MAX_REQUESTS_PER_TURN = 50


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
    conversation_id = await _thread_id(request)
    agent = await run_in_threadpool(_build_agent, state, ow, conversation_id)
    from orange_runtime.agui import dispatch_agui
    from orange_runtime.conversations import SqliteConversationStore

    store = SqliteConversationStore.for_workspace(ow.workspace)
    return await dispatch_agui(
        request,
        agent,
        conversation_store=store,
        locale=locale,
        max_requests_per_turn=CHAT_MAX_REQUESTS_PER_TURN,
    )


async def _thread_id(request: Request) -> str | None:
    """The AG-UI ``threadId`` of the request body (``None`` when the body is not a run input; the
    adapter then answers the request itself)."""
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    value = body.get("threadId") or body.get("thread_id")
    return str(value)[:200] if isinstance(value, str) and value else None


def _prompts(ow: Any) -> Any:
    try:
        registry = getattr(ow.services, "prompts", None)
    except Exception:  # services cannot be built (e.g. no capabilities): the workspace layer still works
        registry = None
    if registry is None:
        from orange_core.prompts import PromptRegistry

        registry = PromptRegistry.for_workspace(ow.workspace.paths.prompts_dir)
    return registry


def _catalog(state: Any, ow: Any) -> Any:
    try:
        catalog = getattr(ow.services, "catalog", None)
    except Exception:
        catalog = None
    if catalog is None:
        from orange_core.budget import default_catalog

        catalog = default_catalog(state.app_config)
    return catalog


def _build_agent(state: Any, ow: Any, conversation_id: str | None = None) -> Any:
    from orange_core.budget import RequestMeter, clean_params
    from orange_core.models import resolve_role
    from orange_core.skills import skill_dirs
    from orange_runtime.chat import build_chat_agent

    attribution = CallAttribution(role=CHAT_ROLE, workspace_id=ow.id, stage=CHAT_STAGE)
    config = ow.workspace.config
    plan = resolve_role(CHAT_ROLE, app=state.app_config, project=config)
    model_ref = plan.require_primary()
    prompt = _prompts(ow).render(CHAT_PROMPT_ID)
    tools = _tools(state, ow)
    meter = RequestMeter(
        ow.workspace,
        attribution=attribution,
        prompt_ref=prompt.ref,
        params=clean_params(
            {
                "max_requests": CHAT_MAX_REQUESTS_PER_TURN,
                "output_language": config.locale.agent_language,
                "fallbacks": [ref.ref for ref in plan.fallbacks],
                "tools": sorted(spec.name for spec in tools),
            }
        ),
        conversation_id=conversation_id,
        catalog=_catalog(state, ow),
    )
    # Refuse the turn before any model is contacted (402 budget.exceeded / 423 workspace.read_only).
    meter.check()
    resolver = state.extras.get("chat_resolver") or state.provider_resolver
    return build_chat_agent(
        model_ref=model_ref,
        fallback_models=list(plan.fallbacks),
        resolver=resolver,
        tools=tools,
        skill_dirs=skill_dirs(ow.workspace),
        instructions=prompt.text,
        output_language=config.locale.agent_language,
        attribution=attribution,
        model_factory=state.extras.get("chat_model_factory"),
        name="orange_chat",
        meter=meter,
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
