"""MeteredRuntime: pre-checks, ledger writes, catalog pricing, idempotency, concurrency."""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from typing import Any

import pytest
from orange_core.budget import BudgetService, InvalidBudgetAmount, MeteredRuntime, price_result
from orange_core.budget.events import EVENT_CHARGED
from orange_core.budget.metered import INFLIGHT_DIR, attempt_idem, charge_idem, parse_estimate
from orange_core.errors import BudgetExceeded, ReadOnlyWorkspace
from orange_core.events import Actor
from orange_core.models.catalog import ModelCatalog
from orange_core.models.errors import CatalogInvalid
from orange_core.runtime_api import (
    AgentCall,
    AgentResult,
    AgentRuntime,
    CallAttribution,
    ModelRef,
    NeedsInput,
    OutputValidationFailed,
    Usage,
)
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace
from pydantic import BaseModel


class Answer(BaseModel):
    text: str


@pytest.fixture(scope="module")
def catalog() -> ModelCatalog:
    return ModelCatalog.load(overrides=[])


def make_call(
    role: str = "explorer",
    model: str = "anthropic:claude-opus-5-5",
    *,
    job_id: str | None = "J0001",
    point_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    allow_needs_input: bool = False,
) -> AgentCall[Answer]:
    return AgentCall[Answer](
        role=role,
        prompt_ref="explore/cards@1#abcdef12",
        instructions="x" * 400,
        user_prompt="y" * 400,
        output_type=Answer,
        model=ModelRef.parse(model),
        attribution=CallAttribution(
            role=role, job_id=job_id, point_id=point_id, stage="explore", workspace_id="w"
        ),
        metadata=metadata or {},
        allow_needs_input=allow_needs_input,
    )


def charges(ws: Workspace) -> list[Any]:
    return [e for e in ws.events.iter_events(0) if e.type == EVENT_CHARGED]


async def test_is_an_agent_runtime(workspace: Workspace, fake_runtime: FakeRuntime) -> None:
    metered = MeteredRuntime(fake_runtime, workspace)
    assert isinstance(metered, AgentRuntime)
    assert metered.describe() == {"runtime": "fake", "version": "0", "metered": True}
    assert isinstance(metered.budget, BudgetService)


