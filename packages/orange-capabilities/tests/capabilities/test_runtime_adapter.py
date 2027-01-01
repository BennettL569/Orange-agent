"""The toolset through orange_runtime's tool adapter: generated JSON schemas, a scripted
``FunctionModel`` run on PydanticAIRuntime, approval refusal in unattended runs and the approval
round trip in the foreground chat agent. (Tests may import orange_runtime / pydantic_ai.)"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from orange_capabilities import ALL_TOOL_NAMES, TOOLS, TOOLS_BY_NAME, ToolServices, approval_summary, toolset
from orange_capabilities.testing import assert_json_safe
from orange_core.events import Actor
from orange_core.runtime_api import AgentCall, CallAttribution, ModelRef
from orange_core.workspace import Workspace
from orange_runtime.chat import build_chat_agent
from orange_runtime.testing import (
    CallTools,
    FakeResolver,
    Turn,
    final,
    function_model,
    function_model_runtime,
    text,
)
from orange_runtime.tools import APPROVAL_UNAVAILABLE, tool_from_spec
from pydantic import BaseModel
from pydantic_ai import DeferredToolRequests, DeferredToolResults

ATTR = CallAttribution(role="chat", workspace_id="ws_test")


class Summary(BaseModel):
    text: str


def schema_of(name: str) -> dict[str, Any]:
    tool = tool_from_spec(TOOLS_BY_NAME[name].spec(None), ATTR)
    return tool.tool_def.parameters_json_schema


def resolve(schema: dict[str, Any], prop: dict[str, Any]) -> dict[str, Any]:
    """The non-null branch of an optional property, with ``$ref`` resolved."""
    for branch in prop.get("anyOf", [prop]):
        if branch.get("type") == "null":
            continue
        ref = branch.get("$ref")
        return schema["$defs"][ref.rsplit("/", 1)[-1]] if ref else branch
    raise AssertionError(prop)


# --- schemas --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(ALL_TOOL_NAMES))
def test_every_tool_gets_a_clean_schema(name: str) -> None:
    info = TOOLS_BY_NAME[name]
    tool = tool_from_spec(info.spec(None), ATTR)
    definition = tool.tool_def
    schema = definition.parameters_json_schema
    assert definition.name == name and definition.description.startswith(info.description)
    assert schema["type"] == "object" and schema.get("additionalProperties") is False
    assert "ctx" not in schema.get("properties", {})  # the ToolContext is injected, never shown
    for pname, prop in schema.get("properties", {}).items():
        assert prop.get("description"), f"{name}.{pname} has no description"
    assert definition.metadata == {"orange_side_effects": info.side_effects}
    assert tool.requires_approval is False  # headless: never deferred (refused instead)
    assert (
        tool_from_spec(info.spec(None), ATTR, honor_approval=True).requires_approval is info.requires_approval
    )


def test_schema_details() -> None:
    assert schema_of("get_point")["required"] == ["point_id"]
    assert schema_of("add_point")["required"] == ["idea"]
    # only the user can answer whether the explorers are told their reasons
    assert "use_my_reasons" not in str(schema_of("start_exploration"))
    assert schema_of("update_point")["required"] == ["point_id", "patch", "expected_revision"]
    assert "required" not in schema_of("verify_reference")
    assert schema_of("budget_summary")["properties"] == {}

    search = schema_of("search_literature")["properties"]
    assert search["limit"]["maximum"] == 20 and search["limit"]["default"] == 10
    assert schema_of("search_knowledge")["properties"]["k"]["maximum"] == 8

    listing = schema_of("list_points")
    status = resolve(listing, listing["properties"]["status"])
    assert "archived" in status["enum"] and "candidate" in status["enum"]
    assert resolve(listing, listing["properties"]["origin"])["enum"] == ["agent", "user"]

    explore = schema_of("start_exploration")
    assert resolve(explore, explore["properties"]["max_rounds"])["maximum"] == 50
    assert resolve(explore, explore["properties"]["depth"])["enum"] == ["quick", "standard", "deep"]
    assert resolve(explore, explore["properties"]["hours"])["exclusiveMinimum"] == 0

    update = schema_of("update_point")
    patch = update["$defs"]["PointPatch"]
    assert patch["additionalProperties"] is False
    assert set(patch["properties"]) == {
        "title",
        "problem",
        "hypothesis",
        "motivation",
        "claimed_delta",
        "method",
        "validation",
        "resources",
        "risks",
        "closest_work",
    }  # no status, scores, verified flags or provenance
    work = update["$defs"]["ClosestWorkInput"]
    assert work["required"] == ["key"] and "verified" not in work["properties"]


# --- a scripted run on PydanticAIRuntime --------------------------------------------------------------------


def make_call(
    services: ToolServices, *, read_only: bool, role: str = "orchestrator", tools: list[Any] | None = None
) -> AgentCall[Summary]:
    return AgentCall[Summary](
        role=role,
        prompt_ref="test.tools@1#00000000",
        instructions="Use the tools.",
        user_prompt="What is going on in this project?",
        output_type=Summary,
        model=ModelRef(provider="test", model="scripted"),
        tools=toolset(services, read_only=read_only) if tools is None else tools,
        attribution=CallAttribution(role=role, workspace_id="ws_test"),
        max_requests=6,
    )


async def test_read_only_toolset_runs_through_the_runtime(
    services: ToolServices, scores: Any, tmp_path: Path
) -> None:
    point = services.points.create_candidate(title="Mesh GNN", problem="p", hypothesis="h", scores=scores(4))
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        if turn.index == 0:
            seen["tools"] = set(turn.tools)
            return CallTools(
                calls=[
                    ("list_points", {"limit": 5}),
                    ("get_point", {"point_id": point.id}),
                    ("get_point", {"point_id": "P9999"}),
                    ("list_open_questions", {}),
                    ("list_venue_profiles", {"kind": "venue", "limit": 3}),
                    ("get_targets", {}),
                    ("get_direction", {}),
                    ("list_jobs", {}),
                    ("budget_summary", {}),
                    ("search_literature", {"query": "graphs", "limit": 500}),
                ]
            )
        seen["results"] = list(turn.tool_results)
        seen["feedback"] = list(turn.retry_feedback)
        return final(Summary(text="done"))

    result = await function_model_runtime(script).run(make_call(services, read_only=True))
    assert result.output == Summary(text="done")
    assert seen["tools"] == ALL_TOOL_NAMES - {
        "add_point",
        "update_point",
        "request_verification",
        "start_exploration",
        "search_knowledge",
        "grep_knowledge",
    }
    ok = {r.name: r.content for r in seen["results"] if r.outcome == "success"}
    assert set(ok) >= {
        "list_points",
        "get_point",
        "list_open_questions",
        "list_venue_profiles",
        "get_targets",
        "get_direction",
        "list_jobs",
        "budget_summary",
    }
    for content in ok.values():
        assert isinstance(content, dict)
        assert_json_safe(content, tmp_path)
    assert ok["list_points"]["items"][0]["id"] == point.id
    assert ok["get_point"]["id"] == point.id
    # a missing point and an out-of-range limit come back to the model as retry prompts
    feedback = " ".join(seen["feedback"]) + " ".join(
        str(r.content) for r in seen["results"] if r.outcome != "success"
    )
    assert "point.not_found" in feedback
    assert "limit" in feedback and "20" in feedback


async def test_approval_tools_are_refused_when_nobody_can_approve(services: ToolServices) -> None:
    point = services.points.add_user_point("Idea")
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        if turn.index == 0:
            return CallTools(
                calls=[
                    (
                        "update_point",
                        {"point_id": point.id, "patch": {"title": "x"}, "expected_revision": point.revision},
                    ),
                    ("start_exploration", {"hours": 1}),
                ]
            )
        seen["results"] = {r.name: r for r in turn.tool_results}
        return final(Summary(text="ok"))

    await function_model_runtime(script).run(make_call(services, read_only=False))
    for name in ("update_point", "start_exploration"):
        assert seen["results"][name].outcome == "failed"
        assert seen["results"][name].content == APPROVAL_UNAVAILABLE.format(name=name)
    assert services.points.get(point.id).title == point.title
    assert services.start_job.calls == []  # type: ignore[union-attr]


async def test_roles_cannot_call_tools_outside_their_toolset(services: ToolServices) -> None:
    """Regression: ROLE_TOOLSETS was documentation only. A host that hands the full toolset to a
    read-only role (no restrict_to_role) still cannot make it run a tool outside the role's set."""
    point = services.points.add_user_point("Idea")
    count = len(services.points.list())
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        if turn.index == 0:
            seen["tools"] = set(turn.tools)
            return CallTools(
                calls=[
                    ("get_point", {"point_id": point.id}),
                    ("list_points", {}),
                    ("add_point", {"idea": "smuggled in"}),
                ]
            )
        seen["results"] = {r.name: r for r in turn.tool_results}
        seen["feedback"] = " ".join(turn.retry_feedback) + " ".join(str(r.content) for r in turn.tool_results)
        return final(Summary(text="ok"))

    call = make_call(services, read_only=False, role="judge.panel", tools=toolset(services))
    await function_model_runtime(script).run(call)
    assert {"list_points", "add_point"} <= seen["tools"]  # offered (unfiltered host) ...
    assert seen["results"]["get_point"].outcome == "success"  # ... in the judge's set: runs
    assert seen["results"]["get_point"].content["id"] == point.id
    assert seen["feedback"].count("capability.not_permitted") == 2  # ... outside it: refused
    assert len(services.points.list()) == count  # add_point never ran


