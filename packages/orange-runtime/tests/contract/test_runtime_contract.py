"""AgentRuntime contract suite (plan M0 P0-3; ARCHITECTURE.md §5).

Every ``AgentRuntime`` implementation must pass these tests. They run against:

* ``pydantic-ai`` - :class:`orange_runtime.runtime.PydanticAIRuntime` with scripted ``FunctionModel``s
  (``orange_runtime.testing.function_model_runtime``);
* ``fake`` - :class:`orange_core.testing.FakeRuntime` playing the same scripts
  (``orange_runtime.testing.scripted_fake_runtime``), so domain tests built on the fake can rely on
  the same observable behaviour.

Clauses a scripted fake cannot express (model fallbacks, provider resolution) are skipped for it.
A socket guard makes any network access fail, and all provider key variables are scrubbed.
"""

from __future__ import annotations

import asyncio
import socket
import time
from typing import Any

import pytest
from orange_core.runtime_api import (
    AgentCall,
    AgentCancelled,
    AgentResult,
    AgentRuntime,
    AgentTimeout,
    CallAttribution,
    ModelRef,
    ModelUnavailable,
    NeedsInput,
    NeedsInputRaised,
    OutputValidationFailed,
    QuestionCategory,
    RuntimeFailure,
    ToolContext,
    ToolSpec,
)
from orange_runtime.runtime import PydanticAIRuntime
from orange_runtime.testing import (
    FakeResolver,
    Turn,
    ask,
    call_tool,
    final,
    function_model_runtime,
    scripted_fake_runtime,
    text,
)
from pydantic import BaseModel
from pydantic_ai import ModelHTTPError

TARGETS = ["pydantic-ai", "fake"]

PROVIDER_ENV_VARS = [
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "MOONSHOTAI_API_KEY",
    "MOONSHOTAI_BASE_URL",
    "ALIBABA_API_KEY",
    "DASHSCOPE_API_KEY",
    "ZAI_API_KEY",
    "OPENROUTER_API_KEY",
    "OLLAMA_API_KEY",
    "OLLAMA_BASE_URL",
]


class Summary(BaseModel):
    title: str
    hits: int


class _NoNetwork(AssertionError):
    pass


