"""orange_runtime.tools: ToolSpec -> pydantic-ai Tool."""

from __future__ import annotations

import functools
import threading
from typing import Annotated, Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.errors import BudgetExceeded, NotFoundError
from orange_core.jobs import JobCancelled, JobPaused
from orange_core.runtime_api import (
    AgentCancelled,
    CallAttribution,
    NeedsInput,
    NeedsInputRaised,
    RuntimeFailure,
    ToolContext,
    ToolSpec,
)
from orange_runtime.tools import (
    APPROVAL_UNAVAILABLE,
    MAX_TOOL_ERROR_CHARS,
    PASSTHROUGH_ERRORS,
    tool_error_message,
    tool_from_spec,
)
from pydantic import BaseModel, Field
from pydantic_ai import ModelRetry, ToolFailed

ATTR = CallAttribution(role="explorer", point_id="P0003")


class Filters(BaseModel):
    year_from: int | None = None
    venues: list[str] = Field(default_factory=list)


def plain(query: str, limit: int = 5) -> list[str]:
    """Search.

    Args:
        query: What to look for.
        limit: Maximum hits.
    """
    return [query] * limit


async def with_context(
    ctx: ToolContext, filters: Filters, note: Annotated[str, Field(description="A note.")] = ""
) -> dict[str, Any]:
    return {
        "role": ctx.attribution.role,
        "services": ctx.services,
        "filters": filters.model_dump(),
        "note": note,
    }


def positional_only(a: int, /) -> int:
    return a


def raises(kind: str) -> str:
    errors: dict[str, BaseException] = {
        "value": ValueError("bad token=abcdefghijklmnopqrstuvwxyz0123456789 here"),
        "notfound": NotFoundError("paper missing"),
        "budget": BudgetExceeded("budget gone"),
        "paused": JobPaused("paused"),
        "cancelled": JobCancelled("cancelled"),
        "agent_cancelled": AgentCancelled("stop"),
        "needs_input": NeedsInputRaised(NeedsInput(question="q", why="w")),
        "long": RuntimeError("x" * 5000),
    }
    raise errors[kind]


def test_schema_from_annotations_and_docstring() -> None:
    tool = tool_from_spec(ToolSpec(name="search", description="Search the literature.", func=plain), ATTR)
    definition = tool.tool_def
    assert definition.name == "search"
    assert definition.description == "Search the literature."
    schema = definition.parameters_json_schema
    assert schema["required"] == ["query"]
    assert schema["properties"]["query"] == {"description": "What to look for.", "type": "string"}
    assert schema["properties"]["limit"]["default"] == 5
    assert definition.metadata == {"orange_side_effects": False}


async def test_tool_context_is_hidden_and_injected() -> None:
    spec = ToolSpec(
        name="ctx_tool", description="d", func=with_context, services={"ws": 1}, side_effects=True
    )
    tool = tool_from_spec(spec, ATTR)
    schema = tool.tool_def.parameters_json_schema
    assert "ctx" not in schema["properties"]
    assert set(schema["properties"]) == {"filters", "note"}
    assert schema["properties"]["note"]["description"] == "A note."
    assert tool.tool_def.metadata == {"orange_side_effects": True}
    out = await tool.function(filters=Filters(year_from=2020), note="n")  # type: ignore[call-arg]
    assert out == {
        "role": "explorer",
        "services": {"ws": 1},
        "filters": {"year_from": 2020, "venues": []},
        "note": "n",
    }


async def test_sync_tool_result() -> None:
    tool = tool_from_spec(ToolSpec(name="search", description="d", func=plain), ATTR)
    assert await tool.function(query="q", limit=2) == ["q", "q"]  # type: ignore[call-arg]


def test_requires_approval_only_when_honored() -> None:
    spec = ToolSpec(name="delete", description="d", func=plain, requires_approval=True)
    assert tool_from_spec(spec, ATTR).requires_approval is False
    assert tool_from_spec(spec, ATTR, honor_approval=True).requires_approval is True


async def test_approval_gated_tools_are_refused_when_nobody_can_approve() -> None:
    calls: list[str] = []

    def delete(point_id: str) -> str:
        calls.append(point_id)
        return "deleted"

    spec = ToolSpec(name="delete", description="Delete a point.", func=delete, requires_approval=True)
    tool = tool_from_spec(spec, ATTR)
    assert "approval" in (tool.description or "")  # the model is told up front
    with pytest.raises(ToolFailed) as info:
        await tool.function(point_id="P0001")  # type: ignore[call-arg]
    assert info.value.message == APPROVAL_UNAVAILABLE.format(name="delete")
    assert calls == []  # never executed
    honored = tool_from_spec(spec, ATTR, honor_approval=True)
    assert honored.description == "Delete a point."
    assert await honored.function(point_id="P0002") == "deleted"  # type: ignore[call-arg]
    assert calls == ["P0002"]  # (pydantic-ai only gets here after the user approved)
    plain_spec = ToolSpec(name="search", description="d", func=plain)
    assert await tool_from_spec(plain_spec, ATTR).function(query="q", limit=1) == ["q"]  # type: ignore[call-arg]


# --- partials and callable objects ------------------------------------------------------------------


