"""``/api/workspaces/{ws}/conversations``: list, reopen, rename, delete (routes/conversations.py)."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest
from orange_core.config import AppConfig
from orange_runtime.testing import FakeResolver, Turn, function_model, text


def run_input(content: str, thread: str) -> dict[str, Any]:
    return {
        "threadId": thread,
        "runId": "run-1",
        "protocolVersion": "1.0",
        "state": {},
        "messages": [{"id": "u1", "role": "user", "content": content}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }


def wire_model(jobs_server: Any, reply: str = "Hello.") -> None:
    state = jobs_server.state
    state.app_config = AppConfig.model_validate({"models": {"roles": {"orchestrator": "fake:chat-model-1"}}})
    state.extras["chat_resolver"] = FakeResolver()
    state.extras["chat_model_factory"] = lambda ref, provider: function_model(
        lambda turn: text(reply), model_name=ref.model
    )


async def say(jobs_server: Any, ws: str, content: str, thread: str) -> None:
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat", json=run_input(content, thread), headers={"Accept": "text/event-stream"}
    )
    assert r.status_code == 200, r.text


async def test_list_view_rename_delete(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    wire_model(jobs_server)
    await say(jobs_server, ws, "first question", "a")
    await say(jobs_server, ws, "second question", "b")

    listed = await jobs_server.client.get(f"/api/workspaces/{ws}/conversations")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [i["id"] for i in items] == ["b", "a"]  # newest first
    assert items[1]["title"] == "first question"
    assert items[1]["requests"] > 0 and items[1]["pending"] is False

    view = await jobs_server.client.get(f"/api/workspaces/{ws}/conversations/a")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["id"] == "a"
    assert [m["role"] for m in body["messages"]][:1] == ["user"]
    assert any(m["role"] == "assistant" for m in body["messages"])
    assert body["pending_tool_call_ids"] == [] and body["interrupts"] == []

    renamed = await jobs_server.client.patch(
        f"/api/workspaces/{ws}/conversations/a", json={"title": "My chat"}
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "My chat"
    again = await jobs_server.client.get(f"/api/workspaces/{ws}/conversations/a")
    assert again.json()["title"] == "My chat"

    deleted = await jobs_server.client.delete(f"/api/workspaces/{ws}/conversations/a")
    assert deleted.status_code == 204, deleted.text
    gone = await jobs_server.client.get(f"/api/workspaces/{ws}/conversations/a")
    assert gone.status_code == 404 and gone.json()["error"]["code"] == "chat.conversation_not_found"
    remaining = await jobs_server.client.get(f"/api/workspaces/{ws}/conversations")
    assert [i["id"] for i in remaining.json()["items"]] == ["b"]


async def test_not_found_and_long_id(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    for method, path in [
        ("GET", f"/api/workspaces/{ws}/conversations/nope"),
        ("PATCH", f"/api/workspaces/{ws}/conversations/nope"),
        ("DELETE", f"/api/workspaces/{ws}/conversations/nope"),
        ("GET", f"/api/workspaces/{ws}/conversations/{'x' * 201}"),
        ("DELETE", f"/api/workspaces/{ws}/conversations/{'x' * 201}"),
    ]:
        kwargs = {"json": {"title": "t"}} if method == "PATCH" else {}
        r = await jobs_server.client.request(method, path, **kwargs)
        assert r.status_code == 404, (method, path, r.text)
        assert r.json()["error"]["code"] == "chat.conversation_not_found"


async def test_rename_invalid_title(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    wire_model(jobs_server)
    await say(jobs_server, ws, "hello", "t")
    for title in ["   ", "y" * 201]:
        r = await jobs_server.client.patch(f"/api/workspaces/{ws}/conversations/t", json={"title": title})
        assert r.status_code == 422, r.text
        assert r.json()["error"]["code"] == "chat.title_invalid"


async def test_delete_refused_while_a_run_is_registered(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    wire_model(jobs_server)
    await say(jobs_server, ws, "hello", "busy")
    ow = jobs_server.ows(ws)
    end = jobs_server.state.workspaces.begin_chat(ow, "busy")
    try:
        r = await jobs_server.client.delete(f"/api/workspaces/{ws}/conversations/busy")
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "chat.conversation_active"
    finally:
        end()
    assert ow.active_chat_threads.get("busy", 0) == 0
    ok = await jobs_server.client.delete(f"/api/workspaces/{ws}/conversations/busy")
    assert ok.status_code == 204, ok.text


async def test_delete_removes_attachments(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    wire_model(jobs_server)
    await say(jobs_server, ws, "hello", "kb")
    draft = base64.b64encode(b"# Notes\n\nLocal results.\n").decode()
    attached = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat/kb/attachments", json={"name": "notes.md", "content_base64": draft}
    )
    assert attached.status_code == 201, attached.text
    before = await jobs_server.client.get(f"/api/workspaces/{ws}/chat/kb/attachments")
    assert len(before.json()["items"]) == 1
    deleted = await jobs_server.client.delete(f"/api/workspaces/{ws}/conversations/kb")
    assert deleted.status_code == 204, deleted.text
    after = await jobs_server.client.get(f"/api/workspaces/{ws}/chat/kb/attachments")
    assert after.json()["items"] == []


async def test_mutations_need_the_client_header(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    wire_model(jobs_server)
    await say(jobs_server, ws, "hello", "h")
    no_header = {"X-Orange-Client": ""}
    patch = await jobs_server.client.patch(
        f"/api/workspaces/{ws}/conversations/h", json={"title": "x"}, headers=no_header
    )
    assert patch.status_code == 403 and patch.json()["error"]["code"] == "security.client_header_missing"
    delete = await jobs_server.client.delete(f"/api/workspaces/{ws}/conversations/h", headers=no_header)
    assert delete.status_code == 403 and delete.json()["error"]["code"] == "security.client_header_missing"
    # GET is not a mutation: it works without the header
    listed = await jobs_server.client.get(f"/api/workspaces/{ws}/conversations", headers=no_header)
    assert listed.status_code == 200


async def test_pending_conversation_is_listed_and_reopened(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    questions = [{"header": "Field", "question": "Which?", "options": [{"label": "CS"}, {"label": "Bio"}]}]

    def script(turn: Turn) -> Any:
        from orange_runtime.testing import CallTools

        if turn.tool_results:
            return text("thanks")
        return CallTools(calls=[("ask_user_question", {"questions": questions})])

    state = jobs_server.state
    state.app_config = AppConfig.model_validate({"models": {"roles": {"orchestrator": "fake:chat-model-1"}}})
    state.extras["chat_resolver"] = FakeResolver()
    state.extras["chat_model_factory"] = lambda ref, provider: function_model(script, model_name=ref.model)
    await say(jobs_server, ws, "choose", "ask")

    listed = await jobs_server.client.get(f"/api/workspaces/{ws}/conversations")
    item = next(i for i in listed.json()["items"] if i["id"] == "ask")
    assert item["pending"] is True
    view = await jobs_server.client.get(f"/api/workspaces/{ws}/conversations/ask")
    assert view.json()["pending_tool_call_ids"]


async def test_demo_mode_lists_nothing(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/chat", json=run_input("hello", "demo"), headers={"Accept": "text/event-stream"}
    )
    assert r.status_code == 200, r.text
    listed = await demo_server.client.get(f"/api/workspaces/{ws}/conversations")
    assert listed.status_code == 200 and listed.json()["items"] == []


async def test_reserved_delete_blocks_a_new_chat_run(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    wire_model(jobs_server)
    await say(jobs_server, ws, "hello", "res")
    ow = jobs_server.ows(ws)
    release = jobs_server.state.workspaces.begin_conversation_delete(ow, "res")
    try:
        r = await jobs_server.client.post(
            f"/api/workspaces/{ws}/chat",
            json=run_input("again", "res"),
            headers={"Accept": "text/event-stream"},
        )
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "chat.conversation_deleting"
    finally:
        release()
    assert "res" not in ow.deleting_threads
    ok = await jobs_server.client.post(
        f"/api/workspaces/{ws}/chat", json=run_input("again", "res"), headers={"Accept": "text/event-stream"}
    )
    assert ok.status_code == 200, ok.text


async def test_delete_holds_the_reservation_until_it_finishes(
    jobs_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interleaving: while the store delete is held open, a new run of the thread is refused; after
    the delete releases, it is allowed."""
    import orange_runtime.chat_history as ch
    from orange_server.errors import ConversationDeleting

    ws = await jobs_server.new_workspace()
    wire_model(jobs_server)
    await say(jobs_server, ws, "hello", "race")
    ow = jobs_server.ows(ws)

    started = asyncio.Event()
    release = asyncio.Event()
    original = ch.delete_conversation

    async def slow_delete(*args: Any, **kwargs: Any) -> bool:
        started.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(ch, "delete_conversation", slow_delete)
    task = asyncio.create_task(jobs_server.client.delete(f"/api/workspaces/{ws}/conversations/race"))
    await asyncio.wait_for(started.wait(), timeout=10)
    try:
        with pytest.raises(ConversationDeleting):
            jobs_server.state.workspaces.begin_chat(ow, "race")
        r = await jobs_server.client.post(
            f"/api/workspaces/{ws}/chat",
            json=run_input("again", "race"),
            headers={"Accept": "text/event-stream"},
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "chat.conversation_deleting"
    finally:
        release.set()
    resp = await asyncio.wait_for(task, timeout=10)
    assert resp.status_code == 204, resp.text
    assert "race" not in ow.deleting_threads
    end = jobs_server.state.workspaces.begin_chat(ow, "race")  # allowed again after release
    end()
