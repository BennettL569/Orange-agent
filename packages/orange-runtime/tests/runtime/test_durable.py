"""orange_runtime.durable: JSON-safe step payloads for DBOS jobs."""

from __future__ import annotations

import json
from typing import Any

import pytest
from orange_core.jobs import InMemoryJobContext
from orange_core.runtime_api import (
    AgentCall,
    AgentResult,
    CallAttribution,
    ModelRef,
    ModelUnavailable,
    NeedsInput,
    QuestionCategory,
    Usage,
)
from orange_runtime.durable import (
    PAYLOAD_VERSION,
    dump_agent_result,
    error_payload,
    load_agent_result,
    run_call_durably,
    run_call_step,
)
from orange_runtime.testing import ask, final, function_model_runtime
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, computed_field


class Card(BaseModel):
    title: str
    tags: list[str] = []


class Edge(BaseModel):
    """A field whose name is a Python keyword: validation and serialization use the alias."""

    from_: str = Field(alias="from")
    to: str


class Strict(BaseModel):
    """``extra="forbid"`` plus a computed field (which a plain dump would include)."""

    model_config = ConfigDict(extra="forbid")
    a: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def double(self) -> int:
        return self.a * 2


class Split(BaseModel):
    """Distinct validation / serialization aliases, nested in a forbid-extra model."""

    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)
    score: float = Field(validation_alias=AliasChoices("Score", "points"), serialization_alias="SCORE")
    edges: list[Edge] = []
    strict: Strict | None = None


def make_call(**overrides: Any) -> AgentCall[Any]:
    data: dict[str, Any] = {
        "role": "explorer",
        "prompt_ref": "p@1#00000000",
        "instructions": "i",
        "user_prompt": "u",
        "output_type": Card,
        "model": ModelRef(provider="test", model="m"),
        "attribution": CallAttribution(role="explorer", job_id="job_1"),
    }
    data.update(overrides)
    return AgentCall[Card](**data)


def test_round_trip_with_output() -> None:
    result = AgentResult[Card](
        output=Card(title="t", tags=["a"]),
        usage=Usage(requests=2, input_tokens=10, output_tokens=3, cost_usd=0.001),
        model=ModelRef(provider="p", model="m"),
        prompt_ref="p@1#abc",
        trace_id="trc_x",
        duration_s=1.5,
    )
    payload = dump_agent_result(result)
    assert json.loads(json.dumps(payload)) == payload
    assert payload["v"] == PAYLOAD_VERSION
    assert payload["output_type"].endswith("Card")
    again = load_agent_result(payload, Card)
    assert again == result
    assert isinstance(again.output, Card)


@pytest.mark.parametrize(
    ("output_type", "model_output"),
    [
        (Edge, {"from": "a", "to": "b"}),
        (Strict, {"a": 2}),
        (Split, {"points": 0.5, "edges": [{"from": "x", "to": "y"}], "strict": {"a": 3}}),
    ],
    ids=["alias", "computed-forbid", "split-aliases-nested"],
)
async def test_round_trip_of_valid_output_types(
    output_type: type[BaseModel], model_output: dict[str, Any]
) -> None:
    """Every output pydantic-ai accepts must survive a durable step (DBOS replays the payload)."""
    output = output_type.model_validate(model_output)
    result = AgentResult[output_type](  # type: ignore[valid-type]
        output=output, model=ModelRef(provider="p", model="m"), prompt_ref="x", trace_id="trc_1"
    )
    payload = json.loads(json.dumps(dump_agent_result(result)))
    assert load_agent_result(payload, output_type).output == output
    # ... and through the job helper, with the runtime validating what the model sent.
    call = AgentCall[output_type](  # type: ignore[valid-type]
        role="explorer",
        prompt_ref="p@1#00000000",
        instructions="i",
        user_prompt="u",
        output_type=output_type,
        model=ModelRef(provider="test", model="m"),
        attribution=CallAttribution(role="explorer", job_id="job_1"),
    )
    runtime = function_model_runtime(lambda t: final(model_output))
    again = await run_call_durably(InMemoryJobContext(), "step", runtime, call)
    assert again.output == output


def test_round_trip_with_needs_input() -> None:
    needs = NeedsInput(question="q", why="w", options=["a"], category=QuestionCategory.METRIC)
    result = AgentResult[Card](
        needs_input=needs, model=ModelRef(provider="p", model="m"), prompt_ref="r", trace_id="t"
    )
    again = load_agent_result(json.loads(json.dumps(dump_agent_result(result))), Card)
    assert again.output is None and again.needs_input == needs


def test_payloads_are_revalidated() -> None:
    payload = dump_agent_result(
        AgentResult[Card](
            output=Card(title="t"), model=ModelRef(provider="p", model="m"), prompt_ref="r", trace_id="t"
        )
    )
    payload["output"] = {"tags": "not-a-list"}
    with pytest.raises(ValueError):
        load_agent_result(payload, Card)
    payload["v"] = 99
    with pytest.raises(ValueError):
        load_agent_result(payload, Card)


async def test_run_call_durably_records_one_step() -> None:
    ctx = InMemoryJobContext()
    runtime = function_model_runtime(lambda t: final({"title": "from step"}))
    result = await run_call_durably(ctx, "explore.round1.cards", runtime, make_call())
    assert ctx.steps == ["explore.round1.cards"]
    assert result.output == Card(title="from step")
    assert isinstance(await run_call_step(runtime, make_call()), dict)


async def test_run_call_durably_keeps_needs_input() -> None:
    runtime = function_model_runtime(lambda t: ask("Which venue?"))
    result = await run_call_durably(InMemoryJobContext(), "s", runtime, make_call(allow_needs_input=True))
    assert result.needs_input is not None and result.needs_input.question == "Which venue?"


def test_error_payload() -> None:
    error = ModelUnavailable(
        "provider deepseek failed with key sk-abcdefghijklmnopqrstuvwxyz",
        details={
            "trace_id": "trc_01JDQ7Z8K3M4N5P6Q7R8S9T0VW",
            "usage": Usage(requests=1),
            "models": ("a", "b"),
            "obj": object(),
        },
    )
    payload = error_payload(error)
    assert json.loads(json.dumps(payload)) == payload
    assert payload["code"] == "runtime.model_unavailable" and payload["type"] == "ModelUnavailable"
    assert "abcdefghijklmnopqrstuvwxyz" not in payload["message"]
    assert payload["details"]["trace_id"] == "trc_01JDQ7Z8K3M4N5P6Q7R8S9T0VW"
    assert payload["details"]["usage"]["requests"] == 1
    assert payload["details"]["models"] == ["a", "b"]
    generic = error_payload(KeyError("password=hunter2"))
    assert generic["code"] == "runtime.failure" and "hunter2" not in generic["message"]
