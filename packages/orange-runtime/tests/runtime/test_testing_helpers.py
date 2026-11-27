"""orange_runtime.testing: the scripted-model helpers themselves."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.runtime_api import (
    AgentCall,
    ApiProtocol,
    CallAttribution,
    ModelRef,
    ModelUnavailable,
    ResolvedProvider,
    RuntimeFailure,
)
from orange_runtime.testing import (
    CallTools,
    FakeResolver,
    Turn,
    call_tool,
    final,
    function_model,
    function_model_runtime,
    is_agent_runtime,
    scripted_fake_runtime,
    text,
)
from pydantic import BaseModel
from pydantic_ai import Agent


class Out(BaseModel):
    value: str


def make_call(**overrides: Any) -> AgentCall[Any]:
    data: dict[str, Any] = {
        "role": "r",
        "prompt_ref": "p@1#0",
        "instructions": "i",
        "user_prompt": "the prompt",
        "output_type": Out,
        "model": ModelRef(provider="test", model="m"),
        "attribution": CallAttribution(role="r"),
    }
    data.update(overrides)
    return AgentCall[Out](**data)


def test_fake_resolver() -> None:
    known = ResolvedProvider(id="ds", protocol=ApiProtocol.OPENAI_CHAT, native="deepseek", api_key="k-123456")
    resolver = FakeResolver({"ds": known}, missing_keys={"nokey"})
    assert resolver.resolve("ds") is known
    anything = resolver.resolve("whatever")
    assert anything.id == "whatever" and anything.api_key is None and anything.base_url
    with pytest.raises(ModelUnavailable):
        resolver.resolve("nokey")
    strict = FakeResolver(allow_any=False)
    with pytest.raises(ModelUnavailable):
        strict.resolve("whatever")
    assert resolver.calls == ["ds", "whatever", "nokey"]


async def test_turn_view() -> None:
    turns: list[Turn] = []

    def script(turn: Turn) -> Any:
        turns.append(turn)
        if turn.index == 0:
            return call_tool("upper", word="abc")
        return final({"value": turn.result("upper").content})

    from orange_core.runtime_api import ToolSpec

    result = await function_model_runtime(script).run(
        make_call(tools=[ToolSpec(name="upper", description="Upper-case.", func=_upper)])
    )
    assert result.output == Out(value="ABC")
    first, second = turns
    assert (first.index, second.index) == (0, 1)
    assert first.user_prompt == second.user_prompt == "the prompt"
    assert first.tools == ["upper"] and first.output_tools == ["final_result"]
    assert first.tool_results == [] and second.result("upper").outcome == "success"
    with pytest.raises(KeyError):
        second.result("other")
    assert first.model == "m"


async def test_mapping_without_a_handler_is_model_unavailable() -> None:
    runtime = function_model_runtime({"other": lambda t: final({"value": "x"})})
    with pytest.raises(ModelUnavailable):
        await runtime.run(make_call())


async def test_mapping_by_full_ref() -> None:
    runtime = function_model_runtime({"test:m": lambda t: final({"value": "by ref"})})
    assert (await runtime.run(make_call())).output == Out(value="by ref")


async def test_bad_handler_reply_is_a_runtime_failure() -> None:
    with pytest.raises(RuntimeFailure):
        await function_model_runtime(lambda t: "not a reply").run(make_call())


async def test_function_model_streams_text_and_tool_calls() -> None:
    def script(turn: Turn) -> Any:
        if not turn.tool_results:
            return CallTools(calls=[("upper", {"word": "x"}), ("upper", {"word": "y"})])
        return text("all done now")

    agent = Agent(function_model(script), tools=[_upper])
    async with agent.run_stream("go") as run:
        chunks = [c async for c in run.stream_text(delta=True)]
    assert "".join(chunks) == "all done now"


async def test_scripted_fake_runtime_unknown_tool_and_text() -> None:
    seen: list[Any] = []

    def script(turn: Turn) -> Any:
        if turn.index == 0:
            return call_tool("nope")
        seen.extend(turn.tool_results)
        return final({"value": "ok"})

    runtime = scripted_fake_runtime(script)
    assert is_agent_runtime(runtime)
    assert (await runtime.run(make_call())).output == Out(value="ok")
    assert seen[0].outcome == "retried" and "Unknown tool" in seen[0].content


def _upper(word: str) -> str:
    return word.upper()
