"""AG-UI endpoint helper for the foreground chat (ARCHITECTURE.md §7 ``POST /workspaces/{ws}/chat``).

:func:`dispatch_agui` runs a chat agent (:func:`orange_runtime.chat.build_chat_agent`) for one AG-UI
``RunAgentInput`` request and returns a streaming SSE response. On top of
``AGUIAdapter.dispatch_request`` it adds:

* **no exception text on the wire**: ``RUN_ERROR`` carries a stable ``code`` and a generic, localized
  message (``errors.<code>``) - also for pydantic-ai protocol errors (``UserError``: bad resume
  payload, unknown interrupt id...), which get ``agui.protocol_error``; the error text itself is only
  logged, redacted (:func:`orange_core.secrets.redact`);
* **AskUser forwarding**: besides the normal ``TOOL_CALL_*`` events for ``ask_user_question`` and
  ``RUN_FINISHED.outcome.pendingToolCallIds`` (clients declaring ``protocolVersion: "1.0"``), every
  question is also sent as ``CUSTOM {"name": "orange.ask_user", "value": {"request_id": <tool call
  id>, "questions": [{header, question, options: [{label, description}], multi_select}]}}`` right
  after ``TOOL_CALL_END``;
* **answer validation**: a client ``tool`` message answering an ``ask_user_question`` call must be the
  JSON the model expects - ``{"<header>": ["<label>", ...]}`` (labels the question offers, one unless
  ``multi_select``; a single free-text answer ``["..."]`` is allowed when it is not an offered label)
  or the plain decline text. Anything else is refused with HTTP 422
  ``{"error": {"code": "runtime.invalid_answer", ...}}`` before the agent runs. The question an answer
  is checked against is the **server-held** one when a ``conversation_store`` is used (the client's
  copy of the assistant ``toolCalls`` cannot redefine a pending question); without a store the
  client holds the whole history, so its ``toolCalls`` are all there is;
* **server-held history**: with a ``conversation_store`` (e.g.
  :class:`~orange_runtime.conversations.SqliteConversationStore`) the adapter loads and saves the
  conversation (``threadId`` = conversation id, ``conversation_scope`` default ``"local"``); each
  turn may use at most ``max_requests_per_turn`` model requests on top of the stored usage.
* **redacted tool traffic**: every outgoing event is masked in :meth:`OrangeAGUIEventStream.transform_stream`
  (the single funnel all protocol events leave through). A ``TOOL_CALL_RESULT``'s ``content`` passes
  through :func:`redact_tool_text`; a ``RUN_FINISHED`` approval interrupt's ``message`` and ``metadata``
  are redacted too (its ``id`` / ``toolCallId`` / ``reason`` / ``responseSchema`` stay, resumption needs
  them). Tool-call argument *deltas* (``TOOL_CALL_ARGS``) are buffered per ``toolCallId`` and flushed as
  ONE redacted ``TOOL_CALL_ARGS`` just before that call's ``TOOL_CALL_END`` — redacting a partial chunk
  is unreliable (a secret can span two deltas), so the joined arguments are redacted as a whole. A
  stream that ends or errors with buffered args drops them. (pydantic-ai does not emit
  ``TOOL_CALL_CHUNK``; any such delta is buffered defensively.) The model still sees the full,
  unredacted args and results: the server-held history is saved from the agent run, never from the
  client's copy, so masking the wire copy cannot corrupt the conversation.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunErrorEvent,
    RunFinishedEvent,
    ToolCallArgsEvent,
    ToolCallChunkEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
)
from ag_ui.core import CustomEvent as AGUICustomEvent
from orange_core.errors import OrangeError
from orange_core.i18n import error_message
from orange_core.runtime_api import (
    AgentCancelled,
    AgentTimeout,
    ModelUnavailable,
    OutputValidationFailed,
    RuntimeFailure,
)
from orange_core.secrets import redact, redact_json_value
from pydantic import ValidationError
from pydantic_ai import (
    Agent,
    CapabilityEvent,
    FallbackExceptionGroup,
    ModelAPIError,
    RunCancelled,
    RunTimedOut,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    UsageLimits,
    UserError,
)
from pydantic_ai.conversation_store import ConversationStore
from pydantic_ai.ui import DEFAULT_ALLOWED_CONTENT_TYPES, NativeEvent, OnCancelFunc, OnCompleteFunc
from pydantic_ai.ui.ag_ui import AGUIAdapter, AGUIEventStream
from pydantic_ai_harness.ask_user import (
    DECLINED,
    TOOL_NAME,
    AskUserAnswer,
    AskUserRequest,
    AskUserRequestedEvent,
    AskUserResponse,
    check_response,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from orange_runtime.errors import InvalidAnswer, UsageLimitReached

__all__ = [
    "ASK_USER_EVENT",
    "DEFAULT_SCOPE",
    "INTERNAL_ERROR_CODE",
    "OrangeAGUIAdapter",
    "OrangeAGUIEventStream",
    "dispatch_agui",
    "public_error",
    "redact_tool_text",
    "validate_ask_user_answer",
]

log = logging.getLogger(__name__)

ASK_USER_EVENT = "orange.ask_user"
DEFAULT_SCOPE = "local"
INTERNAL_ERROR_CODE = RuntimeFailure.code
PROTOCOL_ERROR_CODE = "agui.protocol_error"


def _framework_code(error: BaseException) -> str | None:
    """Orange error code for a pydantic-ai run failure (same mapping as ``PydanticAIRuntime``)."""
    if isinstance(error, RunTimedOut):
        return AgentTimeout.code
    if isinstance(error, RunCancelled):
        return AgentCancelled.code
    if isinstance(error, UsageLimitExceeded):
        return UsageLimitReached.code
    if isinstance(error, ModelAPIError | FallbackExceptionGroup):  # first: empty responses are both (2.75+)
        return ModelUnavailable.code
    if isinstance(error, UnexpectedModelBehavior):
        return OutputValidationFailed.code
    return None


def public_error(error: BaseException, *, locale: str | None = None) -> tuple[str, str]:
    """``(code, message)`` safe to show a client for ``error`` - never the raw exception text."""
    if isinstance(error, OrangeError):
        return error.code, error_message(error.code, locale)
    code = _framework_code(error)
    if code is not None:
        return code, error_message(code, locale)
    if isinstance(error, UserError):  # bad resume payload, unknown interrupt id... (text is only logged)
        return PROTOCOL_ERROR_CODE, error_message(PROTOCOL_ERROR_CODE, locale)
    return INTERNAL_ERROR_CODE, error_message(INTERNAL_ERROR_CODE, locale)


def redact_tool_text(text: str) -> str:
    """:func:`orange_core.secrets.redact` for a tool result / argument string, keeping valid JSON valid.

    JSON is always redacted structurally (:func:`orange_core.secrets.redact_json_value`) and
    re-serialized: a sensitive key's whole value is masked whatever its type (a numeric ``password``
    too), and every other string passes through :func:`redact`. Text that is not JSON is redacted as
    plain text. The output is valid JSON whenever the input was.
    """
    if not text:
        return text
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return redact(text)  # not JSON: plain-text redaction
    return json.dumps(redact_json_value(parsed), ensure_ascii=False)


@dataclass
class OrangeAGUIEventStream(AGUIEventStream[Any, Any]):
    """AG-UI stream with redacted errors, tool traffic and approvals (see the module docstring)."""

    orange_locale: str | None = field(default=None, kw_only=True)

    async def transform_stream(
        self,
        stream: AsyncIterator[NativeEvent],
        on_complete: OnCompleteFunc[Any] | None = None,
        on_cancel: OnCancelFunc[Any] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        """Mask secrets on every outgoing event, buffering tool-call argument deltas (module docstring).

        ``transform_stream`` is the single funnel all protocol events leave through — ``handle_event``
        results, ``RUN_FINISHED`` from ``after_stream`` and the error path — so masking here covers tool
        results, approval interrupts and arguments alike. Argument deltas are held per ``toolCallId``
        and flushed as ONE redacted ``TOOL_CALL_ARGS`` just before that call's ``TOOL_CALL_END``; a
        stream that ends or errors with buffered args drops them. The agent's own history is unaffected:
        it is saved from the run, not from these wire events.
        """
        args_buffer: dict[str, list[str]] = {}
        events = super().transform_stream(stream, on_complete=on_complete, on_cancel=on_cancel)
        async with aclosing(events):
            async for event in events:
                if isinstance(event, ToolCallArgsEvent):
                    args_buffer.setdefault(event.tool_call_id, []).append(event.delta)
                    continue  # hold the delta; flush it redacted before END
                if isinstance(event, ToolCallChunkEvent):
                    # pydantic-ai does not emit TOOL_CALL_CHUNK; defensively buffer any delta it carries.
                    if event.delta:
                        args_buffer.setdefault(event.tool_call_id or "", []).append(event.delta)
                    event.delta = None
                    yield self._mask_outgoing(event)
                    continue
                if isinstance(event, ToolCallEndEvent):
                    buffered = args_buffer.pop(event.tool_call_id, [])
                    if buffered:
                        yield ToolCallArgsEvent(
                            tool_call_id=event.tool_call_id,
                            delta=redact_tool_text("".join(buffered)),
                            timestamp=self._get_timestamp(),
                        )
                    yield self._mask_outgoing(event)
                    continue
                yield self._mask_outgoing(event)

    def _mask_outgoing(self, event: BaseEvent) -> BaseEvent:
        """Redact a tool result's content and a ``RUN_FINISHED`` approval's message / metadata."""
        if isinstance(event, ToolCallResultEvent) and isinstance(event.content, str):
            event.content = redact_tool_text(event.content)
        elif isinstance(event, RunFinishedEvent):
            for interrupt in getattr(event.outcome, "interrupts", None) or []:
                if isinstance(interrupt.message, str):
                    interrupt.message = redact(interrupt.message)
                if interrupt.metadata is not None:
                    interrupt.metadata = redact_json_value(interrupt.metadata)
        return event

    async def on_error(self, error: Exception) -> AsyncIterator[BaseEvent]:
        self._error = True  # as the base class: no RUN_FINISHED after RUN_ERROR
        code, message = public_error(error, locale=self.orange_locale)
        log.warning("chat run failed (%s): %s", type(error).__name__, redact(str(error))[:500])
        yield RunErrorEvent(message=message, code=code, timestamp=self._get_timestamp())

    async def handle_capability_event(self, event: CapabilityEvent) -> AsyncIterator[BaseEvent]:
        if isinstance(event, AskUserRequestedEvent):
            yield AGUICustomEvent(
                name=ASK_USER_EVENT,
                value={
                    "request_id": event.request.id,
                    "questions": [q.model_dump(mode="json") for q in event.request.questions],
                },
                timestamp=self._get_timestamp(),
            )


@dataclass
class OrangeAGUIAdapter(AGUIAdapter[Any, Any]):
    """``AGUIAdapter`` producing :class:`OrangeAGUIEventStream`s (``orange_locale``: language of error messages)."""

    orange_locale: str | None = field(default=None, kw_only=True)

    def build_event_stream(self) -> OrangeAGUIEventStream:
        return OrangeAGUIEventStream(
            self.run_input,
            accept=self.accept,
            ag_ui_version=self.ag_ui_version,
            include_usage=self.include_usage,
            manage_system_prompt=self.manage_system_prompt,
            preserve_file_data=self.preserve_file_data,
            orange_locale=self.orange_locale,
        )


# --- answer validation -------------------------------------------------------------------------------


def validate_ask_user_answer(request: AskUserRequest, content: str) -> None:
    """Raise :class:`InvalidAnswer` unless ``content`` is a valid client answer to ``request``."""
    if content.strip() == DECLINED:
        return
    try:
        payload = json.loads(content)
    except (TypeError, ValueError) as exc:
        raise InvalidAnswer("the answer is not JSON", details={"request_id": request.id}) from exc
    if not isinstance(payload, dict):
        raise InvalidAnswer(
            "the answer must map each question header to labels", details={"request_id": request.id}
        )
    questions = {q.header: q for q in request.questions}
    answers: list[AskUserAnswer] = []
    for header, value in payload.items():
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise InvalidAnswer(
                f"answer for {header!r} must be a list of strings", details={"request_id": request.id}
            )
        question = questions.get(header)
        labels = {o.label for o in question.options} if question is not None else set()
        if len(value) == 1 and value[0] not in labels:
            answers.append(AskUserAnswer(header=header, custom_answer=value[0]))
        else:
            answers.append(AskUserAnswer(header=header, selected=tuple(value)))
    try:
        check_response(request, AskUserResponse(answers=tuple(answers)))
    except ValueError as exc:
        raise InvalidAnswer(redact(str(exc))[:300], details={"request_id": request.id}) from exc


def _ask_user_calls(run_input: Any) -> dict[str, AskUserRequest]:
    from pydantic_ai.messages import ToolCallPart

    calls: dict[str, AskUserRequest] = {}
    for message in run_input.messages:
        for call in getattr(message, "tool_calls", None) or []:
            if call.function.name != TOOL_NAME:
                continue
            try:
                part = ToolCallPart(TOOL_NAME, call.function.arguments, tool_call_id=call.id)
                calls[call.id] = AskUserRequest.from_tool_call(part)
            except (ValueError, ValidationError):
                continue  # malformed arguments were already rejected when the model made the call
    return calls


async def _stored_state(
    store: ConversationStore | None, conversation_id: str, scope: str | None
) -> tuple[dict[str, AskUserRequest], int]:
    if store is None:
        return {}, 0
    record = await store.read_record(conversation_id)
    if record is None or (scope is not None and record.scope != scope):
        return {}, 0
    pending: dict[str, AskUserRequest] = {}
    if record.deferred_tool_requests is not None:
        for call in record.deferred_tool_requests.calls:
            if call.tool_name == TOOL_NAME:
                try:
                    pending[call.tool_call_id] = AskUserRequest.from_tool_call(call)
                except (ValueError, ValidationError):
                    continue
    return pending, record.usage.requests


def _media_type(request: Request) -> str:
    return request.headers.get("content-type", "").split(";", 1)[0].strip().lower()


def _error_response(error: OrangeError, locale: str | None) -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "code": error.code,
                "message": error_message(error.code, locale),
                "details": error.details,
            }
        },
        status_code=error.http_status,
    )


async def dispatch_agui(
    request: Request,
    agent: Agent[Any, Any],
    *,
    conversation_store: ConversationStore | None = None,
    conversation_scope: str | None = DEFAULT_SCOPE,
    deps: Any = None,
    max_requests_per_turn: int = 50,
    locale: str | None = None,
    **run_kwargs: Any,
) -> Response:
    """Run ``agent`` for one AG-UI request and stream the events back (see the module docstring).

    ``run_kwargs`` are forwarded to ``AGUIAdapter.dispatch_request`` (``deferred_tool_results``,
    ``model_settings``, ``timeout``, ``cancellation_token``...). With a ``conversation_store``,
    ``message_history`` and ``usage`` must not be passed.
    """
    pending: dict[str, AskUserRequest] = {}
    stored_pending: dict[str, AskUserRequest] = {}
    stored_requests = 0
    run_input = None
    allowed = run_kwargs.get("allowed_content_types", DEFAULT_ALLOWED_CONTENT_TYPES)
    if allowed is None or _media_type(request) in allowed:  # else the adapter answers 415 unread
        body = await request.body()  # starlette caches it: the adapter reads it again
        try:
            run_input = OrangeAGUIAdapter.build_run_input(body)
        except (ValidationError, ValueError):
            run_input = None  # the adapter answers 422 itself
    if run_input is not None:
        try:
            stored_pending, stored_requests = await _stored_state(
                conversation_store, run_input.thread_id, conversation_scope
            )
        except Exception as exc:  # a broken store must not leak details; the adapter reports load errors too
            log.warning("cannot read conversation %s: %s", run_input.thread_id, redact(str(exc))[:300])
        # Server-held questions win: a client cannot redefine a pending question (e.g. turn a
        # single-select into a multi-select) by resending the assistant tool call with the same id.
        pending = {**_ask_user_calls(run_input), **stored_pending}
        try:
            for message in run_input.messages:
                if getattr(message, "role", None) != "tool":
                    continue
                ask_request = pending.get(message.tool_call_id)
                if ask_request is not None:
                    content = (
                        message.content if isinstance(message.content, str) else json.dumps(message.content)
                    )
                    validate_ask_user_answer(ask_request, content)
        except InvalidAnswer as exc:
            return _error_response(exc, locale)

    usage_limits = run_kwargs.pop("usage_limits", None) or UsageLimits(
        request_limit=stored_requests + max_requests_per_turn
    )
    return await OrangeAGUIAdapter.dispatch_request(
        request,
        agent=agent,
        deps=deps,
        conversation_store=conversation_store,
        conversation_scope=conversation_scope if conversation_store is not None else None,
        usage_limits=usage_limits,
        orange_locale=locale,
        **run_kwargs,
    )
