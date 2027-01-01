"""Listing, reopening, renaming and deleting chat conversations (orange_runtime.chat_history).

Runs a real chat agent on a scripted ``FunctionModel`` through ``dispatch_agui`` with a
``SqliteConversationStore`` (no network, no LLM), then checks the history helpers against what the
live AG-UI stream produced.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.cache_location import has_chats
from orange_core.runtime_api import ModelRef, ToolContext, ToolSpec
from orange_core.secrets import register_secret_value
from orange_runtime.agui import dispatch_agui
from orange_runtime.chat_history import (
    ConversationSummary,
    conversation_view,
    delete_conversation,
    list_conversations,
    rename_conversation,
)
from orange_runtime.conversations import SqliteConversationStore
from orange_runtime.errors import ConversationConflictError, ConversationNotFound, ConversationTitleInvalid
from orange_runtime.testing import CallTools, FakeResolver, Turn, call_tool, function_model, text
from pydantic_ai import ToolFailed
from pydantic_ai.conversation_store import ConversationConflict, ConversationRecord
from pydantic_ai.messages import UserPromptPart
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.testclient import TestClient

QUESTIONS = [
    {
        "header": "Field",
        "question": "Which field?",
        "options": [{"label": "CS"}, {"label": "Mechanics"}],
        "multi_select": False,
    }
]
SECRET = "sk-proj-abcdefghijklmnop"


def note_tool(ctx: ToolContext, text: str) -> str:
    return f"note:{text}"


def secret_tool(ctx: ToolContext) -> str:
    return json.dumps({"api_key": SECRET, "ok": True})


def delete_point(point_id: str) -> str:
    return f"deleted {point_id}"


TOOLS = [
    ToolSpec(name="note", description="Write a note.", func=note_tool),
    ToolSpec(name="secret_json", description="Return a secret.", func=secret_tool),
    ToolSpec(
        name="delete_point",
        description="Delete a point.",
        func=delete_point,
        requires_approval=True,
        side_effects=True,
    ),
]


def last_prompt(messages: list[Any]) -> str:
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                return part.content
    return ""


def make_agent(script: Any) -> Any:
    from orange_runtime.chat import build_chat_agent

    return build_chat_agent(
        model_ref=ModelRef(provider="test", model="chat-model"),
        resolver=FakeResolver(),
        tools=TOOLS,
        skill_dirs=[],
        instructions="You are Orange.",
        output_language="en",
        model_factory=lambda ref, p: function_model(script, model_name=ref.model),
    )


def client_for(agent: Any, store: SqliteConversationStore) -> TestClient:
    async def endpoint(request: Request) -> Response:
        return await dispatch_agui(request, agent, conversation_store=store)

    return TestClient(Starlette(routes=[Route("/chat", endpoint, methods=["POST"])]))


def body(*messages: dict[str, Any], thread: str, **extra: Any) -> dict[str, Any]:
    data = {
        "threadId": thread,
        "runId": "run-1",
        "protocolVersion": "1.0",
        "state": {},
        "messages": list(messages),
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    data.update(extra)
    return data


def user(content: str, mid: str = "u1") -> dict[str, Any]:
    return {"id": mid, "role": "user", "content": content}


def events(response: Any) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def note_script(turn: Turn) -> Any:
    if not turn.tool_results:
        return call_tool("note", text=last_prompt(turn.messages))
    return text(f"done:{turn.tool_results[0].content}")


@pytest.fixture
def store(tmp_path: Path) -> SqliteConversationStore:
    return SqliteConversationStore(tmp_path / "sessions" / "conversations.sqlite")


async def test_two_turns_listed_newest_first_with_derived_titles(store: SqliteConversationStore) -> None:
    client = client_for(make_agent(note_script), store)
    assert client.post("/chat", json=body(user("first question"), thread="a")).status_code == 200
    assert client.post("/chat", json=body(user("second question"), thread="b")).status_code == 200
    listed = await list_conversations(store)
    assert [s.id for s in listed] == ["b", "a"]  # newest first
    assert all(isinstance(s, ConversationSummary) for s in listed)
    by_id = {s.id: s for s in listed}
    assert by_id["a"].title == "first question"
    assert by_id["b"].title == "second question"
    assert by_id["a"].requests > 0 and not by_id["a"].pending


async def test_the_core_finds_the_chats_of_this_store(store: SqliteConversationStore, tmp_path: Path) -> None:
    """``orange cache`` and ``orange doctor`` name cache folders with chats; the core reads the table for that."""
    assert not has_chats(tmp_path)
    await list_conversations(store)
    assert not has_chats(tmp_path)  # an empty database
    client = client_for(make_agent(note_script), store)
    assert client.post("/chat", json=body(user("a question"), thread="a")).status_code == 200
    assert has_chats(tmp_path)
    await delete_conversation(store, "a")
    assert not has_chats(tmp_path)


async def test_view_has_user_assistant_tool_messages_with_args_and_results(
    store: SqliteConversationStore,
) -> None:
    client = client_for(make_agent(note_script), store)
    client.post("/chat", json=body(user("hello"), thread="v"))
    view = await conversation_view(store, "v")
    assert view is not None
    roles = [m["role"] for m in view.messages]
    assert roles[0] == "user" and "assistant" in roles and "tool" in roles
    assert "system" not in roles and "developer" not in roles
    call = next(c for m in view.messages if m["role"] == "assistant" for c in m.get("toolCalls") or [])
    assert call["function"]["name"] == "note"
    assert json.loads(call["function"]["arguments"]) == {"text": "hello"}
    tool = next(m for m in view.messages if m["role"] == "tool")
    assert tool["content"] == "note:hello"
    assert tool["toolCallId"] == call["id"]


async def test_round_trip_continues_linearly_without_branching(store: SqliteConversationStore) -> None:
    seen: list[list[Any]] = []

    def script(turn: Turn) -> Any:
        seen.append(list(turn.messages))
        return note_script(turn)

    client = client_for(make_agent(script), store)
    client.post("/chat", json=body(user("turn one"), thread="rt"))
    view = await conversation_view(store, "rt")
    assert view is not None
    loaded = view.messages
    # a new turn sent with the loaded messages plus one new user message
    response = client.post("/chat", json=body(*loaded, user("turn two", mid="u2"), thread="rt"))
    assert response.status_code == 200
    record = await store.read_record("rt")
    assert record is not None
    history = await store.read_history(record.head_id)
    prompts = [
        p.content
        for m in history
        for p in getattr(m.message, "parts", [])
        if isinstance(p, UserPromptPart) and isinstance(p.content, str)
    ]
    assert prompts == ["turn one", "turn two"]  # linear, each turn once, no branch
    assert record.branches == []
    # the model saw the earlier turn exactly once on the continuing run
    final_turn_prompts = [
        p.content
        for m in seen[-1]
        for p in getattr(m, "parts", [])
        if isinstance(p, UserPromptPart) and isinstance(p.content, str)
    ]
    assert final_turn_prompts == ["turn one", "turn two"]


async def test_ask_user_reload_and_resume(store: SqliteConversationStore) -> None:
    def script(turn: Turn) -> Any:
        if turn.tool_results:
            return text(f"answer was {json.dumps(turn.tool_results[0].content)}")
        return CallTools(calls=[("ask_user_question", {"questions": QUESTIONS})])

    client = client_for(make_agent(script), store)
    first = events(client.post("/chat", json=body(user("choose"), thread="ask")))
    call_id = first[-1]["outcome"]["pendingToolCallIds"][0]
    view = await conversation_view(store, "ask")
    assert view is not None
    assert view.pending_tool_call_ids == [call_id]
    assert view.interrupts == []
    listed = await list_conversations(store)
    assert next(s for s in listed if s.id == "ask").pending
    # answer with a tool message on top of the loaded messages
    answer = {"id": "t1", "role": "tool", "toolCallId": call_id, "content": json.dumps({"Field": ["CS"]})}
    response = client.post("/chat", json=body(*view.messages, answer, thread="ask"))
    assert response.status_code == 200
    said = "".join(e.get("delta", "") for e in events(response) if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert said == 'answer was {"Field": ["CS"]}'
    after = await conversation_view(store, "ask")
    assert after is not None and after.pending_tool_call_ids == []


async def test_approval_reload_matches_live_interrupt_and_resumes(store: SqliteConversationStore) -> None:
    def script(turn: Turn) -> Any:
        if not turn.tool_results:
            return call_tool("delete_point", point_id="P0001")
        return text("done")

    client = client_for(make_agent(script), store)
    first = events(client.post("/chat", json=body(user("delete it"), thread="ap")))
    live = first[-1]["outcome"]["interrupts"][0]
    view = await conversation_view(store, "ap")
    assert view is not None
    assert len(view.interrupts) == 1
    restored = view.interrupts[0]
    assert restored["id"] == live["id"] == f"int-{live['toolCallId']}"
    assert restored["message"] == live["message"]
    assert restored["responseSchema"] == live["responseSchema"]
    resume = [{"interruptId": live["id"], "status": "resolved", "payload": {"approved": True}}]
    response = client.post("/chat", json=body(*view.messages, thread="ap", resume=resume))
    assert response.status_code == 200
    assert events(response)[-1]["type"] == "RUN_FINISHED"
    after = await conversation_view(store, "ap")
    assert after is not None and after.interrupts == []


async def test_secret_is_masked_in_view_and_live_result(store: SqliteConversationStore) -> None:
    def script(turn: Turn) -> Any:
        if not turn.tool_results:
            return call_tool("secret_json")
        return text("ok")

    client = client_for(make_agent(script), store)
    response = client.post("/chat", json=body(user("show secret"), thread="sec"))
    live_result = next(e for e in events(response) if e["type"] == "TOOL_CALL_RESULT")
    assert SECRET not in live_result["content"]
    assert json.loads(live_result["content"])["api_key"] != SECRET  # still valid JSON
    view = await conversation_view(store, "sec")
    assert view is not None
    tool = next(m for m in view.messages if m["role"] == "tool")
    assert SECRET not in tool["content"]
    parsed = json.loads(tool["content"])  # valid JSON survives redaction
    assert parsed["ok"] is True and parsed["api_key"] != SECRET
    assert SECRET not in json.dumps(view.messages)


async def test_rename_keeps_title_across_turns_and_delete_removes(store: SqliteConversationStore) -> None:
    client = client_for(make_agent(note_script), store)
    client.post("/chat", json=body(user("hello"), thread="r"))
    summary = await rename_conversation(store, "r", "  My research chat  ")
    assert summary.title == "My research chat"
    client.post("/chat", json=body(user("again", mid="u2"), thread="r"))
    view = await conversation_view(store, "r")
    assert view is not None and view.title == "My research chat"
    assert await delete_conversation(store, "r") is True
    assert await conversation_view(store, "r") is None
    assert await delete_conversation(store, "r") is False


async def test_rename_validation_and_not_found(store: SqliteConversationStore) -> None:
    with pytest.raises(ConversationTitleInvalid):
        await rename_conversation(store, "x", "   ")
    with pytest.raises(ConversationTitleInvalid):
        await rename_conversation(store, "x", "y" * 201)
    with pytest.raises(ConversationNotFound):
        await rename_conversation(store, "missing", "title")


async def test_rename_retries_a_revision_conflict(store: SqliteConversationStore) -> None:
    client = client_for(make_agent(note_script), store)
    client.post("/chat", json=body(user("hello"), thread="c"))
    original = store.write_details
    calls = {"n": 0}

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConversationConflict("c")
        return await original(*args, **kwargs)

    store.write_details = flaky  # type: ignore[method-assign]
    summary = await rename_conversation(store, "c", "Renamed")
    assert summary.title == "Renamed" and calls["n"] == 2

    async def always_conflict(*args: Any, **kwargs: Any) -> Any:
        raise ConversationConflict("c")

    store.write_details = always_conflict  # type: ignore[method-assign]
    with pytest.raises(ConversationConflictError):
        await rename_conversation(store, "c", "Again")


async def test_scope_isolation(store: SqliteConversationStore) -> None:
    client = client_for(make_agent(note_script), store)
    client.post("/chat", json=body(user("hello"), thread="s"))
    assert await conversation_view(store, "s", scope="other") is None
    assert await list_conversations(store, scope="other") == []
    assert [s.id for s in await list_conversations(store, scope="local")] == ["s"]


# --- masking of approvals and tool errors (F3) --------------------------------------------------------


async def test_approval_and_tool_error_masked_live_and_reopened(store: SqliteConversationStore) -> None:
    from orange_runtime.chat import build_chat_agent

    secret = "hunter2-registered-secret"
    register_secret_value(secret)

    def fail_tool(ctx: ToolContext) -> str:
        raise ToolFailed(f"boom {secret}")

    tools = [
        ToolSpec(name="fail_tool", description="Fail.", func=fail_tool),
        ToolSpec(
            name="delete_point",
            description="Delete.",
            func=delete_point,
            requires_approval=True,
            side_effects=True,
        ),
    ]

    def script(turn: Turn) -> Any:
        if not turn.tool_results:
            return call_tool("fail_tool")
        return call_tool("delete_point", point_id=secret)

    agent = build_chat_agent(
        model_ref=ModelRef(provider="test", model="chat-model"),
        resolver=FakeResolver(),
        tools=tools,
        skill_dirs=[],
        instructions="You are Orange.",
        model_factory=lambda ref, p: function_model(script, model_name=ref.model),
    )
    client = client_for(agent, store)
    response = client.post("/chat", json=body(user("go"), thread="sec"))
    assert response.status_code == 200
    assert secret not in response.text  # absent from the ENTIRE live SSE body
    evs = events(response)
    assert evs[-1]["outcome"]["type"] == "interrupt"
    interrupt = evs[-1]["outcome"]["interrupts"][0]

    view = await conversation_view(store, "sec")
    assert view is not None
    assert secret not in json.dumps(view.model_dump(mode="json"))  # absent from the ENTIRE view JSON
    assert view.interrupts[0]["id"] == interrupt["id"]  # resumption ids preserved

    # the approval can still be resumed
    resume = [{"interruptId": interrupt["id"], "status": "resolved", "payload": {"approved": True}}]
    resumed = client.post("/chat", json=body(*view.messages, thread="sec", resume=resume))
    assert resumed.status_code == 200
    assert events(resumed)[-1]["type"] == "RUN_FINISHED"
    assert secret not in resumed.text


# --- titles (F4) --------------------------------------------------------------------------------------


async def test_title_redacts_before_clipping(store: SqliteConversationStore) -> None:
    secret = "sk-proj-abcdefghijklmnop"
    prompt = "x" * 70 + " " + secret + " " + "y" * 60  # the secret crosses character 80
    client = client_for(make_agent(lambda t: text("ok")), store)
    client.post("/chat", json=body(user(prompt), thread="clip"))
    view = await conversation_view(store, "clip")
    assert view is not None and view.title is not None
    assert secret not in view.title
    assert "sk-proj-ab" not in view.title  # no visible prefix of the cut secret
    assert len(view.title) <= 81


async def test_rename_stores_masked_title(store: SqliteConversationStore) -> None:
    secret = "sk-proj-abcdefghijklmnop"
    client = client_for(make_agent(note_script), store)
    client.post("/chat", json=body(user("hello"), thread="rn"))
    summary = await rename_conversation(store, "rn", f"title {secret} end")
    assert secret not in (summary.title or "")
    record = await store.read_record("rn")
    assert record is not None and record.title is not None
    assert secret not in record.title  # the stored record holds the masked title


# --- updated_at timezone (F5) -------------------------------------------------------------------------


async def test_naive_updated_at_is_utc(store: SqliteConversationStore) -> None:
    naive = datetime(2026, 1, 1, 12, 0, 0)  # no tzinfo
    record = ConversationRecord(conversation_id="tz", head_id=None, updated_at=naive, scope="local")
    await store.write_record(record, expected_revision=None)
    (summary,) = await list_conversations(store)
    assert summary.updated_at.tzinfo == UTC
    assert summary.updated_at.hour == 12


# --- cheap listing: the derived title is cached on the record ---------------------------------------


def count_history_reads(store: SqliteConversationStore) -> dict[str, int]:
    calls = {"n": 0}
    original = store.read_history

    async def counting(head_id: str | None, *, limit: int | None = None) -> Any:
        calls["n"] += 1
        return await original(head_id, limit=limit)

    store.read_history = counting  # type: ignore[method-assign]
    return calls


async def test_listing_untitled_conversations_reads_no_histories(store: SqliteConversationStore) -> None:
    client = client_for(make_agent(note_script), store)
    for i in range(4):
        assert client.post("/chat", json=body(user(f"question {i}"), thread=f"t{i}")).status_code == 200
    await rename_conversation(store, "t0", "Renamed")
    calls = count_history_reads(store)
    expected = {"t0": "Renamed", "t1": "question 1", "t2": "question 2", "t3": "question 3"}
    assert {s.id: s.title for s in await list_conversations(store)} == expected
    assert calls["n"] == 0
    assert {s.id: s.title for s in await list_conversations(store)} == expected
    assert calls["n"] == 0


async def test_old_format_records_derive_once_and_are_cached(store: SqliteConversationStore) -> None:
    import sqlite3

    client = client_for(make_agent(note_script), store)
    client.post("/chat", json=body(user("old question"), thread="old1"))
    client.post("/chat", json=body(user("another old"), thread="old2"))
    # a database written before the derived-title cache: the column (and its values) are gone
    with sqlite3.connect(store.path) as conn:
        conn.execute("ALTER TABLE records DROP COLUMN derived_title")
    reopened = SqliteConversationStore(store.path)
    calls = count_history_reads(reopened)
    expected = {"old2": "another old", "old1": "old question"}
    assert {s.id: s.title for s in await list_conversations(reopened)} == expected
    assert calls["n"] == 2  # one full read per old record, once
    assert {s.id: s.title for s in await list_conversations(reopened)} == expected
    assert calls["n"] == 2  # cached now


async def test_cleared_title_falls_back_to_the_derived_one(store: SqliteConversationStore) -> None:
    client = client_for(make_agent(note_script), store)
    client.post("/chat", json=body(user("derive me"), thread="clr"))
    await rename_conversation(store, "clr", "My title")
    record = await store.read_record("clr")
    assert record is not None
    await store.write_details("clr", {"title": None}, expected_revision=record.revision)
    calls = count_history_reads(store)
    (summary,) = await list_conversations(store)
    assert summary.title == "derive me"
    assert calls["n"] == 0
    view = await conversation_view(store, "clr")
    assert view is not None and view.title == "derive me"


async def test_derived_title_is_redacted_in_the_listing(store: SqliteConversationStore) -> None:
    secret = "sk-proj-abcdefghijklmnop"
    prompt = f"my key is {secret} please help"  # the whole secret sits inside the first 80 characters
    client = client_for(make_agent(lambda t: text("ok")), store)
    client.post("/chat", json=body(user(prompt), thread="clip"))
    (summary,) = await list_conversations(store)
    assert summary.title is not None
    assert secret not in summary.title
    assert "sk-proj-ab" not in summary.title  # no visible prefix of the secret
    assert "[REDACTED]" in summary.title  # the marker orange_core.secrets.redact masks with
    assert len(summary.title) <= 81


async def test_rewritten_history_re_derives_the_title(store: SqliteConversationStore) -> None:
    client = client_for(make_agent(lambda t: text("ok")), store)
    client.post("/chat", json=body(user("original first"), thread="br"))
    client.post("/chat", json=body(user("second turn", mid="u2"), thread="br"))
    record = await store.read_record("br")
    assert record is not None
    await store.branch("br", at=2, expected_revision=record.revision)  # keep the first turn only
    calls = count_history_reads(store)
    (summary,) = await list_conversations(store)
    assert summary.title == "original first"  # the kept chain still starts with it
    assert calls["n"] == 1  # the rewrite dropped the cache: derived once more
    (summary,) = await list_conversations(store)
    assert summary.title == "original first"
    assert calls["n"] == 1


async def test_branch_to_start_titles_from_the_new_first_prompt(store: SqliteConversationStore) -> None:
    client = client_for(make_agent(lambda t: text("ok")), store)
    client.post("/chat", json=body(user("original first"), thread="b0"))
    record = await store.read_record("b0")
    assert record is not None
    await store.branch("b0", at=0, expected_revision=record.revision)
    client.post("/chat", json=body(user("edited first"), thread="b0"))
    calls = count_history_reads(store)
    (summary,) = await list_conversations(store)
    assert summary.title == "edited first"
    assert calls["n"] == 0