def search_with(service: dict[str, Any], query: str, limit: int = 5) -> list[str]:
    """Search through a bound service.

    Args:
        service: Bound by the caller.
        query: What to look for.
        limit: Maximum hits.
    """
    return [f"{service['name']}:{query}"] * limit


class Finder:
    """A stateful finder (class docstring, not shown to the model)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, query: str, year: int | None = None) -> str:
        """Find one work.

        Args:
            query: Title words.
            year: Publication year.
        """
        self.calls.append(query)
        return f"found {query}"


class AsyncFinder:
    def __init__(self) -> None:
        self.thread: int | None = None

    async def __call__(self, ctx: ToolContext, query: str) -> str:
        self.thread = threading.get_ident()
        return f"{ctx.attribution.role}:{query}"


async def test_partials_bind_services() -> None:
    func = functools.partial(search_with, {"name": "s2"}, limit=2)
    tool = tool_from_spec(ToolSpec(name="search", description="Search.", func=func), ATTR)
    schema = tool.tool_def.parameters_json_schema
    assert set(schema["properties"]) == {"query", "limit"}  # the bound service is gone
    assert schema["properties"]["query"] == {"description": "What to look for.", "type": "string"}
    assert schema["properties"]["limit"]["default"] == 2
    assert "partial" not in (tool.function.__doc__ or "")  # functools.partial's own docstring is not used
    assert await tool.function(query="q") == ["s2:q", "s2:q"]  # type: ignore[call-arg]


async def test_callable_instances() -> None:
    finder = Finder()
    tool = tool_from_spec(ToolSpec(name="find", description="Find a work.", func=finder), ATTR)
    schema = tool.tool_def.parameters_json_schema
    assert schema["properties"]["query"] == {"description": "Title words.", "type": "string"}
    assert schema["required"] == ["query"]
    assert await tool.function(query="gnn") == "found gnn"  # type: ignore[call-arg]
    assert finder.calls == ["gnn"]


async def test_async_callable_instances_get_context_and_run_on_the_loop() -> None:
    finder = AsyncFinder()
    tool = tool_from_spec(ToolSpec(name="find", description="d", func=finder), ATTR)
    assert set(tool.tool_def.parameters_json_schema["properties"]) == {"query"}
    assert await tool.function(query="q") == "explorer:q"  # type: ignore[call-arg]
    assert finder.thread == threading.get_ident()


async def test_partial_of_an_async_function_with_context() -> None:
    func = functools.partial(with_context, note="bound")
    tool = tool_from_spec(ToolSpec(name="ctx", description="d", func=func, services={"s": 1}), ATTR)
    assert set(tool.tool_def.parameters_json_schema["properties"]) == {"filters", "note"}
    out = await tool.function(filters=Filters())  # type: ignore[call-arg]
    assert out["note"] == "bound" and out["services"] == {"s": 1}


def test_max_retries_is_bounded() -> None:
    assert (
        tool_from_spec(ToolSpec(name="t", description="d", func=plain), ATTR, max_retries=4).max_retries == 4
    )


def test_unsupported_signatures_are_rejected() -> None:
    with pytest.raises(RuntimeFailure):
        tool_from_spec(ToolSpec(name="p", description="d", func=positional_only), ATTR)

    def unresolvable(x: DoesNotExist) -> int:  # type: ignore[name-defined]  # noqa: F821
        return 1

    with pytest.raises(RuntimeFailure):
        tool_from_spec(ToolSpec(name="u", description="d", func=unresolvable), ATTR)


async def test_errors_become_redacted_model_retries() -> None:
    tool = tool_from_spec(ToolSpec(name="r", description="d", func=raises), ATTR)
    with pytest.raises(ModelRetry) as info:
        await tool.function(kind="value")  # type: ignore[call-arg]
    message = str(info.value)
    assert "Tool 'r' failed" in message and "ValueError" in message
    assert "abcdefghijklmnopqrstuvwxyz0123456789" not in message
    with pytest.raises(ModelRetry) as info:
        await tool.function(kind="notfound")  # type: ignore[call-arg]
    assert "not_found: paper missing" in str(info.value)
    with pytest.raises(ModelRetry) as info:
        await tool.function(kind="long")  # type: ignore[call-arg]
    assert len(str(info.value)) <= MAX_TOOL_ERROR_CHARS


@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("budget", BudgetExceeded),
        ("paused", JobPaused),
        ("cancelled", JobCancelled),
        ("agent_cancelled", AgentCancelled),
        ("needs_input", NeedsInputRaised),
    ],
)
async def test_control_flow_errors_pass_through(kind: str, error: type[BaseException]) -> None:
    assert issubclass(error, PASSTHROUGH_ERRORS)
    tool = tool_from_spec(ToolSpec(name="r", description="d", func=raises), ATTR)
    with pytest.raises(error):
        await tool.function(kind=kind)  # type: ignore[call-arg]


@given(st.text(max_size=3000), st.integers(min_value=20, max_value=600))
def test_error_message_is_always_bounded(text: str, limit: int) -> None:
    message = tool_error_message("tool", RuntimeError(text), limit=limit)
    assert len(message) <= limit