async def test_runtime_reported_cost_is_charged(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    result = await metered.run(make_call(point_id="P0001"))
    assert result.output == Answer(text="hi")
    [ev] = charges(workspace)
    assert ev.actor == Actor.agent("explorer")
    assert ev.subject == "J0001"
    data = ev.data
    assert data["cost_estimated"] is False
    assert data["cost_usd"] == pytest.approx(result.usage.cost_usd)
    assert data["model"] == "anthropic:claude-opus-5-5"
    assert data["requested_model"] is None
    assert data["prompt_ref"] == "explore/cards@1#abcdef12"
    assert data["job_id"] == "J0001" and data["point_id"] == "P0001" and data["stage"] == "explore"
    assert data["input_tokens"] == result.usage.input_tokens == 200
    assert data["trace_id"] == result.trace_id
    assert workspace.state.budget.points["P0001"].cost_usd == pytest.approx(result.usage.cost_usd)


async def test_catalog_price_when_runtime_reports_none(workspace: Workspace, catalog: ModelCatalog) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")})
    metered = MeteredRuntime(rt, workspace, catalog=catalog)
    result = await metered.run(make_call())
    assert result.usage.cost_usd is None  # result returned unchanged
    [ev] = charges(workspace)
    expected = catalog.price_usd(result.model, result.usage)
    assert expected is not None and expected > 0
    assert ev.data["cost_usd"] == pytest.approx(expected)
    assert ev.data["cost_estimated"] is True
    assert workspace.state.budget.project.estimated_usd == pytest.approx(expected)


async def test_unknown_price_is_recorded_as_none(
    workspace: Workspace,
    catalog: ModelCatalog,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")})
    metered = MeteredRuntime(rt, workspace, catalog=catalog)
    with caplog.at_level(logging.WARNING, logger="orange_core.budget.metered"):
        await metered.run(make_call(model="openrouter:acme/secret-model"))
    assert "no price known" in caplog.text  # a warning, not info: budgets cannot see this spend

    # no usable catalog at all (missing / broken snapshot): degrade to unknown prices, never crash
    def broken(**_: Any) -> ModelCatalog:
        raise CatalogInvalid("broken", details={"path": "models.json"})

    monkeypatch.setattr(ModelCatalog, "load", broken)
    no_catalog = MeteredRuntime(rt, workspace)
    assert no_catalog.catalog is None
    await no_catalog.run(make_call())
    evs = charges(workspace)
    assert [e.data["cost_usd"] for e in evs] == [None, None]
    assert [e.data["cost_estimated"] for e in evs] == [False, False]
    assert [e.data["model_pinning"] for e in evs] == ["unknown", None]
    assert workspace.state.budget.project.unknown_cost_calls == 2


async def test_local_models_cost_zero(workspace: Workspace, catalog: ModelCatalog) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")})
    await MeteredRuntime(rt, workspace, catalog=catalog).run(make_call(model="ollama:qwen3:8b"))
    [ev] = charges(workspace)
    assert ev.data["cost_usd"] == 0.0 and ev.data["cost_estimated"] is True


async def test_precheck_blocks_before_the_call(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", 0)
    metered = MeteredRuntime(rt, workspace, svc)
    with pytest.raises(BudgetExceeded) as exc:
        await metered.run(make_call())
    assert exc.value.details["scope"] == "job"
    assert rt.calls == []  # the inner runtime was never called
    assert charges(workspace) == []
    # other jobs are unaffected; point budgets are checked too
    await metered.run(make_call(job_id="J0002"))
    svc.set_limit("point", "P0009", 0)
    with pytest.raises(BudgetExceeded):
        await metered.run(make_call(job_id=None, point_id="P0009"))


async def test_overrun_charged_then_next_call_blocked(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=10.0)  # ~2.0 USD per call
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", 1.0, "USD")
    metered = MeteredRuntime(rt, workspace, svc)
    result = await metered.run(make_call())  # starts under the limit → succeeds and is charged
    assert result.output is not None
    assert svc.status("job", "J0001").spent_usd > 1.0
    with pytest.raises(BudgetExceeded):
        await metered.run(make_call())
    assert len(rt.calls) == 1
    svc.raise_limit("job", "J0001", 10.0, "USD")
    await metered.run(make_call())
    assert len(rt.calls) == 2


async def test_estimate_in_metadata_is_checked(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")})
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", 1.0, "USD")
    metered = MeteredRuntime(rt, workspace, svc)
    with pytest.raises(BudgetExceeded):
        await metered.run(make_call(metadata={"budget_estimate_usd": 2.0}))
    await metered.run(make_call(metadata={"budget_estimate_usd": 0.5}))


async def test_idem_key_names_the_charge(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    await metered.run(make_call(metadata={"idem": "J0001:explore:round-1:gap"}))
    assert [e.idem for e in charges(workspace)] == [
        "budget.charged:J0001:explore:round-1:gap:explorer:anthropic:claude-opus-5-5"
    ]
    assert "attempt" not in charges(workspace)[0].data and "interrupted" not in charges(workspace)[0].data
    await metered.run(make_call(metadata={"idem": "J0001:explore:round-2:gap"}))
    assert len(charges(workspace)) == 2


async def test_a_reexecuted_call_is_charged_again_under_its_own_key(workspace: Workspace) -> None:
    """A durable step that was not recorded runs again on recovery and calls the provider again
    (M0 P0-2: the ledger must match the provider bill), so each execution is charged once."""
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    call = make_call(metadata={"idem": "J0001:explore:round-1:gap"})
    for _ in range(3):
        await metered.run(call)
    key = charge_idem(call)
    assert key is not None
    assert [e.idem for e in charges(workspace)] == [attempt_idem(key, n) for n in range(3)]
    assert [e.data.get("attempt", 0) for e in charges(workspace)] == [0, 1, 2]
    assert not any(e.data.get("interrupted") for e in charges(workspace))
    assert workspace.state.budget.project.calls == 3 == len(rt.calls)
    assert not list((workspace.paths.cache_dir / INFLIGHT_DIR).glob("*.json"))  # markers removed


async def test_an_interrupted_execution_is_charged_with_the_next_one(workspace: Workspace) -> None:
    """The process died during the call (the marker of the execution is left, no charge): the next
    execution of the same call charges it too, estimated from its own usage."""
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    call = make_call(metadata={"idem": "J0001:r1:gap"})
    key = charge_idem(call)
    assert key is not None
    metered._begin(key)  # what a run killed inside ``inner.run`` leaves behind
    metered._begin(key)  # ... twice
    await metered.run(call)
    entries = charges(workspace)
    assert [e.idem for e in entries] == [attempt_idem(key, n) for n in range(3)]
    first, second, done = (e.data for e in entries)
    assert first["interrupted"] and second["interrupted"] and "interrupted" not in done
    assert first["cost_estimated"] and second["cost_estimated"] and not done["cost_estimated"]
    assert first["cost_usd"] == second["cost_usd"] == done["cost_usd"] > 0
    assert first["trace_id"] is None and done["trace_id"]
    assert [first.get("attempt", 0), second["attempt"], done["attempt"]] == [0, 1, 2]
    assert {e.seq for e in entries} == set(range(entries[0].seq, entries[0].seq + 3))  # one commit
    assert len(rt.calls) == 1
    assert workspace.state.budget.project.cost_usd == pytest.approx(3 * done["cost_usd"])
    assert workspace.state.budget.project.estimated_usd == pytest.approx(2 * done["cost_usd"])
    # charged once: a later execution is attempt 3, nothing is interrupted any more
    await metered.run(call)
    assert charges(workspace)[-1].idem == attempt_idem(key, 3)
    assert not charges(workspace)[-1].data.get("interrupted")


async def test_a_call_killed_after_its_charge_is_charged_once_more(workspace: Workspace) -> None:
    """Killed after the charge was committed but before the marker was removed (or before the step
    was recorded): the stale marker is ignored, the re-execution is an ordinary new attempt."""
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    call = make_call(metadata={"idem": "J0001:r1:gap"})
    key = charge_idem(call)
    assert key is not None
    await metered.run(call)
    metered._inflight.mark(key, 0)  # the marker survived the kill
    await metered.run(call)
    assert [e.idem for e in charges(workspace)] == [key, attempt_idem(key, 1)]
    assert not any(e.data.get("interrupted") for e in charges(workspace))


async def test_failed_and_cancelled_executions(workspace: Workspace) -> None:
    """A runtime error is not charged and leaves no marker; an earlier interrupted execution stays
    pending. A cancelled execution (shutdown) keeps its marker: it is charged as interrupted."""
    outcomes: list[Any] = [OutputValidationFailed("bad"), Answer(text="ok")]
    rt = FakeRuntime({"explorer": outcomes}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    call = make_call(metadata={"idem": "J0001:r1:gap"})
    key = charge_idem(call)
    assert key is not None
    metered._begin(key)  # interrupted execution 0
    with pytest.raises(OutputValidationFailed):
        await metered.run(call)  # execution 1 fails: not charged
    assert charges(workspace) == []
    assert metered._inflight.started(key) == 0
    await metered.run(call)  # the failed execution is not counted: this one is attempt 1
    assert [e.data.get("attempt", 0) for e in charges(workspace)] == [0, 1]
    assert charges(workspace)[0].data["interrupted"]
    assert metered._inflight.started(key) is None

    gate = asyncio.Event()

    async def slow(call: AgentCall[Any]) -> Answer:
        await gate.wait()
        return Answer(text="late")

    rt.set_handler("explorer", slow)
    other = make_call(metadata={"idem": "J0001:r2:gap"})
    task = asyncio.create_task(metered.run(other))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    other_key = charge_idem(other)
    assert other_key is not None and metered._inflight.started(other_key) == 0
    gate.set()
    await metered.run(other)
    assert [e.data.get("interrupted", False) for e in charges(workspace)[-2:]] == [True, False]


async def test_unreadable_marker_is_ignored(workspace: Workspace, caplog: pytest.LogCaptureFixture) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    call = make_call(metadata={"idem": "J0001:r1:gap"})
    key = charge_idem(call)
    assert key is not None
    metered._inflight.mark(key, 0)
    marker = next((workspace.paths.cache_dir / INFLIGHT_DIR).glob("*.json"))
    marker.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        await metered.run(call)
    assert [e.idem for e in charges(workspace)] == [key]
    assert "unreadable in-flight marker" in caplog.text


async def test_calls_without_idem_leave_no_marker(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    await metered.run(make_call())
    await metered.run(make_call())
    assert len(charges(workspace)) == 2
    assert not (workspace.paths.cache_dir / INFLIGHT_DIR).exists()


async def test_needs_input_results_are_charged(workspace: Workspace) -> None:
    rt = FakeRuntime(
        {"direction_clarifier": NeedsInput(question="Which dataset?", why="missing")}, usd_per_1k_tokens=1.0
    )
    metered = MeteredRuntime(rt, workspace)
    result = await metered.run(make_call(role="direction_clarifier", allow_needs_input=True))
    assert result.needs_input is not None
    [ev] = charges(workspace)
    assert ev.data["role"] == "direction_clarifier"


async def test_failed_calls_are_not_charged(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": OutputValidationFailed("bad output")})
    metered = MeteredRuntime(rt, workspace)
    with pytest.raises(OutputValidationFailed):
        await metered.run(make_call())
    assert charges(workspace) == []


async def test_fallback_model_is_recorded(workspace: Workspace, catalog: ModelCatalog) -> None:
    class FallbackRuntime:
        def describe(self) -> dict[str, Any]:
            return {"runtime": "fallback"}

        async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
            used = call.fallback_models[0]
            return AgentResult[Answer](
                output=Answer(text="ok"),
                usage=Usage(requests=1, input_tokens=1000, output_tokens=100),
                model=used,
                prompt_ref=call.prompt_ref,
                trace_id="t-fb",
            )

    call = make_call(model="anthropic:claude-opus-5-5")
    call.fallback_models = [ModelRef.parse("deepseek:deepseek-v4-pro")]
    await MeteredRuntime(FallbackRuntime(), workspace, catalog=catalog).run(call)
    [ev] = charges(workspace)
    assert ev.data["model"] == "deepseek:deepseek-v4-pro"
    assert ev.data["requested_model"] == "anthropic:claude-opus-5-5"
    expected = catalog.price_usd("deepseek:deepseek-v4-pro", Usage(input_tokens=1000, output_tokens=100))
    assert ev.data["cost_usd"] == pytest.approx(expected)


async def test_concurrent_tasks_charge_every_call(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": lambda call: Answer(text=call.user_prompt[:3])}, usd_per_1k_tokens=0.01)
    metered = MeteredRuntime(rt, workspace)
    calls = [make_call(job_id=f"J{i % 3:04d}", metadata={"idem": f"k{i}"}) for i in range(24)]
    await asyncio.gather(*(metered.run(c) for c in calls))
    assert len(charges(workspace)) == 24
    st = workspace.state.budget
    assert st.project.calls == 24
    assert sum(t.calls for t in st.jobs.values()) == 24


def test_threads_share_one_metered_runtime(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=0.01)
    metered = MeteredRuntime(rt, workspace)
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(5):
                asyncio.run(metered.run(make_call(metadata={"idem": f"t{n}-{i}"})))
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert workspace.state.budget.project.calls == 20
    seqs = [e.seq for e in charges(workspace)]
    assert seqs == sorted(seqs) and len(set(seqs)) == 20


async def test_runs_inline_inside_a_transaction(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    with workspace.transaction():
        await metered.run(make_call())  # would deadlock if offloaded to another thread
    assert len(charges(workspace)) == 1


def test_price_result_precedence(catalog: ModelCatalog) -> None:
    base = {"model": ModelRef.parse("anthropic:claude-opus-5-5"), "prompt_ref": "p", "trace_id": "t"}
    reported = AgentResult[Answer](usage=Usage(input_tokens=10, cost_usd=0.123), **base)
    assert price_result(reported, catalog) == (0.123, False)
    unreported = AgentResult[Answer](usage=Usage(input_tokens=1_000_000), **base)
    assert price_result(unreported, catalog) == (pytest.approx(4.0), True)
    assert price_result(unreported, None) == (None, False)


# --- regressions (review round 2) ---------------------------------------------------------------------


async def test_default_runtime_prices_qwen_from_the_catalog(workspace: Workspace) -> None:
    """genai-prices has no Qwen prices: the default MeteredRuntime must fall back to the catalog."""
    rt = FakeRuntime({"explorer": Answer(text="hi")})  # reports cost_usd=None
    metered = MeteredRuntime(rt, workspace)  # no catalog passed
    assert metered.catalog is not None
    result = await metered.run(make_call(model="dashscope:qwen-max"))
    [ev] = charges(workspace)
    expected = metered.catalog.price_usd("dashscope:qwen-max", result.usage)
    assert expected is not None and expected > 0
    assert ev.data["cost_usd"] == pytest.approx(expected)
    assert ev.data["cost_estimated"] is True
    assert workspace.state.budget.jobs["J0001"].cost_usd == pytest.approx(expected)


async def test_default_catalog_spend_trips_the_budget(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")})
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", 1e-6, "USD")
    metered = MeteredRuntime(rt, workspace, svc)
    await metered.run(make_call(model="dashscope:qwen-max"))
    with pytest.raises(BudgetExceeded):
        await metered.run(make_call(model="dashscope:qwen-max"))
    assert len(rt.calls) == 1


async def test_default_catalog_binds_app_providers(workspace: Workspace, orange_home: Any) -> None:
    from orange_core.config import AppConfig, ProviderConfig, save_app_config

    save_app_config(
        AppConfig(providers={"my-ds": ProviderConfig(kind="openai-compatible", preset="deepseek")})
    )
    rt = FakeRuntime({"explorer": Answer(text="hi")})
    await MeteredRuntime(rt, workspace).run(make_call(model="my-ds:deepseek-v4-pro"))
    [ev] = charges(workspace)
    assert ev.data["cost_usd"] is not None and ev.data["cost_usd"] > 0
    # an explicit app config re-binds a given catalog
    app = AppConfig(providers={"ds2": ProviderConfig(kind="openai-compatible", preset="deepseek")})
    m2 = MeteredRuntime(rt, workspace, catalog=ModelCatalog.load(overrides=[]), app_config=app)
    assert m2.catalog is not None and m2.catalog.get("ds2", "deepseek-v4-pro") is not None


async def test_charge_idem_never_collides_with_domain_events(workspace: Workspace) -> None:
    from orange_core.events import NewEvent

    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    # a domain event committed first under the step's idem must not swallow the charge …
    workspace.commit(NewEvent(type="test.step_done", actor=Actor.user(), data={}, idem="step-42"))
    await metered.run(make_call(metadata={"idem": "step-42"}))
    assert len(charges(workspace)) == 1
    assert BudgetService(workspace).spent("project").usd > 0
    # … and a charge committed first must not swallow the domain event
    await metered.run(make_call(metadata={"idem": "step-43"}))
    written = workspace.commit(NewEvent(type="test.step_done", actor=Actor.user(), data={}, idem="step-43"))
    assert len(written) == 1
    assert len(charges(workspace)) == 2


async def test_panel_calls_sharing_a_step_idem_are_charged_separately(workspace: Workspace) -> None:
    rt = FakeRuntime({"judge": Answer(text="ok")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    panel = ["anthropic:claude-opus-5-5", "deepseek:deepseek-v4-pro", "zai:glm-5.3"]
    for model in panel:
        await metered.run(make_call(role="judge", model=model, metadata={"idem": "J1:judge:r1"}))
    assert len(charges(workspace)) == 3
    assert len({e.idem for e in charges(workspace)}) == 3
    # the step runs again (it was not recorded): each panel call is a second execution
    for model in panel:
        await metered.run(make_call(role="judge", model=model, metadata={"idem": "J1:judge:r1"}))
    assert len(rt.calls) == 6
    assert [e.data.get("attempt", 0) for e in charges(workspace)] == [0, 0, 0, 1, 1, 1]


async def test_ledger_records_exact_snapshot_ids(
    workspace: Workspace, catalog: ModelCatalog, caplog: pytest.LogCaptureFixture
) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace, catalog=catalog)
    await metered.run(make_call(model="anthropic:claude-sonnet-4-5"))  # alias → snapshot
    await metered.run(make_call(model="anthropic:claude-opus-5-5"))  # undated
    await metered.run(make_call(model="anthropic:claude-opus-4-5-20251101"))  # exact
    with caplog.at_level(logging.WARNING, logger="orange_core.budget.metered"):
        await metered.run(make_call(model="deepseek:deepseek-chat"))  # moving alias, unresolvable
    alias, undated, exact, unpinned = (e.data for e in charges(workspace))
    assert alias["model"] == "anthropic:claude-sonnet-4-5-20250929"
    assert alias["requested_model"] == alias["served_model"] == "anthropic:claude-sonnet-4-5"
    assert alias["model_pinning"] == "resolved"
    assert undated["model"] == "anthropic:claude-opus-5-5"
    assert undated["model_pinning"] == "undated"
    assert undated["model_release_date"] == catalog.get("anthropic", "claude-opus-5-5").release_date  # type: ignore[union-attr]
    assert undated["model_release_date"] is not None
    assert undated["requested_model"] is None and undated["served_model"] is None
    assert exact["model_pinning"] == "exact"
    assert unpinned["model"] == "deepseek:deepseek-chat" and unpinned["model_pinning"] == "unpinned"
    assert "alias without a known snapshot" in caplog.text
    by_model = {r.key for r in BudgetService(workspace).summary("model").rows}
    assert "anthropic:claude-sonnet-4-5-20250929" in by_model
    assert "anthropic:claude-sonnet-4-5" not in by_model


@pytest.mark.parametrize("bad", [math.nan, math.inf, -1.0, "abc", True, [1]])
async def test_bad_estimates_are_rejected_before_the_call(workspace: Workspace, bad: Any) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")})
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", 1.0, "USD")
    with pytest.raises(InvalidBudgetAmount):
        await MeteredRuntime(rt, workspace, svc).run(make_call(metadata={"budget_estimate_usd": bad}))
    assert rt.calls == []


def test_parse_estimate_accepts_numbers() -> None:
    assert parse_estimate(None) == 0.0
    assert parse_estimate(0) == 0.0
    assert parse_estimate("0.5") == 0.5
    assert parse_estimate(2) == 2.0


async def test_read_only_workspace_refuses_before_spending(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    metered = MeteredRuntime(rt, workspace)
    workspace.read_only = True  # what Workspace._enter_read_only does when a newer Orange bumps the schema
    try:
        with pytest.raises(ReadOnlyWorkspace):
            await metered.run(make_call())
    finally:
        workspace.read_only = False
    assert rt.calls == []
    assert charges(workspace) == []


def test_charge_idem_helper() -> None:
    assert charge_idem(make_call()) is None
    assert charge_idem(make_call(metadata={"idem": ""})) is None
    assert charge_idem(make_call(role="writer", model="zai:glm-5.3", metadata={"idem": 7})) == (
        "budget.charged:7:writer:zai:glm-5.3"
    )


# --- provenance: call parameters (plan §5.20) and the LLM-cache flag ----------------------------------


async def test_ledger_records_the_call_parameters(workspace: Workspace) -> None:
    from orange_core.runtime_api import ToolSpec

    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    call = make_call(allow_needs_input=True).model_copy(
        update={
            "temperature": 0.2,
            "max_output_tokens": 900,
            "max_requests": 4,
            "timeout_s": 120.0,
            "output_language": "zh-CN",
            "fallback_models": [ModelRef.parse("zai:glm-5.3")],
            "tools": [
                ToolSpec(name="search", description="s", func=lambda q: q),
                ToolSpec(name="annotate", description="a", func=lambda q: q),
            ],
        }
    )
    await MeteredRuntime(rt, workspace).run(call)
    [ev] = charges(workspace)
    assert ev.data["params"] == {
        "temperature": 0.2,
        "max_output_tokens": 900,
        "max_requests": 4,
        "timeout_s": 120.0,
        "output_language": "zh-CN",
        "fallbacks": ["zai:glm-5.3"],
        "allow_needs_input": True,
        "tools": ["annotate", "search"],
    }
    assert "cached" not in ev.data and "conversation_id" not in ev.data


async def test_default_parameters_leave_out_empty_values(workspace: Workspace) -> None:
    rt = FakeRuntime({"explorer": Answer(text="hi")}, usd_per_1k_tokens=1.0)
    call = make_call()
    await MeteredRuntime(rt, workspace).run(call)
    [ev] = charges(workspace)
    assert ev.data["params"] == {
        "max_requests": call.max_requests,
        "timeout_s": call.timeout_s,
        "output_language": call.output_language,
    }


async def test_a_cached_answer_is_charged_at_zero_cost(workspace: Workspace) -> None:
    class Cached:
        async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
            return AgentResult[Answer](
                output=Answer(text="from cache"),
                usage=Usage(cost_usd=0.0),
                model=call.model,
                prompt_ref=call.prompt_ref,
                trace_id="cache-1",
                cached=True,
            )

        def describe(self) -> dict[str, Any]:
            return {"runtime": "cached"}

    await MeteredRuntime(Cached(), workspace).run(make_call())
    [ev] = charges(workspace)
    assert ev.data["cached"] is True
    assert ev.data["cost_usd"] == 0.0 and ev.data["requests"] == 0


# --- RequestMeter (foreground chat) -----------------------------------------------------------------


def test_request_meter_writes_the_same_ledger_line(workspace: Workspace, catalog: ModelCatalog) -> None:
    from orange_core.budget import RequestMeter

    meter = RequestMeter(
        workspace,
        attribution=CallAttribution(role="orchestrator", workspace_id="w", stage="chat"),
        prompt_ref="orchestrator.chat@1#abcdef12",
        params={"max_requests": 50, "output_language": "en"},
        conversation_id="thread-9",
        catalog=catalog,
    )
    meter.check()
    ref = ModelRef.parse("anthropic:claude-opus-5-5")
    meter.charge(requested=ref, served=ref, usage=Usage(requests=1, input_tokens=1000, output_tokens=100))
    [ev] = charges(workspace)
    assert ev.actor == Actor.agent("orchestrator")
    data = ev.data
    assert (data["role"], data["stage"], data["conversation_id"]) == ("orchestrator", "chat", "thread-9")
    assert data["prompt_ref"] == "orchestrator.chat@1#abcdef12"
    assert data["params"] == {"max_requests": 50, "output_language": "en"}
    assert data["cost_estimated"] is True and data["cost_usd"] > 0  # catalog price
    assert BudgetService(workspace).summary(by="stage").rows[0].key == "chat"


async def test_request_meter_checks_the_project_budget_and_read_only(workspace: Workspace) -> None:
    from orange_core.budget import RequestMeter

    meter = RequestMeter(
        workspace,
        attribution=CallAttribution(role="orchestrator", workspace_id="w", stage="chat"),
        prompt_ref=None,
    )
    BudgetService(workspace).set_limit("project", None, 0.0, "USD", actor=Actor.user())
    with pytest.raises(BudgetExceeded):
        await meter.acheck()
    BudgetService(workspace).set_limit("project", None, None, actor=Actor.user())
    await meter.acheck()
    workspace.read_only = True
    try:
        with pytest.raises(ReadOnlyWorkspace):
            meter.check()
    finally:
        workspace.read_only = False
    ref = ModelRef.parse("x:unknown-model")
    event = await meter.acharge(requested=ref, served=ref, usage=Usage(requests=1))
    assert event.data["cost_usd"] is None and "params" not in event.data


async def test_durable_request_attempts_are_selected_and_charged_atomically(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from orange_core.budget import RequestMeter, request_metering

    original = workspace.events.get_by_idem

    def slow_lookup(idem: str) -> Any:
        time.sleep(0.02)
        return original(idem)

    monkeypatch.setattr(workspace.events, "get_by_idem", slow_lookup)
    attribution = CallAttribution(role="embedder", workspace_id=workspace.id, stage="explore")
    meter = RequestMeter(
        workspace,
        attribution=attribution,
        prompt_ref=None,
        catalog=ModelCatalog({}),
    )
    requested = ModelRef.parse("x:embed")

    async def charge() -> Any:
        with request_metering(attribution, idem="J0001:step"):
            return await meter.acharge(
                requested=requested,
                served=requested,
                usage=Usage(requests=1, input_tokens=10),
                request_id=0,
            )

    await asyncio.gather(*(charge() for _ in range(6)))
    entries = charges(workspace)
    base = "budget.charged:J0001:step:embedder:x:embed:0"
    assert len(entries) == 6
    assert {event.idem for event in entries} == {attempt_idem(base, n) for n in range(6)}
    assert sorted(event.data.get("attempt", 0) for event in entries) == list(range(6))
