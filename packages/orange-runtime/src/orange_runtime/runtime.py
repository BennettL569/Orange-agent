"""``PydanticAIRuntime``: the production :class:`~orange_core.runtime_api.AgentRuntime` (ARCHITECTURE.md §5).

One :class:`~orange_core.runtime_api.AgentCall` = one fresh ``pydantic_ai.Agent`` run:

* **instructions** = ``call.instructions`` + :func:`orange_core.prompts.language_instruction` for
  ``call.output_language`` (+ a short note on ``request_user_input`` when NeedsInput is allowed);
* **output** = an output tool ``final_result`` for ``call.output_type``; with
  ``allow_needs_input=True`` a second output tool ``request_user_input`` returning
  :class:`~orange_core.runtime_api.NeedsInput` (-> ``AgentResult.needs_input``);
* **tools** = ``call.tools`` via :func:`orange_runtime.tools.tool_from_spec`;
* **models** = ``call.model`` then ``call.fallback_models`` (a ``FallbackModel`` that moves on after a
  provider error); providers whose credentials cannot be resolved are skipped, and if none remains
  the call raises :class:`ModelUnavailable`. ``AgentResult.model`` is the model that actually answered;
* **limits** = ``UsageLimits(request_limit=call.max_requests)``, ``timeout=call.timeout_s``,
  ``temperature`` / ``max_output_tokens`` through the model settings;
* **provider quotas** = every model sits behind its provider's process-wide limiter
  (:mod:`orange_runtime.limits`: ``max_concurrent`` / ``requests_per_minute``, shared with every other
  runtime and chat agent of the process); waiting for a slot counts toward ``timeout_s``;
* **ids** = ``trace_id`` is ``call.metadata["trace_id"]`` when the caller supplies one (to correlate
  logs or :meth:`PydanticAIRuntime.cancel` the call) or a fresh ``trc_<ULID>``.

Error mapping (pydantic-ai -> Orange):

==============================================  ===========================================
``RunTimedOut``                                 :class:`AgentTimeout`
``RunCancelled`` (``cancel()``, ``ctx.cancel``)   :class:`AgentCancelled`
``UsageLimitExceeded``                          :class:`~orange_runtime.errors.UsageLimitReached`
``FallbackExceptionGroup`` / ``ModelAPIError``    :class:`ModelUnavailable` (``details.transient``)
(incl. empty / unreadable responses, which are
also ``UnexpectedModelBehavior`` since 2.75)
``ModelFeatureUnsupportedError`` (2.78, also a   :class:`ModelUnavailable` (non-transient)
``ModelAPIError``): the model cannot serve the
request and ``FallbackModel`` tries the next one
``UnexpectedModelBehavior`` (output retries,     :class:`OutputValidationFailed`
tool retries exhausted, content filter...)
``UserError`` from a model (setup / request)     :class:`ModelUnavailable`
any other ``UserError`` (the call itself is      :class:`RuntimeFailure` (``details.reason``)
wrong: resume misuse, conflicting names...)
an ``OrangeError`` raised by a tool              re-raised unchanged
anything else                                    :class:`RuntimeFailure` (redacted message)
==============================================  ===========================================

Mistakes in the call's own configuration are :class:`RuntimeFailure`, never :class:`ModelUnavailable`
(that would send the user to check providers and keys): a tool named like an output tool
(``final_result``, ``request_user_input``) or two tools with one name (``details.reason`` =
``reserved_tool_name`` / ``duplicate_tool_name``), a tool whose signature has no schema, an
``output_type`` pydantic cannot describe as JSON schema, ... - always with ``details["trace_id"]``.

Every raised error carries ``details["trace_id"]`` and, when any model request completed or was sent
and its answer lost, ``details["usage"]`` (a ``Usage`` dump) and ``details["usage_by_model"]`` (the same
per model ref): the budget ledger charges failed calls too. Token counts a provider leaves out are
estimated (:mod:`orange_runtime.usage`).
``asyncio.CancelledError`` (the awaiting task was cancelled) always propagates untouched.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from importlib import metadata as importlib_metadata
from typing import Any, TypeVar

import pydantic_ai
from orange_core.errors import OrangeError
from orange_core.ids import new_id
from orange_core.prompts import language_instruction
from orange_core.runtime_api import (
    AgentCall,
    AgentCancelled,
    AgentResult,
    AgentTimeout,
    ModelRef,
    ModelUnavailable,
    NeedsInput,
    OutputValidationFailed,
    ProviderResolver,
    RuntimeFailure,
    Usage,
)
from orange_core.secrets import redact
from pydantic import BaseModel
from pydantic_ai import (
    Agent,
    CancellationToken,
    FallbackExceptionGroup,
    ModelAPIError,
    RunCancelled,
    RunTimedOut,
    ToolOutput,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    UsageLimits,
    UserError,
    capture_run_messages,
)
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelRequest, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage, RunUsage

from orange_runtime import __version__ as _orange_runtime_version
from orange_runtime.errors import UsageLimitReached, api_error_summary, is_transient_api_error
from orange_runtime.limits import ProviderLimiterRegistry, rate_limited
from orange_runtime.models import ModelCache, ModelFactory, build_model
from orange_runtime.tools import DEFAULT_TOOL_RETRIES, tool_from_spec
from orange_runtime.usage import request_usage, unanswered_usage

__all__ = [
    "NEEDS_INPUT_TOOL",
    "OUTPUT_TOOL",
    "RESERVED_TOOL_NAMES",
    "PydanticAIRuntime",
    "map_usage",
    "usage_from_messages",
]

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

OUTPUT_TOOL = "final_result"
NEEDS_INPUT_TOOL = "request_user_input"
#: Names a ``ToolSpec`` may not use (the runtime's own output tools).
RESERVED_TOOL_NAMES = frozenset({OUTPUT_TOOL, NEEDS_INPUT_TOOL})

#: Set on a ``UserError`` raised while a model prepared or made a request (-> ``ModelUnavailable``).
_MODEL_ERROR_FLAG = "_orange_from_model"

_NEEDS_INPUT_NOTE = (
    f"If you cannot complete the task without information that only the user can provide, call "
    f"`{NEEDS_INPUT_TOOL}` with one precise question (and the reason you need it) instead of guessing. "
    "Otherwise return the result normally."
)


def _dist_version(name: str) -> str:
    try:
        return importlib_metadata.version(name)
    except importlib_metadata.PackageNotFoundError:  # pragma: no cover - broken install
        return "unknown"


def map_usage(usage: RunUsage | None) -> Usage:
    """pydantic-ai ``RunUsage`` -> Orange ``Usage`` (``Decimal`` cost -> ``float``; unknown price -> ``None``)."""
    if usage is None:
        return Usage()
    cost = usage.cost
    return Usage(
        requests=usage.requests,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        cost_usd=float(cost) if cost is not None else None,
    )


def usage_from_messages(messages: Sequence[ModelMessage]) -> Usage:
    """Usage of the model responses in ``messages`` (used when a run fails before returning a result)."""
    total = Usage()
    for message in messages:
        if not isinstance(message, ModelResponse):
            continue
        u = message.usage
        cost = getattr(u, "cost", None)
        total = total + Usage(
            requests=1,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_tokens,
            cache_write_tokens=u.cache_write_tokens,
            cost_usd=float(cost) if cost is not None else None,
        )
    return total


class _ServedBy:
    """Records which configured model answered and what each one used (per call; shared by the call's
    model wrappers)."""

    def __init__(self) -> None:
        self.ref: ModelRef | None = None
        self._requests: list[tuple[str, Usage, RequestUsage | None]] = []

    def add(self, ref: ModelRef, usage: Usage, reported: RequestUsage | None = None) -> None:
        self._requests.append((ref.ref, usage, reported))

    def by_model(self) -> dict[str, Usage]:
        """Usage per model ref (empty when nothing was sent), the model of the last request at the end."""
        parts: dict[str, Usage] = {}
        for ref, usage, reported in self._requests:
            # pydantic-ai prices a response only after the model returned it.
            cost = reported.cost if reported is not None and not usage.estimated else None
            if cost is not None:
                usage = usage.model_copy(update={"cost_usd": float(cost)})
            parts[ref] = parts.pop(ref, Usage()) + usage
        return parts


def _flag_model_error(exc: UserError) -> None:
    setattr(exc, _MODEL_ERROR_FLAG, True)


def _is_model_error(exc: BaseException) -> bool:
    return bool(getattr(exc, _MODEL_ERROR_FLAG, False))


def _feedback_bytes(messages: Sequence[ModelMessage]) -> int:
    """Size of what later requests add besides the model's own answers: tool results and corrections."""
    added = [replace(m, instructions=None) for m in messages[1:] if isinstance(m, ModelRequest)]
    return len(ModelMessagesTypeAdapter.dump_json(added)) if added else 0


