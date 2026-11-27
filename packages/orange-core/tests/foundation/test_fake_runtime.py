from __future__ import annotations

import pytest
from orange_core.runtime_api import (
    AgentCall,
    AgentRuntime,
    CallAttribution,
    ModelRef,
    NeedsInput,
    NeedsInputRaised,
    OutputValidationFailed,
    RuntimeFailure,
)
from orange_core.testing import FakeRuntime, FakeRuntimeError
from pydantic import BaseModel


class Card(BaseModel):
    title: str
    score: int = 0


class Other(BaseModel):
    title: str
    score: int = 0
    extra: str = "x"


def make_call(
    role="explorer", *, output_type=Card, allow_needs_input=False, user_prompt="Find gaps in GNNs"
) -> AgentCall:
    return AgentCall(
        role=role,
        prompt_ref="explore.gap@1#deadbeef",
        instructions="You are an explorer." * 4,
        user_prompt=user_prompt,
        output_type=output_type,
        model=ModelRef.parse("fake:model-1"),
        allow_needs_input=allow_needs_input,
        attribution=CallAttribution(role=role),
    )


async def test_constant_callable_and_queue_handlers():
    rt = FakeRuntime(
        {
            "explorer": Card(title="const"),
            "critic": lambda call: Card(title=call.user_prompt.upper()),
            "judge": [Card(title="first", score=1), {"title": "second", "score": 2}],
        }
    )
    assert isinstance(rt, AgentRuntime)
    r1 = await rt.run(make_call("explorer"))
    assert r1.output == Card(title="const")
    r2 = await rt.run(make_call("critic", user_prompt="abc"))
    assert r2.output.title == "ABC"
    assert (await rt.run(make_call("judge"))).output.score == 1
    assert (await rt.run(make_call("judge"))).output == Card(title="second", score=2)
    with pytest.raises(FakeRuntimeError, match="no more scripted outputs"):
        await rt.run(make_call("judge"))
    assert [c.role for c in rt.calls] == ["explorer", "critic", "judge", "judge", "judge"]
    assert len(rt.calls_for("judge")) == 3


async def test_usage_model_and_trace_are_deterministic():
    rt = FakeRuntime({"explorer": Card(title="t")})
    call = make_call()
    res = await rt.run(call)
    assert res.model == call.model
    assert res.prompt_ref == call.prompt_ref
    assert res.usage.requests == 1
    assert res.usage.input_tokens == len(call.instructions + call.user_prompt) // 4
    assert res.usage.output_tokens == len(Card(title="t").model_dump_json()) // 4
    assert res.usage.cost_usd is None
    assert res.trace_id == "trace_fake_0001"
    assert rt.describe() == {"runtime": "fake", "version": "0"}
    priced = FakeRuntime({"explorer": Card(title="t")}, usd_per_1k_tokens=2.0)
    res2 = await priced.run(call)
    assert res2.usage.cost_usd == pytest.approx(
        (res2.usage.input_tokens + res2.usage.output_tokens) / 1000 * 2.0
    )


async def test_async_handler_and_exceptions():
    async def handler(call):
        return Card(title="async")

    rt = FakeRuntime(
        {"a": handler, "boom": RuntimeFailure("provider down"), "seq": [ValueError("x"), Card(title="ok")]}
    )
    assert (await rt.run(make_call("a"))).output.title == "async"
    with pytest.raises(RuntimeFailure):
        await rt.run(make_call("boom"))
    with pytest.raises(ValueError):
        await rt.run(make_call("seq"))
    assert (await rt.run(make_call("seq"))).output.title == "ok"


async def test_needs_input():
    q = NeedsInput(question="Which dataset?", why="two candidates")
    rt = FakeRuntime({"clarifier": q})
    res = await rt.run(make_call("clarifier", allow_needs_input=True))
    assert res.output is None and res.needs_input == q
    with pytest.raises(NeedsInputRaised):
        res.require_output()
    with pytest.raises(OutputValidationFailed, match="does not allow"):
        await rt.run(make_call("clarifier", allow_needs_input=False))


async def test_output_coercion_and_validation():
    rt = FakeRuntime({"x": Other(title="converted", score=3), "bad": {"score": "not-int"}, "weird": 42})
    res = await rt.run(make_call("x"))
    assert isinstance(res.output, Card) and res.output.title == "converted"
    with pytest.raises(OutputValidationFailed):
        await rt.run(make_call("bad"))
    with pytest.raises(FakeRuntimeError, match="produced int"):
        await rt.run(make_call("weird"))


async def test_missing_role_and_default():
    rt = FakeRuntime({"explorer": Card(title="t")})
    with pytest.raises(FakeRuntimeError, match=r"no handler for role 'judge'.*explorer"):
        await rt.run(make_call("judge"))
    rt2 = FakeRuntime(default=lambda call: Card(title=call.role))
    assert (await rt2.run(make_call("anything"))).output.title == "anything"
    rt2.set_handler("anything", [Card(title="queued")])
    assert (await rt2.run(make_call("anything"))).output.title == "queued"
    assert not issubclass(FakeRuntimeError, RuntimeFailure)


async def test_fake_runtime_fixture(fake_runtime):
    fake_runtime.set_handler("explorer", Card(title="from fixture"))
    assert (await fake_runtime.run(make_call())).output.title == "from fixture"


def test_workspace_fixture(workspace, orange_home):
    assert workspace.root.name == "ws"
    assert workspace.name == "Test workspace"
    assert workspace.state.workspace.initialized
    assert not (workspace.root / ".git").exists()
    assert (orange_home / "workspaces.json").exists()


def test_secret_store_fixture(secret_store):
    secret_store.set("k", "value-abcdef")
    assert secret_store.get("k") == "value-abcdef"