@pytest.fixture(autouse=True)
def _no_network_no_env_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PROVIDER_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise _NoNetwork(f"network access attempted: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(params=TARGETS)
def target(request: pytest.FixtureRequest) -> str:
    return request.param


def build(target: str, script: Any) -> AgentRuntime:
    if target == "pydantic-ai":
        return function_model_runtime(script)
    if isinstance(script, dict):
        pytest.skip("FakeRuntime does not simulate model fallbacks")
    return scripted_fake_runtime(script)


def make_call(**overrides: Any) -> AgentCall[Any]:
    data: dict[str, Any] = {
        "role": "explorer",
        "prompt_ref": "explore.gap@3#abcd1234",
        "instructions": "Summarize the literature.",
        "user_prompt": "Find work on graph neural networks.",
        "output_type": Summary,
        "model": ModelRef(provider="test", model="primary-model"),
        "attribution": CallAttribution(
            role="explorer", workspace_id="ws_1", point_id="P0001", stage="explore"
        ),
    }
    data.update(overrides)
    return AgentCall[data["output_type"]](**data)


# --- tools used by the scripts (module level: annotations must resolve) -----------------------------

SEEN: dict[str, Any] = {}


def search_papers(query: str, limit: int = 3) -> list[str]:
    """Search papers.

    Args:
        query: Free-text query.
        limit: Maximum number of hits.
    """
    SEEN["search"] = (query, limit)
    return [f"{query}-{i}" for i in range(limit)]


async def async_lookup(key: str) -> dict[str, str]:
    await asyncio.sleep(0)
    return {"key": key, "title": f"Title of {key}"}


def contextual_tool(ctx: ToolContext, note: str) -> str:
    SEEN["ctx"] = ctx
    return f"{ctx.attribution.role}/{ctx.attribution.point_id}/{ctx.services['name']}:{note}"


def leaky_tool(query: str) -> str:
    raise ValueError(f"backend refused query {query!r} with api_key=sk-live-SECRET123456789")


def cancelling_tool(reason: str) -> str:
    raise AgentCancelled(f"stop: {reason}")


def delete_point(point_id: str) -> str:
    SEEN["deleted"] = point_id
    return f"deleted {point_id}"


SEARCH = ToolSpec(name="search_papers", description="Search the literature.", func=search_papers)
LOOKUP = ToolSpec(name="async_lookup", description="Look a work up.", func=async_lookup)
CONTEXTUAL = ToolSpec(
    name="contextual_tool",
    description="Uses the call context.",
    func=contextual_tool,
    services={"name": "svc"},
)
LEAKY = ToolSpec(name="leaky_tool", description="Always fails.", func=leaky_tool)
CANCELLING = ToolSpec(name="cancelling_tool", description="Cancels the call.", func=cancelling_tool)
DELETE = ToolSpec(
    name="delete_point",
    description="Delete a research point.",
    func=delete_point,
    side_effects=True,
    requires_approval=True,
)


# --- the contract -----------------------------------------------------------------------------------


def test_implements_protocol_and_describes_itself(target: str) -> None:
    runtime = build(target, lambda turn: final({"title": "x", "hits": 0}))
    assert isinstance(runtime, AgentRuntime)
    info = runtime.describe()
    assert isinstance(info.get("runtime"), str) and info["runtime"]
    assert isinstance(info.get("version"), str) and info["version"]


async def test_structured_output(target: str) -> None:
    runtime = build(target, lambda turn: final(Summary(title="GNN survey", hits=3)))
    call = make_call()
    result = await runtime.run(call)
    assert isinstance(result, AgentResult)
    assert result.output == Summary(title="GNN survey", hits=3)
    assert isinstance(result.output, Summary)
    assert result.needs_input is None
    assert result.require_output() is result.output
    assert result.model == call.model
    assert result.prompt_ref == call.prompt_ref
    assert isinstance(result.trace_id, str) and result.trace_id
    assert result.duration_s >= 0


async def test_structured_output_given_as_dict_is_validated(target: str) -> None:
    runtime = build(target, lambda turn: final({"title": "from dict", "hits": "7"}))
    result = await runtime.run(make_call())
    assert result.output == Summary(title="from dict", hits=7)


async def test_tool_call_then_structured_output(target: str) -> None:
    SEEN.clear()

    def script(turn: Turn):
        if not turn.tool_results:
            assert "search_papers" in turn.tools
            return call_tool("search_papers", query="gnn", limit=2)
        hits = turn.result("search_papers")
        assert hits.outcome == "success"
        return final({"title": hits.content[0], "hits": len(hits.content)})

    result = await build(target, script).run(make_call(tools=[SEARCH]))
    assert SEEN["search"] == ("gnn", 2)
    assert result.output == Summary(title="gnn-0", hits=2)


async def test_async_tool_and_several_calls_in_one_turn(target: str) -> None:
    def script(turn: Turn):
        if not turn.tool_results:
            from orange_runtime.testing import CallTools

            return CallTools(calls=[("async_lookup", {"key": "doi:1"}), ("search_papers", {"query": "q"})])
        assert {r.name for r in turn.tool_results} == {"async_lookup", "search_papers"}
        return final({"title": turn.result("async_lookup").content["title"], "hits": 3})

    result = await build(target, script).run(make_call(tools=[LOOKUP, SEARCH]))
    assert result.output == Summary(title="Title of doi:1", hits=3)


async def test_tool_context_is_injected(target: str) -> None:
    SEEN.clear()

    def script(turn: Turn):
        if not turn.tool_results:
            return call_tool("contextual_tool", note="hi")
        return final({"title": turn.result("contextual_tool").content, "hits": 1})

    call = make_call(tools=[CONTEXTUAL])
    result = await build(target, script).run(call)
    assert result.output is not None
    assert result.output.title == "explorer/P0001/svc:hi"
    ctx = SEEN["ctx"]
    assert isinstance(ctx, ToolContext)
    assert ctx.attribution == call.attribution
    assert ctx.services == {"name": "svc"}


async def test_approval_gated_tools_never_run_unattended(target: str) -> None:
    """Nobody can approve inside an AgentCall: the tool is refused (the model is told), never executed."""
    SEEN.clear()
    seen: list[Any] = []

    def script(turn: Turn):
        if not turn.tool_results:
            assert "delete_point" in turn.tools
            return call_tool("delete_point", point_id="P0001")
        seen.extend(turn.tool_results)
        return final({"title": "kept", "hits": 0})

    result = await build(target, script).run(make_call(tools=[DELETE]))
    assert "deleted" not in SEEN
    assert result.output == Summary(title="kept", hits=0)
    (refused,) = seen
    assert refused.name == "delete_point" and refused.outcome == "failed"
    assert "requires the user's approval" in str(refused.content)


async def test_tool_error_goes_back_to_the_model_redacted(target: str) -> None:
    seen: list[Any] = []

    def script(turn: Turn):
        if not turn.tool_results:
            return call_tool("leaky_tool", query="q1")
        seen.extend(turn.tool_results)
        return final({"title": "recovered", "hits": 0})

    result = await build(target, script).run(make_call(tools=[LEAKY]))
    assert result.output == Summary(title="recovered", hits=0)
    (feedback,) = seen
    assert feedback.outcome == "retried"
    assert "ValueError" in str(feedback.content)
    assert "SECRET123456789" not in str(feedback.content)


async def test_needs_input_when_allowed(target: str) -> None:
    runtime = build(
        target,
        lambda turn: ask("Which dataset?", "two candidates", ["QM9", "ZINC"], QuestionCategory.DATASET),
    )
    result = await runtime.run(make_call(allow_needs_input=True))
    assert result.output is None
    assert result.needs_input == NeedsInput(
        question="Which dataset?",
        why="two candidates",
        options=["QM9", "ZINC"],
        category=QuestionCategory.DATASET,
    )
    with pytest.raises(NeedsInputRaised) as info:
        result.require_output()
    assert info.value.needs_input == result.needs_input


async def test_needs_input_offered_to_the_model_only_when_allowed(target: str) -> None:
    offered: dict[bool, list[str]] = {}

    def script(turn: Turn):
        offered[len(turn.output_tools) > 1] = turn.output_tools
        return final({"title": "t", "hits": 1})

    runtime = build(target, script)
    await runtime.run(make_call(allow_needs_input=False))
    await runtime.run(make_call(allow_needs_input=True))
    assert set(offered) == {False, True}


async def test_needs_input_rejected_when_not_allowed(target: str) -> None:
    runtime = build(target, lambda turn: ask("Which dataset?"))
    with pytest.raises(OutputValidationFailed):
        await runtime.run(make_call(allow_needs_input=False))


async def test_output_validation_failure(target: str) -> None:
    calls: list[int] = []

    def script(turn: Turn):
        calls.append(turn.index)
        return final({"title": ["not", "a", "string"]})  # wrong type and missing field, every time

    with pytest.raises(OutputValidationFailed) as info:
        await build(target, script).run(make_call())
    assert isinstance(info.value, RuntimeFailure)
    assert calls  # the model was consulted


async def test_plain_text_is_not_a_structured_output(target: str) -> None:
    with pytest.raises(OutputValidationFailed):
        await build(target, lambda turn: text("I think the answer is 42")).run(make_call())


async def test_timeout(target: str) -> None:
    async def slow(turn: Turn):
        await asyncio.sleep(5)
        return final({"title": "late", "hits": 0})

    started = time.perf_counter()
    with pytest.raises(AgentTimeout) as info:
        await build(target, slow).run(make_call(timeout_s=0.2))
    assert time.perf_counter() - started < 3
    assert info.value.code == "runtime.timeout"


async def test_cancellation_raised_inside_the_call(target: str) -> None:
    def script(turn: Turn):
        return call_tool("cancelling_tool", reason="user pressed stop")

    with pytest.raises(AgentCancelled) as info:
        await build(target, script).run(make_call(tools=[CANCELLING]))
    assert info.value.code == "runtime.cancelled"


async def test_task_cancellation_propagates(target: str) -> None:
    started = asyncio.Event()

    async def hang(turn: Turn):
        started.set()
        await asyncio.sleep(30)
        return final({"title": "never", "hits": 0})

    task = asyncio.create_task(build(target, hang).run(make_call(timeout_s=60)))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_usage_is_reported(target: str) -> None:
    def script(turn: Turn):
        if not turn.tool_results:
            return call_tool("search_papers", query="usage")
        return final({"title": "u", "hits": 1})

    result = await build(target, script).run(make_call(tools=[SEARCH]))
    usage = result.usage
    assert usage.requests >= 1
    assert usage.input_tokens > 0
    assert usage.output_tokens > 0
    assert usage.cache_read_tokens >= 0 and usage.cache_write_tokens >= 0
    assert usage.cost_usd is None or usage.cost_usd >= 0


async def test_request_budget_is_enforced(target: str) -> None:
    def loop(turn: Turn):
        return call_tool("search_papers", query=f"round {turn.index}")

    with pytest.raises(RuntimeFailure):
        await build(target, loop).run(make_call(tools=[SEARCH], max_requests=3))


async def test_output_language_is_injected(target: str) -> None:
    seen: list[str] = []

    def script(turn: Turn):
        seen.append(turn.instructions)
        return final({"title": "t", "hits": 1})

    await build(target, script).run(make_call(output_language="zh-CN"))
    assert "Summarize the literature." in seen[0]
    assert "Simplified Chinese" in seen[0]


async def test_fallback_to_second_model(target: str) -> None:
    def primary(turn: Turn):
        raise ModelHTTPError(status_code=503, model_name="primary-model", body="overloaded")

    backup_ref = ModelRef(provider="test", model="backup-model")
    runtime = build(
        target, {"primary-model": primary, "backup-model": lambda turn: final({"title": "b", "hits": 2})}
    )
    result = await runtime.run(make_call(fallback_models=[backup_ref]))
    assert result.output == Summary(title="b", hits=2)
    assert result.model == backup_ref


async def test_all_models_failing_is_model_unavailable(target: str) -> None:
    def down(turn: Turn):
        raise ModelHTTPError(status_code=503, model_name=turn.model, body="overloaded")

    runtime = build(target, {"primary-model": down, "backup-model": down})
    with pytest.raises(ModelUnavailable) as info:
        await runtime.run(make_call(fallback_models=[ModelRef(provider="test", model="backup-model")]))
    assert info.value.details.get("transient") is True


async def test_missing_key_is_model_unavailable_and_env_keys_are_ignored(
    target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if target != "pydantic-ai":
        pytest.skip("FakeRuntime resolves no providers")
    # Even with provider keys in the environment, a provider without a configured key is unusable.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-sentinel-must-not-be-used")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-sentinel-must-not-be-used")
    from orange_core.runtime_api import ApiProtocol, ResolvedProvider

    keyless_cloud = ResolvedProvider(id="openai", protocol=ApiProtocol.OPENAI_CHAT, native="openai")
    for resolver in (
        FakeResolver(missing_keys={"openai"}),
        FakeResolver({"openai": keyless_cloud}, allow_any=False),
    ):
        runtime = PydanticAIRuntime(resolver)  # the real model factory
        with pytest.raises(ModelUnavailable) as info:
            await runtime.run(make_call(model=ModelRef(provider="openai", model="gpt-4o")))
        assert "sk-env-sentinel" not in str(info.value.to_dict())
