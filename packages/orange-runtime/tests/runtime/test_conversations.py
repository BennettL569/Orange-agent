"""SqliteConversationStore: parity with pydantic-ai's InMemoryConversationStore + persistence."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from orange_runtime.conversations import CONVERSATIONS_FILE, SqliteConversationStore
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.conversation import Conversation
from pydantic_ai.conversation_store import (
    ConversationConflict,
    ConversationRecord,
    ConversationStore,
    InMemoryConversationStore,
)
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness import AskUser


def echo_model() -> FunctionModel:
    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompts = [
            p.content for m in messages for p in getattr(m, "parts", []) if p.part_kind == "user-prompt"
        ]
        return ModelResponse(parts=[TextPart(f"echo:{prompts[-1]}")])

    return FunctionModel(fn)


QUESTION = {
    "questions": [
        {"header": "Field", "question": "Which field?", "options": [{"label": "CS"}, {"label": "Mechanics"}]}
    ]
}


def asking_model() -> FunctionModel:
    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if any(isinstance(p, ToolReturnPart) for p in messages[-1].parts):
            return ModelResponse(parts=[TextPart("thanks")])
        return ModelResponse(parts=[ToolCallPart("ask_user_question", QUESTION, tool_call_id="q1")])

    return FunctionModel(fn)


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> ConversationStore:
    if request.param == "memory":
        return InMemoryConversationStore()
    return SqliteConversationStore(tmp_path / "sessions" / CONVERSATIONS_FILE)


async def run_turn(
    store: ConversationStore, conversation_id: str, prompt: str, *, scope: str | None = "local"
) -> Any:
    agent = Agent(echo_model())
    conversation = await store.load(conversation_id, scope=scope) or Conversation(
        conversation_id=conversation_id
    )
    result = await agent.run(prompt, conversation=conversation)
    await store.save(result, scope=scope)
    return result


async def test_save_and_load_round_trip(store: ConversationStore) -> None:
    first = await run_turn(store, "c1", "hello")
    loaded = await store.load("c1", scope="local")
    assert loaded is not None
    assert [m.parts[0].content for m in loaded.messages] == ["hello", "echo:hello"]  # type: ignore[union-attr]
    second = await run_turn(store, "c1", "again")
    assert second.output == "echo:again"
    loaded = await store.load("c1", scope="local")
    assert loaded is not None and len(loaded.messages) == 4
    assert loaded.usage.requests == first.usage.requests + 1


async def test_scope_isolation_and_listing(store: ConversationStore) -> None:
    await run_turn(store, "a", "one", scope="local")
    await run_turn(store, "b", "two", scope="other")
    assert await store.load("a", scope="other") is None
    assert await store.load("a", scope="local") is not None
    local = await store.list_conversations(scope="local")
    assert [r.conversation_id for r in local] == ["a"]
    assert {r.conversation_id for r in await store.read_records()} == {"a", "b"}
    assert len(await store.read_records(limit=1)) == 1


async def test_titles_survive_later_saves(store: ConversationStore) -> None:
    await run_turn(store, "c", "first")
    updated = await store.update(
        "c", title="Graph ML ideas", metadata={"model": "deepseek:deepseek-chat"}, scope="local"
    )
    assert updated.title == "Graph ML ideas"
    await run_turn(store, "c", "second")
    record = await store.read_record("c")
    assert record is not None
    assert record.title == "Graph ML ideas"
    assert record.metadata == {"model": "deepseek:deepseek-chat"}


async def test_stale_revision_conflicts(store: ConversationStore) -> None:
    await run_turn(store, "c", "first")
    record = await store.read_record("c")
    assert record is not None
    await run_turn(store, "c", "second")
    with pytest.raises(ConversationConflict):
        await store.write_record(record, expected_revision=record.revision)
    with pytest.raises(ConversationConflict):
        await store.delete_record("c", expected_revision=record.revision)
    with pytest.raises(ConversationConflict):  # creating an existing conversation
        await store.write_record(record, expected_revision=None)


async def test_delete_collects_unreachable_entries(store: ConversationStore) -> None:
    await run_turn(store, "keep", "k")
    await run_turn(store, "drop", "d")
    drop = await store.read_record("drop")
    assert drop is not None and drop.head_id is not None
    await store.delete("drop", scope="local")
    assert await store.read_record("drop") is None
    with pytest.raises(LookupError):
        await store.read_entry(drop.head_id)
    assert await store.load("keep", scope="local") is not None


async def test_history_reads(store: ConversationStore) -> None:
    await run_turn(store, "c", "one")
    await run_turn(store, "c", "two")
    record = await store.read_record("c")
    assert record is not None
    full = await store.read_history(record.head_id)
    assert len(full) == 4
    assert [e.message.parts[0].content for e in full][-1] == "echo:two"  # type: ignore[union-attr]
    last_two = await store.read_history(record.head_id, limit=2)
    assert last_two == full[-2:]
    assert await store.read_history(None) == []
    assert await store.read_history(record.head_id, limit=0) == []
    with pytest.raises(LookupError):
        await store.read_entry("missing-entry")


async def test_paused_ask_user_requests_are_stored(store: ConversationStore) -> None:
    agent = Agent(
        asking_model(), output_type=[str, DeferredToolRequests], capabilities=[AskUser(answerer=None)]
    )
    result = await agent.run("start", conversation=Conversation(conversation_id="ask"))
    assert isinstance(result.output, DeferredToolRequests)
    await store.save(result, scope="local")
    record = await store.read_record("ask")
    assert record is not None and record.deferred_tool_requests is not None
    (call,) = record.deferred_tool_requests.calls
    assert call.tool_name == "ask_user_question" and call.tool_call_id == "q1"


async def test_listing_is_ordered_by_instant_not_by_text(store: ConversationStore) -> None:
    """Records with other UTC offsets (imports, tests) list newest first by time, like the in-memory store."""
    noon_utc = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    moments = {
        "older": noon_utc,  # 12:00Z
        "oldest": datetime(2026, 1, 1, 13, 0, tzinfo=timezone(timedelta(hours=8))),  # 05:00Z
        "newest": datetime(2026, 1, 1, 8, 0, tzinfo=timezone(timedelta(hours=-5))),  # 13:00Z
        "newer": noon_utc + timedelta(microseconds=1),  # 12:00:00.000001Z (fixed-width microseconds)
    }
    for conversation_id, moment in moments.items():
        record = ConversationRecord(conversation_id=conversation_id, head_id=None, updated_at=moment)
        await store.write_record(record, expected_revision=None)
    listed = [r.conversation_id for r in await store.read_records()]
    assert listed == ["newest", "newer", "older", "oldest"]
    assert [r.conversation_id for r in await store.read_records(limit=2)] == ["newest", "newer"]
    again = await store.read_record("oldest")
    assert again is not None and again.updated_at == moments["oldest"]  # the record keeps its own value
    assert again.updated_at.utcoffset() == timedelta(hours=8)


async def test_sqlite_store_persists_across_instances(tmp_path: Path) -> None:
    path = tmp_path / CONVERSATIONS_FILE
    await run_turn(SqliteConversationStore(path), "c", "hello")
    reopened = SqliteConversationStore(path)
    loaded = await reopened.load("c", scope="local")
    assert loaded is not None and len(loaded.messages) == 2
    import sqlite3

    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        (raw,) = conn.execute("SELECT record FROM records").fetchone()
    assert json.loads(raw)["conversation_id"] == "c"


async def test_for_workspace_uses_the_sessions_cache(workspace: Any) -> None:
    store = SqliteConversationStore.for_workspace(workspace)
    assert store.path == workspace.paths.sessions / CONVERSATIONS_FILE
    assert SqliteConversationStore.for_workspace(workspace.root).path == store.path
    assert SqliteConversationStore.for_workspace(workspace.paths).path == store.path
    await run_turn(store, "c", "hi")
    assert store.path.is_file()


async def test_write_details_rejects_unknown_fields(tmp_path: Path) -> None:
    store = SqliteConversationStore(tmp_path / "s.sqlite")
    await run_turn(store, "c", "hi")
    record = await store.read_record("c")
    assert record is not None
    with pytest.raises(NotImplementedError):
        await store.write_details("c", {"color": "red"}, expected_revision=record.revision)  # type: ignore[typeddict-unknown-key]
    with pytest.raises(ConversationConflict):
        await store.write_details("c", {"title": "x"}, expected_revision="stale")
    with pytest.raises(ConversationConflict):
        await store.write_details(
            "c", {"title": "x"}, expected_revision=record.revision, expected={"title": "other"}
        )


async def test_derived_title_is_cached_on_save_not_in_title(tmp_path: Path) -> None:
    store = SqliteConversationStore(tmp_path / "s.sqlite")
    await run_turn(store, "c", "hello")
    assert await store.read_derived_titles(["c", "missing"]) == {"c": "hello"}
    record = await store.read_record("c")
    assert record is not None and record.title is None  # the cache is not the user-set title
    await run_turn(store, "c", "second")
    assert await store.read_derived_titles(["c"]) == {"c": "hello"}  # the first prompt stays
    record = await store.read_record("c")
    assert record is not None
    await store.write_details("c", {"title": "Mine"}, expected_revision=record.revision)
    assert await store.read_derived_titles(["c"]) == {"c": "hello"}  # a rename leaves the cache
    with pytest.raises(ConversationConflict):
        await store.write_derived_title("c", "stale", expected_revision="stale")
    assert await store.read_derived_titles([]) == {}