# --- the foreground chat agent ------------------------------------------------------------------------------


async def test_chat_agent_defers_approval_tools_and_runs_them_once_approved(
    services: ToolServices, ws: Workspace
) -> None:
    point = services.points.add_user_point("Idea", method="old")
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        if turn.index == 0:
            seen["tools"] = set(turn.tools)
            return CallTools(
                calls=[
                    ("add_point", {"idea": "A second idea from the user"}),
                    (
                        "update_point",
                        {
                            "point_id": point.id,
                            "patch": {"method": "new method"},
                            "expected_revision": point.revision,
                        },
                    ),
                ]
            )
        seen.setdefault("later", []).append({r.name: r for r in turn.tool_results})
        return text("done")

    agent = build_chat_agent(
        model_ref=ModelRef(provider="test", model="chat"),
        resolver=FakeResolver(),
        tools=toolset(services),
        skill_dirs=[],
        instructions="You are Orange.",
        model_factory=lambda ref, provider: function_model(script, model_name=ref.model),
    )
    first = await agent.run("Add my idea and fix the method of the first one.")
    assert set(TOOLS_BY_NAME) - {"search_knowledge", "grep_knowledge"} <= seen["tools"]
    assert isinstance(first.output, DeferredToolRequests)
    pending = first.output.approvals
    assert [call.tool_name for call in pending] == ["update_point"]
    assert services.points.get(point.id).method == "old"  # nothing happens before the approval
    assert len(services.points.all()) == 2  # add_point needs no approval and already ran

    second = await agent.run(
        message_history=first.all_messages(),
        deferred_tool_results=DeferredToolResults(approvals={pending[0].tool_call_id: True}),
    )
    assert second.output == "done"
    updated = services.points.get(point.id)
    assert updated.method == "new method"
    edit = [e for e in ws.events.iter_events(0) if e.type == "point.updated"][-1]
    assert edit.actor == Actor.user("chat")
    result = seen["later"][-1]["update_point"]
    assert result.outcome == "success" and result.content["changed"] == ["method"]


