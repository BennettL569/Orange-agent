"""Requests that a budget would not see: missing token counts, failed calls, a fallback halfway."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from orange_core.budget import MeteredRuntime
from orange_core.config import AppConfig, ModelPrice, ProviderConfig
from orange_core.errors import BudgetExceeded
from orange_core.runtime_api import (
    AgentCall,
    AgentTimeout,
    CallAttribution,
    ModelRef,
    ModelUnavailable,
    OutputValidationFailed,
    ResolvedProvider,
    ToolSpec,
    Usage,
)
from orange_runtime.limits import ProviderLimiterRegistry
from orange_runtime.runtime import OUTPUT_TOOL, PydanticAIRuntime
from orange_runtime.testing import FakeResolver
from orange_runtime.usage import estimate_tokens, request_usage, request_usage_from_json, text_usage
from pydantic import BaseModel
from pydantic_ai import ModelHTTPError, ModelInvalidResponseError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.usage import RequestUsage


class Answer(BaseModel):
    text: str


GOOD = {"text": "x" * 300}


class Scripted(Model):
    """Answers with the next ``(arguments, usage)``, raises the next exception, or waits forever."""

    def __init__(self, name: str, script: list[Any]) -> None:
        super().__init__()
        self._name, self.script, self.requests = name, script, 0
        self.started = asyncio.Event()

    @property
    def model_name(self) -> str:
        return self._name

    @property
    def system(self) -> str:
        return "scripted"

    async def request(self, *args: Any, **kwargs: Any) -> ModelResponse:
        self.requests += 1
        self.started.set()
        step = self.script[min(self.requests, len(self.script)) - 1]
        if step is None:
            await asyncio.Event().wait()
        if isinstance(step, Exception):
            raise step
        tool, arguments, usage = step
        return ModelResponse(
            parts=[ToolCallPart(tool, arguments)], usage=RequestUsage(input_tokens=usage[0], output_tokens=usage[1]),
            model_name=self._name,
        )


def runtime(scripts: dict[str, list[Any]], **kwargs: Any) -> PydanticAIRuntime:
    return PydanticAIRuntime(
        FakeResolver(), model_factory=lambda ref, _: Scripted(ref.model, scripts[ref.ref]), **kwargs
    )


def call(*fallbacks: str, **extra: Any) -> AgentCall[Answer]:
    return AgentCall[Answer](
        role="explorer", prompt_ref="test@1", instructions="Say it. " * 30, user_prompt="研究" * 50,
        output_type=Answer, model=ModelRef.parse("relay:dear"),
        fallback_models=[ModelRef.parse(ref) for ref in fallbacks],
        attribution=CallAttribution(role="explorer"), **extra,
    )


def metered(inner: PydanticAIRuntime, workspace: Any, limit: float = 1000) -> MeteredRuntime:
    workspace.config.budget.project_limit = limit
    prices = {"dear": ModelPrice(input=1000, output=1000), "cheap": ModelPrice(input=1, output=1)}
    app = AppConfig(providers={"relay": ProviderConfig(
        kind="openai-compatible", base_url="https://relay.invalid/v1", model_prices=prices,
    )})
    return MeteredRuntime(inner, workspace, app_config=app)


def ledger(workspace: Any) -> list[dict[str, Any]]:
    return [e.data for e in workspace.events.iter_events(0) if e.type == "budget.charged"]


def test_estimates_lean_high_for_both_scripts() -> None:
    assert estimate_tokens(["hello world, this is text"]) == 9
    assert estimate_tokens(["研究方向", "abc"]) == 5
    assert estimate_tokens([]) == 0


def test_only_the_missing_side_is_estimated() -> None:
    messages: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("a" * 300)])]
    answer = ModelResponse(parts=[TextPart("b" * 30)])

    def usage(reported: RequestUsage | None, response: ModelResponse = answer) -> Usage:
        return request_usage(reported, messages=messages, params=None, response=response)

    assert usage(RequestUsage(input_tokens=7, output_tokens=2)) == Usage(requests=1, input_tokens=7, output_tokens=2)
    assert usage(None) == Usage(requests=1, input_tokens=100, output_tokens=10, estimated=True)
    assert usage(RequestUsage()) == usage(None)
    assert usage(RequestUsage(input_tokens=7)) == Usage(requests=1, input_tokens=7, output_tokens=10, estimated=True)
    assert usage(RequestUsage(input_tokens=7), ModelResponse(parts=[])) == Usage(requests=1, input_tokens=7)


async def test_a_relay_without_token_counts_still_reaches_the_budget(workspace: Any) -> None:
    rt = metered(runtime({"relay:dear": [(OUTPUT_TOOL, GOOD, (0, 0))]}), workspace, limit=1)
    result = await rt.run(call())
    assert result.usage.estimated and result.usage.input_tokens > 150 and result.usage.output_tokens >= 100
    [entry] = ledger(workspace)
    assert entry["usage_estimated"] and entry["cost_estimated"] and entry["cost_usd"] > 0.25
    with pytest.raises(BudgetExceeded):
        await rt.run(call())


@pytest.mark.parametrize("idem", [None, "J1:step"])
async def test_an_answer_that_never_fits_is_charged(workspace: Any, idem: str | None) -> None:
    rt = metered(runtime({"relay:dear": [(OUTPUT_TOOL, {"bad": 1}, (100, 10))]}), workspace, limit=2)
    request = call(metadata={"idem": idem} if idem else {})
    with pytest.raises(OutputValidationFailed):
        await rt.run(request)
    [entry] = ledger(workspace)
    assert entry["failed"] and entry["requests"] == 3 and entry["cost_usd"] == pytest.approx(0.33)
    assert entry["model"] == "relay:dear" and "usage_by_model" not in entry
    with pytest.raises(BudgetExceeded):  # 0.33 USD is above the limit of 2 CNY
        await rt.run(request)
    assert not list(workspace.paths.budget_inflight.glob("*.json"))


async def test_a_retry_after_a_failure_is_a_second_attempt(workspace: Any) -> None:
    script = [*[(OUTPUT_TOOL, {"bad": 1}, (100, 10))] * 3, (OUTPUT_TOOL, GOOD, (100, 10))]
    model = Scripted("dear", script)
    rt = metered(PydanticAIRuntime(FakeResolver(), model_factory=lambda *_: model), workspace)
    request = call(metadata={"idem": "J1:step"})
    with pytest.raises(OutputValidationFailed):
        await rt.run(request)
    await rt.run(request)
    assert [(e.get("failed", False), e.get("attempt", 0)) for e in ledger(workspace)] == [(True, 0), (False, 1)]


async def test_each_model_of_a_chain_has_its_own_price(workspace: Any) -> None:
    down = ModelHTTPError(status_code=503, model_name="dear", body="down")
    scripts = {
        "relay:dear": [("look", {}, (1000, 0)), down],
        "relay:cheap": [(OUTPUT_TOOL, GOOD, (1000, 1000))],
    }
    rt = metered(runtime(scripts), workspace)
    result = await rt.run(call(
        "relay:cheap", tools=[ToolSpec(name="look", description="Look.", func=lambda: "seen")]
    ))
    assert result.model.ref == "relay:cheap" and set(result.usage_by_model) == {"relay:dear", "relay:cheap"}
    [entry] = ledger(workspace)
    dear, cheap = entry["usage_by_model"]["relay:dear"], entry["usage_by_model"]["relay:cheap"]
    assert dear["input_tokens"] == 1000 and cheap["output_tokens"] == 1000
    assert entry["cost_usd"] == pytest.approx((1000 + dear["output_tokens"]) * 1e-3 + 2000 * 1e-6)


async def test_a_timeout_and_an_unreadable_answer_count_what_was_sent(workspace: Any) -> None:
    rt = metered(runtime({"relay:dear": [None]}), workspace)
    with pytest.raises(AgentTimeout):
        await rt.run(call(timeout_s=0.05))
    broken = ModelInvalidResponseError(model_name="dear", message="no choices")
    with pytest.raises(ModelUnavailable):
        await metered(runtime({"relay:dear": [broken]}), workspace).run(call())
    first, second = ledger(workspace)
    assert first["failed"] and first["usage_estimated"] and first["input_tokens"] > 150
    assert second["input_tokens"] == first["input_tokens"] and second["output_tokens"] == 0


async def test_requests_that_were_refused_or_never_sent_are_free(workspace: Any) -> None:
    refused = ModelHTTPError(status_code=503, model_name="dear", body="down")
    with pytest.raises(ModelUnavailable):
        await metered(runtime({"relay:dear": [refused]}), workspace).run(call())

    class OneAtATime(FakeResolver):
        def resolve(self, provider_id: str) -> ResolvedProvider:
            return super().resolve(provider_id).model_copy(update={"max_concurrent": 1})

    model = Scripted("dear", [None])
    rt = PydanticAIRuntime(OneAtATime(), model_factory=lambda *_: model, limiters=ProviderLimiterRegistry())
    running = asyncio.create_task(rt.run(call()))
    await model.started.wait()
    with pytest.raises(AgentTimeout) as waiting:
        await rt.run(call(timeout_s=0.05))
    running.cancel()
    assert model.requests == 1 and "usage" not in waiting.value.details
    assert ledger(workspace) == []


async def test_an_error_of_a_nested_call_is_not_charged_twice() -> None:
    def nested() -> str:
        raise OutputValidationFailed("inner", details={"usage": Usage(input_tokens=9_999).model_dump()})

    rt = runtime({"relay:dear": [("nested", {}, (100, 10))]})
    with pytest.raises(OutputValidationFailed) as error:
        await rt.run(call(tools=[ToolSpec(name="nested", description="Nested.", func=nested)]))
    assert error.value.details["usage"]["input_tokens"] == 300  # three requests of this call


@pytest.mark.parametrize(
    ("raw", "tokens"),
    [
        ({"total_tokens": 19}, 19),
        ({"input_tokens": None, "prompt_tokens": 40}, 40),
        ({"input_tokens": "bad", "total_tokens": 22}, 22),
        ({"input_tokens": True, "prompt_tokens": 23}, 23),
    ],
)
def test_json_usage_accepts_valid_non_boolean_token_counts(raw: dict[str, Any], tokens: int) -> None:
    usage = request_usage_from_json(raw)
    assert usage is not None and usage.input_tokens == tokens


@pytest.mark.parametrize("cost", [True, False, float("nan"), float("inf"), "1.0"])
def test_json_usage_rejects_malformed_cost_and_estimates_bad_counts(cost: Any) -> None:
    usage = request_usage_from_json({"prompt_tokens": "bad", "cost": cost})
    assert usage is not None and usage.input_tokens == 0 and usage.cost is None
    estimated = text_usage(usage, ["paid text"])
    assert estimated.estimated and estimated.input_tokens == estimate_tokens(["paid text"])
    assert estimated.cost_usd is None
