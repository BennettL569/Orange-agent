"""The chat agent meters every model request (``orange_runtime.chat.MeteredChatModel``, plan §5.9)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from orange_core.errors import BudgetExceeded
from orange_core.runtime_api import ModelRef, Usage
from orange_runtime.chat import MeteredChatModel, build_chat_agent
from orange_runtime.testing import FakeResolver, Turn, function_model, text
from pydantic_ai import ModelHTTPError
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestParameters


@dataclass
class FakeMeter:
    """Duck-typed ``RequestMeter``: records checks and charges; ``budget`` = checks allowed."""

    budget: int = 100
    checks: int = 0
    charges: list[dict[str, Any]] = field(default_factory=list)
    sync_charges: int = 0

    def check(self) -> None:
        self.checks += 1
        if self.checks > self.budget:
            raise BudgetExceeded("budget used up")

    async def acheck(self) -> None:
        self.check()

    def charge(self, *, requested: ModelRef, served: ModelRef, usage: Usage, **kw: Any) -> None:
        self.sync_charges += 1
        self.charges.append({"requested": requested.ref, "served": served.ref, "usage": usage})

    async def acharge(self, *, requested: ModelRef, served: ModelRef, usage: Usage, **kw: Any) -> None:
        self.charges.append({"requested": requested.ref, "served": served.ref, "usage": usage})


def agent(meter: FakeMeter, scripts: dict[str, Any], fallbacks: tuple[str, ...] = ()) -> Any:
    return build_chat_agent(
        model_ref=ModelRef.parse("p:primary"),
        fallback_models=[ModelRef.parse(f) for f in fallbacks],
        resolver=FakeResolver(),
        tools=[],
        skill_dirs=[],
        instructions="Chat.",
        model_factory=lambda ref, prov: function_model(scripts[ref.ref], model_name=ref.model),
        meter=meter,  # type: ignore[arg-type]
    )


async def test_a_plain_request_is_checked_then_charged_with_its_usage() -> None:
    meter = FakeMeter()
    result = await agent(meter, {"p:primary": lambda t: text("hello", usage=(40, 7))}).run("hi")
    assert result.output == "hello"
    assert meter.checks == 1
    [charge] = meter.charges
    assert charge["served"] == charge["requested"] == "p:primary"
    assert (charge["usage"].requests, charge["usage"].input_tokens, charge["usage"].output_tokens) == (
        1,
        40,
        7,
    )


async def test_a_fallback_answer_is_charged_to_the_fallback_model() -> None:
    def outage(turn: Turn) -> Any:
        raise ModelHTTPError(status_code=503, model_name="primary", body="down")

    meter = FakeMeter()
    chat = agent(
        meter, {"p:primary": outage, "q:backup": lambda t: text("from backup", usage=(5, 2))}, ("q:backup",)
    )
    result = await chat.run("hi")
    assert result.output == "from backup"
    # the failed primary request was checked but not charged (no usage); the fallback answer was
    assert [(c["requested"], c["served"]) for c in meter.charges] == [("p:primary", "q:backup")]


async def test_a_streamed_request_is_charged_when_the_stream_closes() -> None:
    meter = FakeMeter()
    chat = agent(meter, {"p:primary": lambda t: text("one two three")})
    async with chat.run_stream("hi") as stream:
        chunks = [c async for c in stream.stream_text(delta=True)]
    assert "".join(chunks) == "one two three"
    [charge] = meter.charges
    assert charge["usage"].requests == 1 and charge["usage"].output_tokens > 0
    assert meter.sync_charges == 0


async def test_an_abandoned_stream_is_charged_with_what_is_known() -> None:
    meter = FakeMeter()
    ref = ModelRef.parse("p:primary")
    model = MeteredChatModel(
        function_model(lambda t: text("a b c d e f g h")), ref=ref, requested=ref, meter=meter
    )  # type: ignore[arg-type]

    class Stop(Exception):
        pass

    messages: list[Any] = [ModelRequest(parts=[UserPromptPart(content="hi")])]
    with pytest.raises(Stop):
        async with model.request_stream(messages, None, ModelRequestParameters()) as stream:
            async for _event in stream:
                raise Stop  # the consumer gives up after the first event (client disconnect, error)
    # charged at once (no await in that path), with the usage known so far
    assert meter.sync_charges == 1 and len(meter.charges) == 1
    assert meter.charges[0]["usage"].requests == 1


async def test_an_agent_stream_closed_early_is_charged_once() -> None:
    meter = FakeMeter()
    chat = agent(meter, {"p:primary": lambda t: text("a b c d e f g h")})

    class Stop(Exception):
        pass

    with pytest.raises(Stop):
        async with chat.run_stream("hi") as stream:
            async for _chunk in stream.stream_text(delta=True):
                raise Stop
    assert len(meter.charges) == 1


async def test_a_used_up_budget_stops_before_the_request_is_sent() -> None:
    sent: list[int] = []

    def script(turn: Turn) -> Any:
        sent.append(turn.index)
        return text("never")

    meter = FakeMeter(budget=0)
    with pytest.raises(BudgetExceeded):
        await agent(meter, {"p:primary": script}).run("hi")
    assert sent == [] and meter.charges == []