async def test_exploration_approval_text_matches_the_executed_call(
    services: ToolServices, ws: Workspace
) -> None:
    """Regression: the approval dialog read "default" for ``true`` arguments that ran as 1. Booleans are
    now refused before anything is deferred, and the dialog (raw or validated arguments) shows exactly
    the values the approved call runs with."""
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        if turn.index == 0:
            return CallTools(
                calls=[("start_exploration", {"hours": True, "budget": True, "max_rounds": True})]
            )
        if turn.index == 1:
            seen["retry"] = " ".join(turn.retry_feedback) + " ".join(
                str(r.content) for r in turn.tool_results
            )
            return CallTools(
                calls=[
                    (
                        "start_exploration",
                        {"hours": "2", "budget": 12.345, "max_rounds": "3", "depth": "deep"},
                    )
                ]
            )
        return text("started")

    agent = build_chat_agent(
        model_ref=ModelRef(provider="test", model="chat"),
        resolver=FakeResolver(),
        tools=toolset(services),
        skill_dirs=[],
        instructions="You are Orange.",
        model_factory=lambda ref, provider: function_model(script, model_name=ref.model),
    )
    first = await agent.run("Explore for two hours.")
    assert "true / false" in seen["retry"]  # the boolean call never reached the approval step
    assert isinstance(first.output, DeferredToolRequests)
    (call,) = first.output.approvals
    raw = call.args_as_dict()
    validated = first.output.validated_args[call.tool_call_id]
    expected = (
        "Start an exploration window: 2 hours, budget 12.35 CNY, up to 3 rounds, verification depth: deep"
    )
    assert approval_summary("start_exploration", raw, "en", config=ws.config) == expected
    assert approval_summary("start_exploration", validated, "en", config=ws.config) == expected
    assert services.start_job.calls == []  # type: ignore[union-attr]

    await agent.run(
        message_history=first.all_messages(),
        deferred_tool_results=DeferredToolResults(approvals={call.tool_call_id: True}),
    )
    assert services.start_job.calls == [  # type: ignore[union-attr]
        ("explore", {"hours": 2.0, "budget": 12.35, "max_rounds": 3, "depth": "deep"})  # whole cents
    ]


def test_tool_catalog_order_is_stable() -> None:
    assert [t.name for t in TOOLS][:5] == [
        "list_points",
        "get_point",
        "add_point",
        "update_point",
        "request_verification",
    ]
