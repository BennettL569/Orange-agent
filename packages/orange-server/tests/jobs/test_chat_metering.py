"""Chat turns are charged to the budget ledger (plan §5.9) with prompt / call provenance (§5.20)."""

from __future__ import annotations

import json
from typing import Any

from orange_core.budget import BudgetService, ChargeData
from orange_core.config import AppConfig
from orange_core.events import Actor
from orange_runtime.testing import FakeResolver, Turn, call_tool, function_model, text


def run_input(content: str, thread: str = "thread-1") -> dict[str, Any]:
    return {
        "threadId": thread,
        "runId": "run-1",
        "state": {},
        "messages": [{"id": "u1", "role": "user", "content": content}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }


def events(response: Any) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def charges(server: Any, ws: str) -> list[dict[str, Any]]:
    workspace = server.ows(ws).workspace
    return [e.data for e in workspace.events.read_all() if e.type == "budget.charged"]


def use_script(server: Any, script: Any, model: str = "fake:chat-model-1") -> None:
    state = server.state
    state.app_config = AppConfig.model_validate({"models": {"roles": {"orchestrator": model}}})
    state.extras["chat_resolver"] = FakeResolver()
    state.extras["chat_model_factory"] = lambda ref, provider: function_model(script, model_name=ref.model)


async def test_a_chat_turn_is_charged_with_its_prompt_and_parameters(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        seen["instructions"] = turn.instructions
        return text("Nothing yet.")

    use_script(jobs_server, script)
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat", json=run_input("What do we have?", thread="conv-7")
    )
    assert r.status_code == 200, r.text
    assert events(r)[-1]["type"] == "RUN_FINISHED"
    assert seen["instructions"].startswith("You are Orange")

    [charge] = charges(jobs_server, ws)
    data = ChargeData.model_validate(charge)
    assert data.role == "orchestrator" and data.stage == "chat"
    assert data.prompt_ref is not None and data.prompt_ref.startswith("orchestrator.chat@1#")
    assert data.model == "fake:chat-model-1"
    # AG-UI streams; pydantic-ai's FunctionModel estimates the usage of a streamed response itself
    assert data.requests == 1 and data.input_tokens > 0 and data.output_tokens > 0
    assert data.conversation_id == "conv-7"
    assert data.workspace_id == ws and data.job_id is None and data.point_id is None
    assert data.params is not None
    assert data.params["max_requests"] == 50
    assert data.params["output_language"] == "en"
    assert "list_points" in data.params["tools"]

    summary = BudgetService(jobs_server.ows(ws).workspace).summary(by="stage")
    assert any(row.key == "chat" and row.calls == 1 for row in summary.rows)


async def test_a_chat_charge_records_the_briefing_it_was_given(jobs_server: Any) -> None:
    """Like background calls, chat charges carry the provenance of the briefing added to the prompt
    (``context.briefing``), so the ledger tells which ORANGE.md shaped an answer."""
    ws = await jobs_server.new_workspace()
    orange_md = jobs_server.ows(ws).workspace.paths.orange_md
    use_script(jobs_server, lambda turn: text("Noted."))

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("hi"))
    assert r.status_code == 200, r.text
    assert ChargeData.model_validate(charges(jobs_server, ws)[-1]).context is None  # the template says nothing

    hashes = []
    for note in ("Our lab calls it the Kirchhoff plate.", "We switched to Mindlin plates."):
        orange_md.write_text(f"# Notes\n\n{note}\n", encoding="utf-8")
        r = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("hi"))
        assert r.status_code == 200, r.text
        context = ChargeData.model_validate(charges(jobs_server, ws)[-1]).context
        assert context is not None and context["briefing"]["sources"] == ["ORANGE.md"]
        hashes.append(context["briefing"]["sha256"])
    assert len(set(hashes)) == 2 and all(len(h) == 64 for h in hashes)


async def test_every_model_request_of_a_turn_is_charged(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()

    def script(turn: Turn) -> Any:
        if turn.index == 0:
            return call_tool("list_points")
        return text("There are no points.")

    use_script(jobs_server, script)
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("List the points"))
    assert r.status_code == 200, r.text
    assert events(r)[-1]["type"] == "RUN_FINISHED"
    rows = charges(jobs_server, ws)
    assert len(rows) == 2
    assert all(row["stage"] == "chat" and row["conversation_id"] == "thread-1" for row in rows)
    assert all(row["requests"] == 1 and row["input_tokens"] > 0 for row in rows)


async def test_a_used_up_project_budget_refuses_the_turn_before_any_model_request(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    calls: list[int] = []

    def script(turn: Turn) -> Any:
        calls.append(turn.index)
        return text("should not run")

    use_script(jobs_server, script)
    BudgetService(jobs_server.ows(ws).workspace).set_limit("project", None, 0.0, "USD", actor=Actor.user())
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("hi"))
    assert r.status_code == 402, r.text
    assert r.json()["error"]["code"] == "budget.exceeded"
    assert calls == []
    assert charges(jobs_server, ws) == []


async def test_a_budget_used_up_during_a_turn_ends_it_with_a_budget_error(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    budget = BudgetService(jobs_server.ows(ws).workspace)
    budget.set_limit("project", None, 1.0, "USD", actor=Actor.user())
    calls: list[int] = []

    def script(turn: Turn) -> Any:
        calls.append(turn.index)
        if turn.index == 0:
            # spend elsewhere in the project (e.g. a background job) uses the budget up meanwhile
            budget.record_charge(ChargeData(role="explorer", model="x:y", cost_usd=2.0, requests=1))
            return call_tool("list_points")
        return text("unreachable")

    use_script(jobs_server, script)
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("List the points"))
    assert r.status_code == 200, r.text
    evs = events(r)
    errors = [e for e in evs if e["type"] == "RUN_ERROR"]
    assert errors and errors[0]["code"] == "budget.exceeded"
    assert calls == [0]
    assert [row["stage"] for row in charges(jobs_server, ws) if row.get("role") == "orchestrator"] == ["chat"]


async def test_unknown_fallback_price_refuses_chat_before_any_request(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    state = jobs_server.state
    state.app_config = AppConfig.model_validate({
        "providers": {"relay": {"kind": "openai-compatible", "base_url": "https://relay.invalid/v1"}},
        "models": {"roles": {"orchestrator": "relay:gpt-5.5"}, "fallbacks": {"orchestrator": ["relay:foo-1"]}},
    })
    seen = []
    state.extras["chat_resolver"] = FakeResolver()
    state.extras["chat_model_factory"] = lambda ref, provider: seen.append(ref)
    response = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("hi"))
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "budget.price_unknown"
    assert not seen and not charges(jobs_server, ws)
