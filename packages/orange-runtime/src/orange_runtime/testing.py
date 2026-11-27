"""Test helpers for runtime-level tests (ARCHITECTURE.md §2: LLMs are never called in tests).

A *script* drives a fake model turn by turn. The handler receives a :class:`Turn` (what the model
would see: prompt, instructions, the latest tool results, retry feedback, available tools) and
returns a reply::

    def script(turn: Turn) -> Reply:
        if not turn.tool_results:
            return call_tool("search", query="graphene")          # step 1: call a tool
        return final({"summary": f"{len(turn.tool_results[0].content)} hits"})  # step 2: output

    runtime = function_model_runtime(script)                       # PydanticAIRuntime + FunctionModel
    result = await runtime.run(call)

Replies: :func:`call_tool` / :class:`CallTools`, :func:`final` / :class:`Final` (an instance or
dict for ``call.output_type``), :func:`ask` / :class:`Ask` (``NeedsInput``), :func:`text` /
:class:`Text` (plain text: only valid for chat agents). Handlers may be sync or async and may raise
(e.g. ``pydantic_ai.ModelHTTPError`` to simulate a provider outage). ``usage=(input, output)`` on a
reply fixes the token counts of that model response.

* :func:`function_model` - a ``FunctionModel`` with both ``function`` and ``stream_function``
  (streaming is needed by AG-UI and by capabilities that observe events).
* :func:`function_model_runtime` - a :class:`PydanticAIRuntime` whose model factory returns
  ``FunctionModel``s; pass a mapping ``{model name or "provider:model": handler}`` to give each
  model (primary, fallbacks) its own script.
* :func:`scripted_fake_runtime` - the same scripts on :class:`orange_core.testing.FakeRuntime`
  (tools executed in-process), used by the runtime contract suite.
* :class:`FakeResolver` - a :class:`ProviderResolver` over a dict, with keyless fakes for any id.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

from orange_core.prompts import language_instruction
from orange_core.runtime_api import (
    AgentCall,
    AgentRuntime,
    AgentTimeout,
    ApiProtocol,
    ModelRef,
    ModelUnavailable,
    NeedsInput,
    OutputValidationFailed,
    QuestionCategory,
    ResolvedProvider,
)
from orange_core.testing import FakeRuntime
from pydantic import BaseModel
from pydantic_ai import ModelRetry, ToolFailed
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.usage import RequestUsage

from orange_runtime.errors import UsageLimitReached
from orange_runtime.runtime import NEEDS_INPUT_TOOL, OUTPUT_TOOL, PydanticAIRuntime
from orange_runtime.tools import tool_from_spec

__all__ = [
    "Ask",
    "CallTools",
    "FakeResolver",
    "Final",
    "Reply",
    "ScriptHandler",
    "Text",
    "ToolResult",
    "Turn",
    "ask",
    "call_tool",
    "final",
    "function_model",
    "function_model_runtime",
    "scripted_fake_runtime",
    "text",
]


# --- script vocabulary -----------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolResult:
    """The result of one tool call, as the model sees it on its next turn."""

    name: str
    content: Any
    outcome: str = "success"  # success | retried | failed | denied | interrupted
    tool_call_id: str | None = None


@dataclass
class Turn:
    """One model request as the scripted model sees it."""

    index: int
    model: str
    user_prompt: str
    instructions: str
    tool_results: list[ToolResult] = field(default_factory=list)
    retry_feedback: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    output_tools: list[str] = field(default_factory=list)
    messages: list[ModelMessage] = field(default_factory=list)

    def result(self, name: str) -> ToolResult:
        """The latest result of tool ``name`` (``KeyError`` if it was not called in the last turn)."""
        for item in reversed(self.tool_results):
            if item.name == name:
                return item
        raise KeyError(name)


Usage2 = tuple[int, int] | None


@dataclass
class CallTools:
    calls: list[tuple[str, dict[str, Any]]]
    usage: Usage2 = None


@dataclass
class Final:
    output: BaseModel | dict[str, Any]
    usage: Usage2 = None


@dataclass
class Ask:
    needs_input: NeedsInput
    usage: Usage2 = None


@dataclass
class Text:
    text: str
    usage: Usage2 = None


Reply = CallTools | Final | Ask | Text
ScriptHandler = Callable[[Turn], "Reply | Awaitable[Reply]"]


def call_tool(name: str, /, **args: Any) -> CallTools:
    return CallTools(calls=[(name, args)])


def final(output: BaseModel | dict[str, Any], *, usage: Usage2 = None) -> Final:
    return Final(output=output, usage=usage)


def ask(
    question: str,
    why: str = "needed to continue",
    options: list[str] | None = None,
    category: QuestionCategory = QuestionCategory.OTHER,
) -> Ask:
    return Ask(NeedsInput(question=question, why=why, options=options or [], category=category))


def text(value: str, *, usage: Usage2 = None) -> Text:
    return Text(text=value, usage=usage)


async def _resolve(handler: ScriptHandler, turn: Turn) -> Reply:
    reply = handler(turn)
    if inspect.isawaitable(reply):
        reply = await reply
    if not isinstance(reply, CallTools | Final | Ask | Text):
        raise TypeError(f"script handler returned {type(reply).__name__}, expected a Reply")
    return reply


def _payload(value: BaseModel | dict[str, Any]) -> dict[str, Any]:
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else dict(value)


# --- FunctionModel ---------------------------------------------------------------------------------


def _turn_from_messages(messages: list[ModelMessage], info: AgentInfo, model_name: str) -> Turn:
    user_prompt = ""
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    user_prompt = part.content
                    break
            if user_prompt:
                break
    results: list[ToolResult] = []
    feedback: list[str] = []
    last = messages[-1] if messages else None
    if isinstance(last, ModelRequest):
        for part in last.parts:
            if isinstance(part, ToolReturnPart):
                results.append(
                    ToolResult(
                        name=part.tool_name,
                        content=part.content,
                        outcome=str(getattr(part, "outcome", "success") or "success"),
                        tool_call_id=part.tool_call_id,
                    )
                )
            elif "retry" in getattr(part, "part_kind", ""):
                content = getattr(part, "content", "")
                feedback.append(content if isinstance(content, str) else json.dumps(content, default=str))
    return Turn(
        index=sum(1 for m in messages if isinstance(m, ModelResponse)),
        model=model_name,
        user_prompt=user_prompt,
        instructions=info.instructions or "",
        tool_results=results,
        retry_feedback=feedback,
        tools=[t.name for t in info.function_tools],
        output_tools=[t.name for t in info.output_tools],
        messages=list(messages),
    )


def _output_tool(info: AgentInfo, preferred: str) -> str:
    names = [t.name for t in info.output_tools]
    if preferred in names or not names:
        return preferred
    return names[0]


def _tool_calls(reply: Reply, info: AgentInfo, index: int) -> list[tuple[str, dict[str, Any], str]]:
    if isinstance(reply, CallTools):
        return [(name, args, f"call_{index}_{i}") for i, (name, args) in enumerate(reply.calls)]
    if isinstance(reply, Final):
        return [(_output_tool(info, OUTPUT_TOOL), _payload(reply.output), f"out_{index}")]
    if isinstance(reply, Ask):
        # Always the NeedsInput tool name, even when the call does not offer it: that is exactly how a
        # misbehaving model looks to the runtime.
        return [(NEEDS_INPUT_TOOL, reply.needs_input.model_dump(mode="json"), f"ask_{index}")]
    return []


def function_model(handler: ScriptHandler, *, model_name: str = "scripted") -> FunctionModel:
    """A ``FunctionModel`` (non-streaming and streaming) driven by ``handler``."""

    async def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        turn = _turn_from_messages(messages, info, model_name)
        reply = await _resolve(handler, turn)
        usage = (
            RequestUsage(input_tokens=reply.usage[0], output_tokens=reply.usage[1]) if reply.usage else None
        )
        if isinstance(reply, Text):
            parts: list[Any] = [TextPart(reply.text)]
        else:
            parts = [
                ToolCallPart(name, args, tool_call_id=cid)
                for name, args, cid in _tool_calls(reply, info, turn.index)
            ]
        if usage is None:
            return ModelResponse(parts=parts)
        return ModelResponse(parts=parts, usage=usage)

    async def stream_function(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        turn = _turn_from_messages(messages, info, model_name)
        reply = await _resolve(handler, turn)
        if isinstance(reply, Text):
            words = reply.text.split(" ")
            for i, word in enumerate(words):
                yield word if i == len(words) - 1 else word + " "
            return
        yield {
            i: DeltaToolCall(name=name, json_args=json.dumps(args), tool_call_id=cid)
            for i, (name, args, cid) in enumerate(_tool_calls(reply, info, turn.index))
        }

    return FunctionModel(function, stream_function=stream_function, model_name=model_name)


class FakeResolver:
    """In-memory :class:`~orange_core.runtime_api.ProviderResolver`.

    ``providers`` maps ids to resolved providers. Unknown ids resolve to a keyless OpenAI-compatible
    fake (``http://127.0.0.1:9/v1``, never contacted) unless ``allow_any=False``; ids listed in
    ``missing_keys`` raise :class:`ModelUnavailable` like a real resolver whose key is not configured.
    Every resolved id is appended to :attr:`calls`.
    """

    def __init__(
        self,
        providers: Mapping[str, ResolvedProvider] | None = None,
        *,
        allow_any: bool = True,
        missing_keys: Collection[str] = (),
    ) -> None:
        self.providers = dict(providers or {})
        self.allow_any = allow_any
        self.missing_keys = set(missing_keys)
        self.calls: list[str] = []

    def resolve(self, provider_id: str) -> ResolvedProvider:
        self.calls.append(provider_id)
        if provider_id in self.missing_keys:
            raise ModelUnavailable(
                f"provider {provider_id!r} has no API key configured",
                details={"provider": provider_id, "reason": "missing_key"},
            )
        if provider_id in self.providers:
            return self.providers[provider_id]
        if self.allow_any:
            return ResolvedProvider(
                id=provider_id,
                protocol=ApiProtocol.OPENAI_CHAT,
                base_url="http://127.0.0.1:9/v1",
                api_key=None,
            )
        raise ModelUnavailable(f"unknown provider {provider_id!r}", details={"provider": provider_id})


def _pick_handler(handlers: Mapping[str, ScriptHandler], ref: ModelRef) -> ScriptHandler:
    for key in (ref.ref, ref.model):
        if key in handlers:
            return handlers[key]
    raise ModelUnavailable(f"no scripted handler for model {ref.ref}", details={"model": ref.ref})


def function_model_runtime(
    handler: ScriptHandler | Mapping[str, ScriptHandler],
    *,
    resolver: FakeResolver | None = None,
    **runtime_kwargs: Any,
) -> PydanticAIRuntime:
    """A :class:`PydanticAIRuntime` whose models are ``FunctionModel``s driven by ``handler``.

    The real model factory is bypassed, so no SDK client is ever created; the resolver is still
    consulted (missing keys still raise :class:`ModelUnavailable`).
    """

    def factory(ref: ModelRef, provider: ResolvedProvider) -> FunctionModel:
        chosen = _pick_handler(handler, ref) if isinstance(handler, Mapping) else handler
        return function_model(chosen, model_name=ref.model)

    return PydanticAIRuntime(resolver or FakeResolver(), model_factory=factory, **runtime_kwargs)


# --- the same scripts on FakeRuntime ----------------------------------------------------------------


def scripted_fake_runtime(handler: ScriptHandler, **fake_kwargs: Any) -> FakeRuntime:
    """:class:`FakeRuntime` whose default handler plays ``handler``'s script.

    Tools are executed in-process (with ``ToolContext`` injection, the same error-to-retry conversion
    and the same refusal of approval-gated tools as the real runtime); ``call.timeout_s`` and ``call.max_requests`` are enforced by
    raising :class:`AgentTimeout` / :class:`~orange_runtime.errors.UsageLimitReached`. ``Text``
    replies fail with :class:`OutputValidationFailed`. Model fallbacks are not simulated.
    """

    async def play(call: AgentCall[Any]) -> Any:
        tools = {spec.name: tool_from_spec(spec, call.attribution) for spec in call.tools}
        output_tools = [OUTPUT_TOOL, *([NEEDS_INPUT_TOOL] if call.allow_needs_input else [])]
        instructions = "\n\n".join([call.instructions.strip(), language_instruction(call.output_language)])
        results: list[ToolResult] = []
        try:
            async with asyncio.timeout(call.timeout_s):
                for index in range(call.max_requests):
                    turn = Turn(
                        index=index,
                        model=call.model.model,
                        user_prompt=call.user_prompt,
                        instructions=instructions,
                        tool_results=results,
                        tools=list(tools),
                        output_tools=output_tools,
                    )
                    reply = await _resolve(handler, turn)
                    if isinstance(reply, Final):
                        return reply.output
                    if isinstance(reply, Ask):
                        return reply.needs_input
                    if isinstance(reply, Text):
                        raise OutputValidationFailed(f"role {call.role!r} answered with plain text")
                    results = []
                    for i, (name, args) in enumerate(reply.calls):
                        cid = f"call_{index}_{i}"
                        tool = tools.get(name)
                        if tool is None:
                            results.append(ToolResult(name, f"Unknown tool name: {name!r}", "retried", cid))
                            continue
                        try:
                            value = await tool.function(**args)  # type: ignore[call-arg]
                        except ModelRetry as exc:
                            results.append(ToolResult(name, str(exc), "retried", cid))
                        except ToolFailed as exc:
                            results.append(ToolResult(name, exc.message, "failed", cid))
                        else:
                            results.append(ToolResult(name, value, "success", cid))
        except TimeoutError as exc:
            raise AgentTimeout(
                f"agent call for role {call.role!r} timed out after {call.timeout_s:g}s"
            ) from exc
        raise UsageLimitReached(
            f"role {call.role!r} needed more than {call.max_requests} model requests",
            details={"max_requests": call.max_requests},
        )

    return FakeRuntime(default=play, **fake_kwargs)


def is_agent_runtime(obj: object) -> bool:
    """``isinstance(obj, AgentRuntime)`` (runtime-checkable protocol), for contract tests."""
    return isinstance(obj, AgentRuntime)
