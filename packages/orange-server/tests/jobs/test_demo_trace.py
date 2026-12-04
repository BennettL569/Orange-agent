"""Demo-mode knobs of ``runtime_select`` (simulated remote side for the M0 crash drill):
``ORANGE_DEMO_LATENCY_S``, ``ORANGE_DEMO_LITERATURE_LATENCY_S`` and ``ORANGE_DEMO_TRACE``."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

demo = pytest.importorskip("orange_core.explore.demo")

from orange_core.config import AppConfig  # noqa: E402
from orange_core.explore.schemas import DirectionAnalysis  # noqa: E402
from orange_core.workspace import Workspace  # noqa: E402
from orange_server.jobs import runtime_select  # noqa: E402


@pytest.fixture
def clean_traces() -> Iterator[None]:
    yield
    with demo.DemoTrace._shared_lock:
        for trace in demo.DemoTrace._shared.values():
            trace.close()
        demo.DemoTrace._shared.clear()


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def _analyze(services: Any) -> Any:
    call = services.make_call(
        "direction_clarifier",
        "direction_clarifier.analyze",
        {
            v: "Graph networks for bridge crack detection."
            for v in services.prompts.get("direction_clarifier.analyze").variables
        },
        DirectionAnalysis,
        attribution=services.attribution("direction_clarifier", stage="direction", job_id="J0001"),
        metadata={"idem": "J0001:a0:analyze:llm"},
    )
    return await services.runtime.run(call)


async def test_trace_and_latencies_from_the_environment(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_traces: None
) -> None:
    trace_path = tmp_path / "trace dir 轨迹" / "provider.jsonl"
    monkeypatch.setenv(runtime_select.ENV_DEMO_TRACE, str(trace_path))
    monkeypatch.setenv(runtime_select.ENV_DEMO_LATENCY, "0.01")
    monkeypatch.setenv(runtime_select.ENV_DEMO_LITERATURE_LATENCY, "0.01")
    services = runtime_select.build_demo_services(workspace, app_config=AppConfig(), secrets=None)
    # MeteredRuntime -> AgentContextRuntime (briefing, skills) -> DemoProvider -> FakeRuntime
    provider = services.runtime.inner.inner
    assert isinstance(provider, demo.DemoProvider)
    assert provider.latency_s == 0.01 and provider.trace is not None
    result = await _analyze(services)
    await services.literature.search("graph neural networks crack detection")
    lines = _lines(trace_path)
    kinds = {(r["kind"], r["phase"]) for r in lines}
    assert {
        ("llm", "request"),
        ("llm", "response"),
        ("literature", "request"),
        ("literature", "response"),
    } <= kinds
    bill = [r for r in lines if r["kind"] == "llm" and r["phase"] == "request"]
    assert result.trace_id == bill[0]["id"]
    charged = [e for e in workspace.events.iter_events() if e.type == "budget.charged"]
    assert [e.data["trace_id"] for e in charged] == [bill[0]["id"]]
    assert charged[0].data["cost_usd"] == pytest.approx(bill[0]["cost_usd"]) and bill[0]["cost_usd"] > 0
    # a second workspace bundle of the same process writes to the same trace handle
    again = runtime_select.build_demo_services(workspace, app_config=AppConfig(), secrets=None)
    assert again.runtime.inner.trace is provider.trace


def test_without_knobs_the_demo_runtime_is_bare(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, clean_traces: None
) -> None:
    for name in (
        runtime_select.ENV_DEMO_TRACE,
        runtime_select.ENV_DEMO_LATENCY,
        runtime_select.ENV_DEMO_LITERATURE_LATENCY,
    ):
        monkeypatch.delenv(name, raising=False)
    services = runtime_select.build_demo_services(workspace, app_config=AppConfig(), secrets=None)
    assert not isinstance(services.runtime.inner.inner, demo.DemoProvider)


def test_latency_alone_uses_the_provider_and_bad_values_are_ignored(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, clean_traces: None
) -> None:
    monkeypatch.delenv(runtime_select.ENV_DEMO_TRACE, raising=False)
    monkeypatch.setenv(runtime_select.ENV_DEMO_LATENCY, "0.02")
    monkeypatch.setenv(runtime_select.ENV_DEMO_LITERATURE_LATENCY, "not a number")
    services = runtime_select.build_demo_services(workspace, app_config=AppConfig(), secrets=None)
    provider = services.runtime.inner.inner
    assert isinstance(provider, demo.DemoProvider) and provider.trace is None and provider.latency_s == 0.02