class _TaggedModel(WrapperModel):
    """Delegates to a cached model and records its :class:`ModelRef` after every successful request.

    A ``UserError`` raised by the model itself (preparing or making a request: unsupported setting,
    missing credentials...) is flagged so that :meth:`PydanticAIRuntime._map_error` reports it as
    :class:`ModelUnavailable`; ``UserError``s from the agent graph are call errors instead.
    ``max_feedback_bytes``: see :class:`PydanticAIRuntime`.
    """

    def __init__(
        self, wrapped: Model, ref: ModelRef, served: _ServedBy, max_feedback_bytes: int | None = None
    ) -> None:
        super().__init__(wrapped)
        self.orange_ref = ref
        self.orange_served = served
        self.orange_max_feedback = max_feedback_bytes

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        limit = self.orange_max_feedback
        if limit is not None and _feedback_bytes(messages) > limit:
            raise RuntimeFailure(
                f"tool results and corrections exceed {limit} bytes; the next request was not sent",
                details={"reason": "feedback_limit"},
            )
        try:
            response = await self.wrapped.request(messages, model_settings, model_request_parameters)
        except UserError as exc:
            _flag_model_error(exc)
            raise
        except (asyncio.CancelledError, UnexpectedModelBehavior):
            # Sent, and billed by most providers, but the answer is lost: timeout, stop, unreadable reply.
            self.orange_served.add(self.orange_ref, unanswered_usage(messages, model_request_parameters))
            raise
        self.orange_served.ref = self.orange_ref
        self.orange_served.add(
            self.orange_ref,
            request_usage(
                response.usage, messages=messages, params=model_request_parameters, response=response
            ),
            response.usage,
        )
        return response

    def prepare_request(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return self.wrapped.prepare_request(*args, **kwargs)
        except UserError as exc:
            _flag_model_error(exc)
            raise

    @asynccontextmanager
    async def request_stream(self, *args: Any, **kwargs: Any):  # type: ignore[override]
        consuming = False
        try:
            async with self.wrapped.request_stream(*args, **kwargs) as stream:
                consuming = True
                yield stream
                consuming = False
        except UserError as exc:
            if not consuming:  # raised by the model opening / closing the stream, not by the consumer
                _flag_model_error(exc)
            raise
        self.orange_served.ref = self.orange_ref


class PydanticAIRuntime:
    """:class:`~orange_core.runtime_api.AgentRuntime` on pydantic-ai.

    Args:
        resolver: turns ``ModelRef.provider`` into a :class:`ResolvedProvider` (credentials included).
        model_factory: ``(ref, provider) -> pydantic_ai Model``; defaults to
            :func:`orange_runtime.models.build_model`. Tests pass a factory returning ``FunctionModel``s.
        output_retries / tool_retries: retry budgets for invalid output and failing tools.
        cache_size: number of built models kept (SDK clients are reused across calls).
        limiters: per-provider request limiters; default the process-wide registry
            (:func:`orange_runtime.limits.global_provider_limiters`), so every runtime of the process
            shares one quota per provider.
        max_feedback_bytes: the most that tool results and corrections of invalid answers may add to a
            call's later requests; a larger request is not sent and the call fails. For runs with a hard
            cost cap, which have to know the size of every request beforehand. Default: no limit.
    """

    name = "pydantic-ai"

    def __init__(
        self,
        resolver: ProviderResolver,
        *,
        model_factory: ModelFactory | None = None,
        output_retries: int = 2,
        tool_retries: int = DEFAULT_TOOL_RETRIES,
        cache_size: int = 64,
        limiters: ProviderLimiterRegistry | None = None,
        max_feedback_bytes: int | None = None,
    ) -> None:
        self.resolver = resolver
        self.max_feedback_bytes = max_feedback_bytes
        self.models = ModelCache(model_factory or build_model, max_size=cache_size)
        self.limiters = limiters
        self.output_retries = output_retries
        self.tool_retries = tool_retries
        self._active: dict[str, list[CancellationToken]] = {}
        self._active_lock = threading.Lock()

    # --- AgentRuntime -----------------------------------------------------------------------------

    def describe(self) -> dict[str, Any]:
        """Name and installed versions, recorded in provenance."""
        return {
            "runtime": self.name,
            "version": pydantic_ai.__version__,
            "pydantic_ai": pydantic_ai.__version__,
            "pydantic_ai_harness": _dist_version("pydantic-ai-harness"),
            "orange_runtime": _orange_runtime_version,
        }

    async def run(self, call: AgentCall[T]) -> AgentResult[T]:
        trace_id = self._trace_id(call)
        started = time.perf_counter()
        served = _ServedBy()
        model, refs = self._model_for(call, served, trace_id)
        try:
            agent = self._agent_for(call, model)
        except OrangeError as exc:  # RuntimeFailure from a tool spec / reserved or duplicate name
            exc.details.setdefault("trace_id", trace_id)
            exc.details.setdefault("role", call.role)
            raise
        except Exception as exc:  # e.g. an output_type pydantic(-ai) cannot turn into a JSON schema
            raise RuntimeFailure(
                f"invalid agent call for role {call.role!r}: {type(exc).__name__}: {redact(str(exc))[:300]}",
                details={"trace_id": trace_id, "role": call.role, "reason": type(exc).__name__},
            ) from exc
        token = CancellationToken()
        with self._active_lock:
            self._active.setdefault(trace_id, []).append(token)
        messages: list[ModelMessage] = []
        try:
            with capture_run_messages() as messages:
                result = await agent.run(
                    call.user_prompt,
                    model_settings=self._model_settings(call),
                    usage_limits=UsageLimits(request_limit=call.max_requests),
                    timeout=call.timeout_s,
                    cancellation_token=token,
                    metadata={"orange_trace_id": trace_id, "role": call.role, "prompt_ref": call.prompt_ref},
                )
        except BaseException as exc:
            mapped = self._map_error(exc, call, trace_id, messages, refs, served.by_model())
            if mapped is exc:
                raise
            raise mapped from exc
        finally:
            with self._active_lock:
                tokens = self._active.get(trace_id, [])
                if token in tokens:
                    tokens.remove(token)
                if not tokens:
                    self._active.pop(trace_id, None)

        by_model = served.by_model()
        output: Any = result.output
        needs_input: NeedsInput | None = None
        if isinstance(output, NeedsInput) and not _is_needs_input_type(call.output_type):
            needs_input, output = output, None
        return AgentResult[call.output_type](  # type: ignore[name-defined]
            output=output,
            needs_input=needs_input,
            usage=sum(by_model.values(), Usage()) if by_model else map_usage(result.usage),
            usage_by_model=by_model if len(by_model) > 1 else {},
            model=served.ref or refs[0],
            prompt_ref=call.prompt_ref,
            trace_id=trace_id,
            duration_s=round(time.perf_counter() - started, 6),
        )

    # --- cancellation -----------------------------------------------------------------------------

    def cancel(self, trace_id: str) -> bool:
        """Cancel the in-flight call(s) with this trace id (they raise :class:`AgentCancelled`). False if unknown."""
        with self._active_lock:
            tokens = list(self._active.get(trace_id, []))
        for token in tokens:
            token.cancel()
        return bool(tokens)

    def cancel_all(self) -> int:
        """Cancel every in-flight call (e.g. on server shutdown); returns how many were cancelled."""
        with self._active_lock:
            tokens = [token for group in self._active.values() for token in group]
        for token in tokens:
            token.cancel()
        return len(tokens)

    def active_trace_ids(self) -> list[str]:
        with self._active_lock:
            return list(self._active)

    # --- building blocks --------------------------------------------------------------------------

    @staticmethod
    def _trace_id(call: AgentCall[Any]) -> str:
        supplied = call.metadata.get("trace_id")
        return supplied if isinstance(supplied, str) and supplied else new_id("trc")

    def _model_for(
        self, call: AgentCall[Any], served: _ServedBy, trace_id: str
    ) -> tuple[Model, list[ModelRef]]:
        models: list[Model] = []
        refs: list[ModelRef] = []
        problems: list[dict[str, Any]] = []
        for ref in [call.model, *call.fallback_models]:
            if ref in refs:
                continue
            try:
                provider = self.resolver.resolve(ref.provider)
                # Inside the limiter: a call stopped while it waits for a slot has sent nothing.
                tagged = _TaggedModel(self.models.get(ref, provider), ref, served, self.max_feedback_bytes)
                base = rate_limited(tagged, provider, self.limiters)
            except ModelUnavailable as exc:
                problems.append({"model": ref.ref, "code": exc.code, "message": redact(exc.message)})
                log.warning("model %s unavailable for role %s: %s", ref.ref, call.role, redact(exc.message))
                continue
            except UserError as exc:
                problems.append(
                    {"model": ref.ref, "code": ModelUnavailable.code, "message": redact(str(exc))}
                )
                continue
            models.append(base)
            refs.append(ref)
        if not models:
            raise ModelUnavailable(
                f"no usable model for role {call.role!r}",
                details={"trace_id": trace_id, "role": call.role, "models": problems},
            )
        if len(models) == 1:
            return models[0], refs
        return FallbackModel(models[0], *models[1:]), refs

    @staticmethod
    def _check_tool_names(call: AgentCall[Any]) -> None:
        seen: set[str] = set()
        for spec in call.tools:
            if spec.name in RESERVED_TOOL_NAMES:
                raise RuntimeFailure(
                    f"tool name {spec.name!r} is reserved for the runtime's output tools",
                    details={"tool": spec.name, "reason": "reserved_tool_name"},
                )
            if spec.name in seen:
                raise RuntimeFailure(
                    f"two tools are named {spec.name!r}",
                    details={"tool": spec.name, "reason": "duplicate_tool_name"},
                )
            seen.add(spec.name)

    def _agent_for(self, call: AgentCall[Any], model: Model) -> Agent[None, Any]:
        self._check_tool_names(call)
        output_spec: Any
        if call.allow_needs_input and not _is_needs_input_type(call.output_type):
            output_spec = [
                ToolOutput(call.output_type, name=OUTPUT_TOOL, description="Return the final result."),
                ToolOutput(
                    NeedsInput,
                    name=NEEDS_INPUT_TOOL,
                    description="Ask the user one question that blocks the task (instead of the final result).",
                ),
            ]
        else:
            output_spec = ToolOutput(
                call.output_type, name=OUTPUT_TOOL, description="Return the final result."
            )
        tools = [tool_from_spec(spec, call.attribution, max_retries=self.tool_retries) for spec in call.tools]
        return Agent(
            model,
            output_type=output_spec,
            instructions=self._instructions(call),
            tools=tools,
            retries={"tools": self.tool_retries, "output": self.output_retries},
            name=_agent_name(call.role),
            defer_model_check=True,
        )

    @staticmethod
    def _instructions(call: AgentCall[Any]) -> str:
        parts = [call.instructions.strip(), language_instruction(call.output_language)]
        if call.allow_needs_input and not _is_needs_input_type(call.output_type):
            parts.append(_NEEDS_INPUT_NOTE)
        return "\n\n".join(p for p in parts if p)

    @staticmethod
    def _model_settings(call: AgentCall[Any]) -> ModelSettings | None:
        settings = ModelSettings()
        if call.temperature is not None:
            settings["temperature"] = call.temperature
        if call.max_output_tokens is not None:
            settings["max_tokens"] = call.max_output_tokens
        return settings or None

    def _map_error(
        self,
        exc: BaseException,
        call: AgentCall[Any],
        trace_id: str,
        messages: Sequence[ModelMessage],
        refs: list[ModelRef],
        by_model: Mapping[str, Usage],
    ) -> BaseException:
        """The Orange error to raise for ``exc`` (``exc`` itself when it must propagate unchanged)."""
        if not isinstance(exc, Exception):  # CancelledError, KeyboardInterrupt, SystemExit
            return exc
        usage = sum(by_model.values(), Usage()) if by_model else _failure_usage(exc, messages)
        details: dict[str, Any] = {"trace_id": trace_id, "role": call.role, "models": [r.ref for r in refs]}
        spent: dict[str, Any] = {}
        if usage is not None:
            spent["usage"] = usage.model_dump()
        if by_model:
            spent["usage_by_model"] = {ref: part.model_dump() for ref, part in by_model.items()}
        if isinstance(exc, OrangeError):
            for key, value in details.items():
                exc.details.setdefault(key, value)
            # A tool may pass on the error of a call of its own, which was charged there: never twice.
            for key in ("usage", "usage_by_model"):
                exc.details.pop(key, None)
            exc.details.update(spent)
            return exc
        details.update(spent)
        if isinstance(exc, RunTimedOut):
            return AgentTimeout(
                f"agent call for role {call.role!r} timed out after {call.timeout_s:g}s", details=details
            )
        if isinstance(exc, RunCancelled):
            return AgentCancelled(f"agent call for role {call.role!r} was cancelled", details=details)
        if isinstance(exc, UsageLimitExceeded):
            details["max_requests"] = call.max_requests
            return UsageLimitReached(redact(str(exc))[:300], details=details)
        if isinstance(exc, FallbackExceptionGroup):
            details["errors"] = [api_error_summary(e) for e in exc.exceptions]
            details["transient"] = all(is_transient_api_error(e) for e in exc.exceptions)
            return ModelUnavailable(f"all models failed for role {call.role!r}", details=details)
        # Before UnexpectedModelBehavior: since pydantic-ai 2.75 an empty / unreadable provider response is a
        # ModelEmptyResponseError / ModelInvalidResponseError, which subclasses *both*. It is a provider
        # failure (FallbackModel falls back on it), so it maps the same with or without fallback models.
        if isinstance(exc, ModelAPIError):
            details["errors"] = [api_error_summary(exc)]
            details["transient"] = is_transient_api_error(exc)
            return ModelUnavailable(f"model request failed for role {call.role!r}", details=details)
        if isinstance(exc, UnexpectedModelBehavior):
            details["reason"] = type(exc).__name__
            return OutputValidationFailed(
                f"model output for role {call.role!r} was not usable: {redact(exc.message)[:300]}",
                details=details,
            )
        if isinstance(exc, UserError):
            if _is_model_error(exc):
                return ModelUnavailable(f"model setup failed: {redact(str(exc))[:300]}", details=details)
            details["reason"] = "invalid_call"
            return RuntimeFailure(
                f"invalid agent call for role {call.role!r}: {redact(str(exc))[:300]}", details=details
            )
        log.error("unexpected %s in agent call for role %s", type(exc).__name__, call.role)
        details["reason"] = type(exc).__name__
        return RuntimeFailure(
            f"agent call failed: {type(exc).__name__}: {redact(str(exc))[:300]}", details=details
        )


def _is_needs_input_type(output_type: type) -> bool:
    return isinstance(output_type, type) and issubclass(output_type, NeedsInput)


def _agent_name(role: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in role)
    return f"orange_{cleaned}" if cleaned else "orange_agent"


def _failure_usage(exc: Exception, messages: Sequence[ModelMessage]) -> Usage | None:
    usage = getattr(exc, "usage", None)
    if isinstance(usage, RunUsage) and usage.requests:
        return map_usage(usage)
    if messages:
        computed = usage_from_messages(messages)
        if computed.requests:
            return computed
    return None
