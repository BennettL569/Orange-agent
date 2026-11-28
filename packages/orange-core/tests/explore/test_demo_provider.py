"""DEMO mode's simulated remote side for the M0 crash drill: ``DemoProvider`` (latency, bill on
receipt, trace ids) and ``DemoTrace``, plus the latency / trace of the demo literature."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from orange_core.budget import MeteredRuntime
from orange_core.budget.events import EVENT_CHARGED
from orange_core.explore.demo import DemoProvider, DemoTrace, build_demo_runtime, demo_literature
from orange_core.explore.schemas import DirectionAnalysis
from orange_core.runtime_api import AgentCall, CallAttribution, ModelRef
from orange_core.testing import FakeRuntime, FakeRuntimeError
from orange_core.workspace import Workspace


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _call(idem: str = "J0001:a0:analyze:llm") -> AgentCall[Any]:
    instructions = "<direction>\nGraph networks for bridge crack detection.\n</direction>\n"
    return AgentCall[DirectionAnalysis](
        role="direction_clarifier",
        prompt_ref="direction_clarifier.analyze@1#abc",
        instructions=instructions,
        user_prompt="",
        output_type=DirectionAnalysis,
        model=ModelRef.parse("demo:claude-demo-1"),
        attribution=CallAttribution(role="direction_clarifier", job_id="J0001", stage="direction"),
        metadata={"idem": idem},
    )


@pytest.fixture
def trace(tmp_path: Path) -> Any:
    t = DemoTrace(tmp_path / "trace.jsonl")
    yield t
    t.close()


async def test_provider_bills_on_receipt_and_answers_after_the_latency(trace: DemoTrace) -> None:
    provider = DemoProvider(build_demo_runtime(), latency_s=0.05, trace=trace)
    task = asyncio.create_task(provider.run(_call()))
    await asyncio.sleep(0.02)
    lines = _lines(trace.path)
    assert [(r["kind"], r["phase"]) for r in lines] == [("llm", "request")]  # billed, still in flight
    request = lines[0]
    assert request["prompt"] == "direction_clarifier.analyze"
    assert request["job_id"] == "J0001" and request["idem"] == "J0001:a0:analyze:llm"
    assert request["cost_usd"] > 0 and request["input_tokens"] > 0 and request["output_tokens"] > 0
    result = await task
    lines = _lines(trace.path)
    assert [r["phase"] for r in lines] == ["request", "response"]
    assert result.trace_id == request["id"] == lines[1]["id"]
    assert result.usage.cost_usd == pytest.approx(request["cost_usd"])
    assert provider.describe()["demo_latency_s"] == 0.05


async def test_a_cancelled_call_leaves_its_bill(trace: DemoTrace) -> None:
    """What a ``kill -9`` during the latency leaves: a billed request without a response."""
    provider = DemoProvider(build_demo_runtime(), latency_s=5.0, trace=trace)
    task = asyncio.create_task(provider.run(_call()))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [r["phase"] for r in _lines(trace.path)] == ["request"]


async def test_errors_are_traced_and_not_billed(trace: DemoTrace) -> None:
    provider = DemoProvider(FakeRuntime(), trace=trace)  # no handler for the role
    with pytest.raises(FakeRuntimeError):
        await provider.run(_call())
    (line,) = _lines(trace.path)
    assert line["phase"] == "error" and "cost_usd" not in line


async def test_without_a_trace_the_result_is_unchanged() -> None:
    provider = DemoProvider(build_demo_runtime())
    result = await provider.run(_call())
    assert result.trace_id.startswith("trace_fake_")
    assert provider.describe()["demo_trace"] is False


async def test_ledger_entries_point_to_bill_lines(workspace: Workspace, trace: DemoTrace) -> None:
    metered = MeteredRuntime(DemoProvider(build_demo_runtime(), trace=trace), workspace)
    await metered.run(_call("J0001:a0:one"))
    await metered.run(_call("J0001:a0:two"))
    charged = [e for e in workspace.events.iter_events() if e.type == EVENT_CHARGED]
    bill = [r for r in _lines(trace.path) if r["phase"] == "request"]
    assert [e.data["trace_id"] for e in charged] == [r["id"] for r in bill]
    assert sum(e.data["cost_usd"] for e in charged) == pytest.approx(sum(r["cost_usd"] for r in bill))


def test_shared_trace_is_one_writer_per_path(tmp_path: Path) -> None:
    path = tmp_path / "shared" / "trace.jsonl"
    a = DemoTrace.shared(path)
    try:
        assert DemoTrace.shared(tmp_path / "shared" / "." / "trace.jsonl") is a
        first, second = a.new_id("llm"), a.new_id("llm")
        assert first != second and first.startswith("llm-")
        a.record(kind="llm", phase="request", id=first)
        assert _lines(path)[0]["pid"] > 0
    finally:
        a.close()
    assert DemoTrace.shared(path) is not a  # a closed writer is replaced
    DemoTrace.shared(path).close()


async def test_demo_literature_latency_and_trace(trace: DemoTrace) -> None:
    svc = demo_literature(latency_s=0.03, trace=trace)
    res = await svc.search("retrieval augmented generation benchmark")
    assert res.works
    lines = _lines(trace.path)
    requests = [r for r in lines if r["phase"] == "request"]
    responses = {r["id"]: r for r in lines if r["phase"] == "response"}
    assert requests and all(r["kind"] == "literature" for r in lines)
    assert {r["id"] for r in requests} == set(responses)
    for r in requests:
        assert responses[r["id"]]["t"] - r["t"] >= 0.025  # the latency sits between the two
        assert "query" not in r  # only the source name, no query text
