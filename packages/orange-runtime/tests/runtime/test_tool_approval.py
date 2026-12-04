"""Per-call approval (``ToolSpec.approval``, from the permission policy) and the approval reviewer
(``approvals_reviewer = "auto_review"``) in the foreground chat and in unattended runs."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.runtime_api import (
    ApprovalRequest,
    ApprovalVerdict,
    CallAttribution,
    ModelRef,
    ToolSpec,
)
from orange_runtime.chat import build_chat_agent
from orange_runtime.testing import FakeResolver, Turn, call_tool, function_model, text
from orange_runtime.tools import APPROVAL_DENIED, APPROVAL_UNAVAILABLE, tool_from_spec
from pydantic_ai import DeferredToolRequests, DeferredToolResults, ToolFailed

ATTR = CallAttribution(role="chat", workspace_id="w1")


class Calls:
    def __init__(self) -> None:
        self.verified: list[str] = []

    def verify(self, point_id: str) -> str:
        self.verified.append(point_id)
        return f"queued {point_id}"


def _spec(calls: Calls, *, approval: Any = None, requires_approval: bool = False) -> ToolSpec:
    return ToolSpec(
        name="request_verification",
        description="Queue a point.",
        func=calls.verify,
        side_effects=True,
        requires_approval=requires_approval,
        approval=approval,
    )


def _asks_for_p9(args: dict[str, Any]) -> bool:
    return args.get("point_id") == "P0009"


def _agent(spec: ToolSpec, script: Any, **kwargs: Any) -> Any:
    return build_chat_agent(
        model_ref=ModelRef(provider="test", model="chat-model"),
        resolver=FakeResolver(),
        tools=[spec],
        skill_dirs=[],
        instructions="You are Orange.",
        model_factory=lambda ref, p: function_model(script, model_name=ref.model),
        **kwargs,
    )


def _two_calls(turn: Turn) -> Any:
    done = [r for r in turn.tool_results if r.name == "request_verification"]
    if turn.index == 0:
        return call_tool("request_verification", point_id="P0001")
    if turn.index == 1:
        return call_tool("request_verification", point_id="P0009")
    return text(f"done: {done[-1].content if done else ''}")


async def test_same_tool_runs_for_one_resource_and_is_deferred_for_another() -> None:
    calls = Calls()
    agent = _agent(_spec(calls, approval=_asks_for_p9), _two_calls)
    result = await agent.run("verify both")
    assert calls.verified == ["P0001"]  # P0001 ran directly
    out = result.output
    assert isinstance(out, DeferredToolRequests)
    [pending] = out.approvals
    assert pending.tool_name == "request_verification" and pending.args_as_dict() == {"point_id": "P0009"}

    # the user approves: the deferred call runs on resume
    resumed = await agent.run(
        message_history=result.all_messages(),
        deferred_tool_results=DeferredToolResults(approvals={pending.tool_call_id: True}),
    )
    assert calls.verified == ["P0001", "P0009"]
    assert isinstance(resumed.output, str) and resumed.output.startswith("done")


async def test_rejected_approval_never_runs() -> None:
    calls = Calls()
    agent = _agent(_spec(calls, approval=_asks_for_p9), _two_calls)
    result = await agent.run("verify both")
    [pending] = result.output.approvals
    await agent.run(
        message_history=result.all_messages(),
        deferred_tool_results=DeferredToolResults(approvals={pending.tool_call_id: False}),
    )
    assert calls.verified == ["P0001"]


async def test_unattended_runs_refuse_calls_that_need_approval() -> None:
    calls = Calls()
    tool = tool_from_spec(_spec(calls, approval=_asks_for_p9), ATTR)
    assert await tool.function(point_id="P0001") == "queued P0001"  # type: ignore[call-arg]
    with pytest.raises(ToolFailed) as info:
        await tool.function(point_id="P0009")  # type: ignore[call-arg]
    assert info.value.message == APPROVAL_UNAVAILABLE.format(name="request_verification")
    assert calls.verified == ["P0001"]


async def test_a_failing_predicate_needs_approval() -> None:
    calls = Calls()

    def broken(args: dict[str, Any]) -> bool:
        raise RuntimeError("boom")

    tool = tool_from_spec(_spec(calls, approval=broken), ATTR)
    with pytest.raises(ToolFailed):
        await tool.function(point_id="P0001")  # type: ignore[call-arg]
    assert calls.verified == []


def _one_call(turn: Turn) -> Any:
    if turn.index == 0:
        return call_tool("request_verification", point_id="P0009")
    return text("finished: " + "; ".join(str(r.content) for r in turn.tool_results))


@pytest.mark.parametrize("static", [False, True])
async def test_reviewer_approves(static: bool) -> None:
    calls = Calls()
    seen: list[ApprovalRequest] = []

    async def reviewer(request: ApprovalRequest) -> ApprovalVerdict:
        seen.append(request)
        return ApprovalVerdict(approve=True, reason="The user asked to verify P0009.")

    spec = _spec(calls, requires_approval=True) if static else _spec(calls, approval=_asks_for_p9)
    result = await _agent(spec, _one_call, approval_reviewer=reviewer).run("verify P9")
    assert calls.verified == ["P0009"] and isinstance(result.output, str)
    [request] = seen
    assert request.tool == "request_verification" and request.arguments == {"point_id": "P0009"}
    assert request.tool_call_id and request.attribution.role == "chat"


async def test_reviewer_denies() -> None:
    calls = Calls()

    async def reviewer(request: ApprovalRequest) -> ApprovalVerdict:
        return ApprovalVerdict(approve=False, reason="Nobody asked for this.")

    result = await _agent(_spec(calls, approval=_asks_for_p9), _one_call, approval_reviewer=reviewer).run("hi")
    assert calls.verified == []
    expected = APPROVAL_DENIED.format(name="request_verification", reason="Nobody asked for this.")
    assert isinstance(result.output, str) and expected in result.output


@pytest.mark.parametrize("outcome", ["none", "error"])
async def test_reviewer_failure_falls_back_to_the_user(outcome: str) -> None:
    calls = Calls()

    async def reviewer(request: ApprovalRequest) -> ApprovalVerdict | None:
        if outcome == "error":
            raise TimeoutError("slow")
        return None

    result = await _agent(_spec(calls, approval=_asks_for_p9), _one_call, approval_reviewer=reviewer).run("hi")
    assert calls.verified == []
    assert isinstance(result.output, DeferredToolRequests) and len(result.output.approvals) == 1


async def test_allowed_calls_never_reach_the_reviewer() -> None:
    calls = Calls()
    seen: list[str] = []

    async def reviewer(request: ApprovalRequest) -> ApprovalVerdict:
        seen.append(request.tool)
        return ApprovalVerdict(approve=False, reason="no")

    agent = _agent(_spec(calls, approval=lambda a: False), _one_call, approval_reviewer=reviewer)
    await agent.run("hi")
    assert calls.verified == ["P0009"] and seen == []
