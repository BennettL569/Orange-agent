"""``POST /api/workspaces/{ws}/chat`` (AG-UI): real agent on a scripted model, demo mode, auth."""

from __future__ import annotations

import base64
import json
from typing import Any

from orange_core.config import AppConfig
from orange_core.i18n import t
from orange_runtime.testing import CallTools, FakeResolver, Turn, function_model, text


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


def message_text(evs: list[dict[str, Any]]) -> str:
    return "".join(e.get("delta", "") for e in evs if e["type"] == "TEXT_MESSAGE_CONTENT")


async def test_chat_runs_the_orchestrator_with_orange_tools(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        seen["tools"] = sorted(turn.tools)
        seen["instructions"] = turn.instructions
        return text("There are no research points yet.")

    state = jobs_server.state
    state.app_config = AppConfig.model_validate({"models": {"roles": {"orchestrator": "fake:chat-model-1"}}})
    state.extras["chat_resolver"] = FakeResolver()
    state.extras["chat_model_factory"] = lambda ref, provider: function_model(script, model_name=ref.model)

    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat",
        json=run_input("What do we have?"),
        headers={"Accept": "text/event-stream"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    evs = events(r)
    assert evs[0]["type"] == "RUN_STARTED" and evs[-1]["type"] == "RUN_FINISHED"
    assert message_text(evs) == "There are no research points yet."
    assert "You are Orange" in seen["instructions"]
    assert {"list_points", "list_open_questions", "start_exploration"} <= set(seen["tools"])

    # the conversation is server-held in the workspace cache
    store = jobs_server.ows(ws).workspace.paths.sessions / "conversations.sqlite"
    assert store.exists()


async def test_chat_without_a_configured_model_is_a_clean_error(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("hi"))
    assert r.status_code >= 400
    error = r.json()["error"]
    assert error["code"].startswith("models.") or error["code"].startswith("runtime.")
    assert jobs_server.ows(ws).active_chats == 0  # a failed run ends too


async def test_a_chat_run_blocks_maintenance_until_its_response_is_over(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    state = jobs_server.state
    seen: list[int] = []

    def script(turn: Turn) -> Any:
        ow = jobs_server.ows(ws)
        seen.append(ow.active_chats)
        try:
            state.workspaces.maintenance(ws, lambda _root: None)
        except Exception as exc:  # the error code is what the test checks
            seen.append(getattr(exc, "code", type(exc).__name__))
        return text("Done.")

    state.app_config = AppConfig.model_validate({"models": {"roles": {"orchestrator": "fake:chat-model-1"}}})
    state.extras["chat_resolver"] = FakeResolver()
    state.extras["chat_model_factory"] = lambda ref, provider: function_model(script, model_name=ref.model)
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("hi"))
    assert r.status_code == 200, r.text
    assert message_text(events(r)) == "Done."
    assert seen == [1, "workspace.chat_active"]
    assert jobs_server.ows(ws).active_chats == 0
    # with the run over, maintenance goes ahead
    assert state.workspaces.maintenance(ws, lambda _root: "ok") == "ok"

    # during maintenance a chat is refused before it starts
    state.workspaces._maintenance[ws] = jobs_server.ows(ws).root
    try:
        r = await jobs_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("hi"))
    finally:
        state.workspaces._maintenance.pop(ws, None)
    assert r.status_code == 503 and r.json()["error"]["code"] == "workspace.busy"


async def test_a_chat_run_ends_when_its_stream_never_started() -> None:
    """The client went away before the first byte: the run must not stay registered."""
    import pytest
    from orange_server.routes.chat import _EndsChat
    from starlette.responses import StreamingResponse

    ended: list[int] = []

    async def body() -> Any:
        yield b"data: x\n\n"

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(_message: Any) -> None:
        raise OSError("the client went away")

    response = _EndsChat(StreamingResponse(body(), media_type="text/event-stream"), lambda: ended.append(1))
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    with pytest.raises(Exception):  # noqa: B017 - Starlette's ClientDisconnect
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert ended == [1]


async def test_chat_requires_authentication(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat",
        json=run_input("hi"),
        headers={"Authorization": "", "X-Orange-Client": "web"},
    )
    assert r.status_code == 401


async def test_chat_in_demo_mode_explains_itself(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    r = await demo_server.client.post(f"/api/workspaces/{ws}/chat", json=run_input("hello", thread="t-demo"))
    assert r.status_code == 200, r.text
    evs = events(r)
    assert [e["type"] for e in evs][:2] == ["RUN_STARTED", "TEXT_MESSAGE_START"]
    assert evs[-2]["type"] == "TEXT_MESSAGE_END" and evs[-1]["type"] == "RUN_FINISHED"
    assert evs[0]["threadId"] == "t-demo" and evs[0]["runId"] == "run-1"
    assert message_text(evs) == t("chat.demo.reply", "en")


async def test_chat_reads_the_briefing_and_the_conversation_attachments(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    workspace = jobs_server.ows(ws).workspace
    workspace.paths.orange_md.write_text("# Notes\n\nOur lab calls it the Kirchhoff plate.\n", encoding="utf-8")
    draft = base64.b64encode(b"# Draft\n\nThe shell element uses MITC4.\n").decode()
    attached = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat/thread-kb/attachments", json={"name": "draft.md", "content_base64": draft}
    )
    assert attached.status_code == 201, attached.text
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        if turn.index == 0:
            seen["instructions"] = turn.instructions
            return CallTools(calls=[("search_knowledge", {"query": "shell element MITC4"})])
        seen["result"] = turn.result("search_knowledge").content
        return text("It uses MITC4.")

    state = jobs_server.state
    state.app_config = AppConfig.model_validate({"models": {"roles": {"orchestrator": "fake:chat-model-1"}}})
    state.extras["chat_resolver"] = FakeResolver()
    state.extras["chat_model_factory"] = lambda ref, provider: function_model(script, model_name=ref.model)

    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat", json=run_input("Which element?", thread="thread-kb")
    )
    assert r.status_code == 200, r.text
    assert message_text(events(r)) == "It uses MITC4."
    instructions = seen["instructions"]
    assert "You are Orange" in instructions and "Our lab calls it the Kirchhoff plate." in instructions
    assert "<<<ORANGE.md" in instructions and "`draft.md`" in instructions
    result = json.dumps(seen["result"])
    assert "MITC4" in result and "session:draft.md" in result

    # another conversation does not see the attachment
    seen.clear()
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat", json=run_input("Which element?", thread="thread-other")
    )
    assert r.status_code == 200, r.text
    assert "MITC4" not in json.dumps(seen["result"]) and "`draft.md`" not in seen["instructions"]
