"""LLM request cache: request keys, the store, and the record / replay / reuse modes (orange_core.llm_cache)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orange_core.budget import BudgetService, MeteredRuntime
from orange_core.budget.events import EVENT_CHARGED
from orange_core.errors import BudgetExceeded
from orange_core.events import Actor
from orange_core.i18n import t
from orange_core.llm_cache import (
    CachingRuntime,
    LlmCacheMiss,
    LlmCacheStore,
    parse_mode,
    request_key,
)
from orange_core.runtime_api import (
    AgentCall,
    CallAttribution,
    ModelRef,
    NeedsInput,
    ToolSpec,
)
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace
from pydantic import BaseModel


class Answer(BaseModel):
    text: str
    score: float = 0.0


class Other(BaseModel):
    text: str
    extra: int = 0


def make_call(**update: Any) -> AgentCall[Answer]:
    base = AgentCall[Answer](
        role="explorer",
        prompt_ref="explore.cards@1#abcdef12",
        instructions="Find ideas.",
        user_prompt="Direction: graphene sensors",
        output_type=Answer,
        model=ModelRef.parse("anthropic:claude-opus-5-5"),
        attribution=CallAttribution(role="explorer", workspace_id="w1", job_id="J1", point_id="P1"),
        metadata={"idem": "step-1"},
    )
    return base.model_copy(update=update) if update else base


def search(query: str) -> str:
    return query


def write_file(path: str, text: str) -> str:
    return path


# --- keys ------------------------------------------------------------------------------------------


def test_the_key_ignores_who_pays_and_bookkeeping() -> None:
    key = request_key(make_call())
    assert len(key) == 64
    same = make_call(
        attribution=CallAttribution(role="explorer", workspace_id="w2", job_id="J9", stage="explore"),
        metadata={"idem": "other", "trace_id": "t-1", "budget_estimate_usd": 0.5},
        timeout_s=10.0,
    )
    assert request_key(same) == key


@pytest.mark.parametrize(
    "update",
    [
        {"role": "critic"},
        {"prompt_ref": "explore.cards@2#00000000"},
        {"instructions": "Find other ideas."},
        {"user_prompt": "Direction: perovskite"},
        {"model": ModelRef.parse("zai:glm-5.3")},
        {"fallback_models": [ModelRef.parse("zai:glm-5.3")]},
        {"tools": [ToolSpec(name="search", description="Search.", func=search)]},
        {"allow_needs_input": True},
        {"output_language": "zh-CN"},
        {"temperature": 0.3},
        {"max_output_tokens": 512},
        {"max_requests": 3},
    ],
)
def test_everything_that_shapes_the_answer_changes_the_key(update: dict[str, Any]) -> None:
    assert request_key(make_call(**update)) != request_key(make_call())


def test_the_output_type_is_part_of_the_key() -> None:
    other = AgentCall[Other](
        **{**make_call().model_dump(exclude={"output_type", "tools"}), "output_type": Other}
    )
    assert request_key(other) != request_key(make_call())


def test_tool_order_does_not_matter() -> None:
    a = ToolSpec(name="search", description="Search.", func=search)
    b = ToolSpec(name="write", description="Write.", func=write_file, side_effects=True)
    assert request_key(make_call(tools=[a, b])) == request_key(make_call(tools=[b, a]))


def test_parse_mode() -> None:
    assert parse_mode(None) == "off" and parse_mode("") == "off" and parse_mode(" Replay ") == "replay"
    with pytest.raises(ValueError):
        parse_mode("always")


# --- modes -----------------------------------------------------------------------------------------


async def test_record_then_replay_without_a_provider(tmp_path: Path) -> None:
    store = LlmCacheStore(tmp_path / "llm")
    real = FakeRuntime({"explorer": Answer(text="idea", score=0.7)}, usd_per_1k_tokens=1.0)
    recorder = CachingRuntime(real, store, "record")
    recorded = await recorder.run(make_call())
    assert recorded.cached is False and recorded.output == Answer(text="idea", score=0.7)
    assert len(store) == 1 and recorder.recorded == 1

    key = request_key(make_call())
    on_disk = json.loads(store.path(key).read_text())
    assert on_disk["key"] == key and on_disk["served_model"] == "anthropic:claude-opus-5-5"
    assert on_disk["usage"]["requests"] == 1
    assert "Find ideas." not in store.path(key).read_text()  # digests, never the prompt text

    replayer = CachingRuntime(None, store, "replay")
    result = await replayer.run(make_call(attribution=CallAttribution(role="explorer", job_id="J2")))
    assert result.cached is True
    assert result.output == Answer(text="idea", score=0.7)
    assert result.usage.requests == 0 and result.usage.cost_usd == 0.0
    assert result.model == ModelRef.parse("anthropic:claude-opus-5-5")
    assert result.prompt_ref == "explore.cards@1#abcdef12"
    assert result.trace_id.startswith("llmcache-")
    assert replayer.describe() == {"runtime": "llm-cache", "llm_cache": "replay"}


async def test_a_replay_miss_never_calls_the_provider(tmp_path: Path) -> None:
    real = FakeRuntime({"explorer": Answer(text="idea")})
    replayer = CachingRuntime(real, LlmCacheStore(tmp_path), "replay")
    with pytest.raises(LlmCacheMiss) as info:
        await replayer.run(make_call())
    assert real.calls == []
    assert info.value.code == "runtime.cache_miss"
    assert info.value.details["role"] == "explorer" and info.value.details["key"] == request_key(make_call())
    assert set(info.value.details["parts"]) >= {"instructions", "user_prompt", "model"}
    assert t("errors.runtime.cache_miss", "zh-CN") != t("errors.runtime.cache_miss", "en")


async def test_reuse_serves_hits_and_records_misses(tmp_path: Path) -> None:
    real = FakeRuntime({"explorer": Answer(text="idea")})
    cache = CachingRuntime(real, LlmCacheStore(tmp_path), "reuse")
    first = await cache.run(make_call())
    second = await cache.run(make_call())
    assert (first.cached, second.cached) == (False, True)
    assert len(real.calls) == 1 and (cache.hits, cache.misses) == (1, 1)
    assert cache.describe()["llm_cache"] == "reuse"


async def test_reuse_never_serves_calls_with_side_effect_tools(tmp_path: Path) -> None:
    real = FakeRuntime({"explorer": Answer(text="idea")})
    cache = CachingRuntime(real, LlmCacheStore(tmp_path), "reuse")
    call = make_call(tools=[ToolSpec(name="write", description="Write.", func=write_file, side_effects=True)])
    await cache.run(call)
    await cache.run(call)
    assert len(real.calls) == 2 and cache.hits == 0


async def test_record_replaces_an_older_answer(tmp_path: Path) -> None:
    store = LlmCacheStore(tmp_path)
    await CachingRuntime(FakeRuntime({"explorer": Answer(text="old")}), store, "record").run(make_call())
    await CachingRuntime(FakeRuntime({"explorer": Answer(text="new")}), store, "record").run(make_call())
    replayed = await CachingRuntime(None, store, "replay").run(make_call())
    assert replayed.output == Answer(text="new") and len(store) == 1


async def test_needs_input_answers_are_recorded(tmp_path: Path) -> None:
    store = LlmCacheStore(tmp_path)
    question = NeedsInput(question="Which metric?", why="two are common", options=["F1", "AUC"])
    call = make_call(allow_needs_input=True)
    await CachingRuntime(FakeRuntime({"explorer": question}), store, "record").run(call)
    replayed = await CachingRuntime(None, store, "replay").run(call)
    assert replayed.output is None and replayed.needs_input == question and replayed.cached


async def test_unreadable_or_stale_entries_are_misses(tmp_path: Path) -> None:
    store = LlmCacheStore(tmp_path)
    key = request_key(make_call())
    store.path(key).parent.mkdir(parents=True)
    store.path(key).write_text("{not json")
    with pytest.raises(LlmCacheMiss):
        await CachingRuntime(None, store, "replay").run(make_call())

    await CachingRuntime(FakeRuntime({"explorer": Answer(text="x")}), store, "record").run(make_call())
    entry = json.loads(store.path(key).read_text())
    entry["output"] = {"unexpected": True}  # e.g. recorded before the output model changed
    store.path(key).write_text(json.dumps(entry))
    real = FakeRuntime({"explorer": Answer(text="fresh")})
    result = await CachingRuntime(real, store, "reuse").run(make_call())
    assert result.output == Answer(text="fresh") and len(real.calls) == 1


def test_mode_and_runtime_are_checked(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        CachingRuntime(FakeRuntime(), LlmCacheStore(tmp_path), "off")
    with pytest.raises(ValueError):
        CachingRuntime(None, LlmCacheStore(tmp_path), "reuse")
    with pytest.raises(ValueError):
        LlmCacheStore(tmp_path).path("../../etc/passwd")


# --- with the budget ledger ------------------------------------------------------------------------


async def test_cached_answers_are_in_the_ledger_at_zero_cost(workspace: Workspace, tmp_path: Path) -> None:
    store = LlmCacheStore(workspace.paths.llm_cache)
    await CachingRuntime(FakeRuntime({"explorer": Answer(text="idea")}), store, "record").run(make_call())
    metered = MeteredRuntime(CachingRuntime(None, store, "replay"), workspace)
    result = await metered.run(make_call())
    assert result.cached
    [ev] = [e for e in workspace.events.iter_events(0) if e.type == EVENT_CHARGED]
    assert ev.data["cached"] is True and ev.data["cost_usd"] == 0.0 and ev.data["requests"] == 0
    assert metered.describe()["llm_cache"] == "replay"

    # the budget pre-check still runs before the cache
    BudgetService(workspace).set_limit("project", None, 0.0, "USD", actor=Actor.user())
    with pytest.raises(BudgetExceeded):
        await metered.run(make_call())
