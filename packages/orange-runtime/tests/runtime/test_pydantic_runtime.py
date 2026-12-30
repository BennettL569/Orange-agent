"""PydanticAIRuntime specifics beyond the shared contract (tests/contract)."""

from __future__ import annotations

import asyncio
import os
import threading
from decimal import Decimal
from typing import Any

import pydantic_ai
import pytest
from orange_core.errors import BudgetExceeded
from orange_core.runtime_api import (
    AgentCall,
    AgentCancelled,
    AgentTimeout,
    ApiProtocol,
    CallAttribution,
    ModelRef,
    ModelUnavailable,
    NeedsInput,
    OutputValidationFailed,
    ResolvedProvider,
    RuntimeFailure,
    ToolContext,
    ToolSpec,
    Usage,
)
from orange_runtime.errors import UsageLimitReached, is_transient_api_error
from orange_runtime.runtime import (
    NEEDS_INPUT_TOOL,
    OUTPUT_TOOL,
    RESERVED_TOOL_NAMES,
    PydanticAIRuntime,
    map_usage,
    usage_from_messages,
)
from orange_runtime.testing import FakeResolver, Turn, ask, call_tool, final, function_model_runtime
from pydantic import BaseModel, ConfigDict
from pydantic_ai import (
    ModelConnectionError,
    ModelContextWindowExceededError,
    ModelEmptyResponseError,
    ModelHTTPError,
    ModelInvalidResponseError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelSchemaTooComplexError,
    UserError,
)
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.profiles import ModelProfile
from pydantic_ai.usage import RequestUsage, RunUsage


class Verdict(BaseModel):
    label: str
    score: int


def make_call(**overrides: Any) -> AgentCall[Any]:
    data: dict[str, Any] = {
        "role": "critic",
        "prompt_ref": "verify.critic@2#00ff00ff",
        "instructions": "Judge the claim.",
        "user_prompt": "Is the claim novel?",
        "output_type": Verdict,
        "model": ModelRef(provider="test", model="scripted-model"),
        "attribution": CallAttribution(role="critic", workspace_id="ws_1"),
    }
    data.update(overrides)
    return AgentCall[data["output_type"]](**data)


def capturing_runtime(seen: dict[str, Any], reply: Any = None, **kwargs: Any) -> PydanticAIRuntime:
    """A runtime whose single FunctionModel records the AgentInfo / messages of each request."""

    def fn(messages: list[Any], info: AgentInfo) -> ModelResponse:
        seen.setdefault("infos", []).append(info)
        seen.setdefault("messages", []).append(list(messages))
        return reply or ModelResponse(parts=[ToolCallPart(OUTPUT_TOOL, {"label": "ok", "score": 1})])

    return PydanticAIRuntime(
        FakeResolver(), model_factory=lambda ref, p: FunctionModel(fn, model_name=ref.model), **kwargs
    )


# --- identity / banner --------------------------------------------------------------------------------


def test_describe_reports_installed_versions() -> None:
    info = function_model_runtime(lambda t: final({"label": "x", "score": 0})).describe()
    assert info["runtime"] == "pydantic-ai"
    assert info["version"] == pydantic_ai.__version__
    # the harness pins pydantic-ai-slim exactly: the pair always shares major.minor
    harness = info["pydantic_ai_harness"]
    assert harness and harness.split(".")[1] == pydantic_ai.__version__.split(".")[1]
    assert info["orange_runtime"]


def test_banner_is_disabled_on_import() -> None:
    import orange_runtime  # noqa: F401

    assert pydantic_ai.BANNER_ENABLED is False
    assert os.environ.get("PYDANTIC_AI_NO_BANNER") == "1"


# --- prompt assembly ---------------------------------------------------------------------------------


async def test_instructions_language_and_needs_input_note() -> None:
    seen: dict[str, Any] = {}
    runtime = capturing_runtime(seen)
    await runtime.run(make_call(output_language="zh-CN"))
    await runtime.run(make_call(allow_needs_input=True))
    plain, with_note = (info.instructions for info in seen["infos"])
    assert plain.startswith("Judge the claim.")
    assert "Simplified Chinese" in plain and NEEDS_INPUT_TOOL not in plain
    assert "English" in with_note and NEEDS_INPUT_TOOL in with_note
    assert [t.name for t in seen["infos"][0].output_tools] == [OUTPUT_TOOL]
    assert [t.name for t in seen["infos"][1].output_tools] == [OUTPUT_TOOL, NEEDS_INPUT_TOOL]
    first_request = seen["messages"][0][0]
    assert isinstance(first_request, ModelRequest)
    assert any(
        isinstance(p, UserPromptPart) and p.content == "Is the claim novel?" for p in first_request.parts
    )


async def test_model_settings_from_call() -> None:
    seen: dict[str, Any] = {}
    runtime = capturing_runtime(seen)
    await runtime.run(make_call(temperature=0.2, max_output_tokens=321))
    await runtime.run(make_call())
    tuned, default = (info.model_settings or {} for info in seen["infos"])
    assert tuned.get("temperature") == 0.2 and tuned.get("max_tokens") == 321
    assert "temperature" not in default and "max_tokens" not in default


async def test_needs_input_as_the_output_type_itself() -> None:
    runtime = function_model_runtime(lambda t: final({"question": "Q?", "why": "W"}))
    result = await runtime.run(make_call(output_type=NeedsInput, allow_needs_input=True))
    assert result.output == NeedsInput(question="Q?", why="W")
    assert result.needs_input is None


# --- usage -------------------------------------------------------------------------------------------


async def test_usage_is_summed_exactly_and_unpriced_cost_is_none() -> None:
    def script(turn: Turn):
        if not turn.tool_results:
            return _with_usage(call_tool("echo", text="a"), (100, 10))
        return final({"label": "done", "score": 2}, usage=(150, 20))

    runtime = function_model_runtime(script)
    result = await runtime.run(make_call(tools=[ToolSpec(name="echo", description="Echo.", func=_echo)]))
    assert result.usage == Usage(requests=2, input_tokens=250, output_tokens=30, cost_usd=None)


async def test_known_model_is_priced() -> None:
    runtime = function_model_runtime(lambda t: final({"label": "x", "score": 1}, usage=(1_000_000, 100_000)))
    result = await runtime.run(make_call(model=ModelRef(provider="openai", model="gpt-4o")))
    assert result.usage.cost_usd == pytest.approx(3.5)


def test_map_usage() -> None:
    run_usage = RunUsage(
        requests=3, input_tokens=10, output_tokens=5, cache_read_tokens=2, cache_write_tokens=1
    )
    assert map_usage(run_usage) == Usage(
        requests=3, input_tokens=10, output_tokens=5, cache_read_tokens=2, cache_write_tokens=1, cost_usd=None
    )
    run_usage.cost = Decimal("0.125")
    assert map_usage(run_usage).cost_usd == 0.125
    assert map_usage(None) == Usage()


def test_usage_from_messages_counts_responses_only() -> None:
    messages = [
        ModelRequest(parts=[UserPromptPart("hi")]),
        ModelResponse(parts=[TextPart("a")], usage=RequestUsage(input_tokens=4, output_tokens=1)),
        ModelResponse(parts=[TextPart("b")], usage=RequestUsage(input_tokens=6, output_tokens=2)),
    ]
    assert usage_from_messages(messages) == Usage(requests=2, input_tokens=10, output_tokens=3)


# --- trace ids and cancellation --------------------------------------------------------------------


async def test_trace_ids_are_fresh_or_caller_supplied() -> None:
    runtime = function_model_runtime(lambda t: final({"label": "x", "score": 1}))
    first = await runtime.run(make_call())
    second = await runtime.run(make_call())
    assert first.trace_id.startswith("trc_") and len(first.trace_id) == 30
    assert first.trace_id != second.trace_id
    supplied = await runtime.run(make_call(metadata={"trace_id": "trc_caller"}))
    assert supplied.trace_id == "trc_caller"


async def test_cancel_by_trace_id_and_cancel_all() -> None:
    started = asyncio.Event()

    async def hang(turn: Turn):
        started.set()
        await asyncio.sleep(30)
        return final({"label": "never", "score": 0})

    runtime = function_model_runtime(hang)
    assert runtime.cancel("trc_unknown") is False
    task = asyncio.create_task(runtime.run(make_call(metadata={"trace_id": "trc_job_1"}, timeout_s=60)))
    await asyncio.wait_for(started.wait(), 5)
    assert runtime.active_trace_ids() == ["trc_job_1"]
    assert runtime.cancel("trc_job_1") is True
    with pytest.raises(AgentCancelled) as info:
        await task
    assert info.value.details["trace_id"] == "trc_job_1"
    assert runtime.active_trace_ids() == []

    started.clear()
    tasks = [asyncio.create_task(runtime.run(make_call(timeout_s=60))) for _ in range(2)]
    await asyncio.wait_for(started.wait(), 5)
    await asyncio.sleep(0.05)
    assert runtime.cancel_all() == 2
    for outcome in await asyncio.gather(*tasks, return_exceptions=True):
        assert isinstance(outcome, AgentCancelled)


# --- errors ------------------------------------------------------------------------------------------


async def test_failed_calls_report_trace_id_and_partial_usage() -> None:
    def script(turn: Turn):
        return final({"label": 1}, usage=(40, 4))  # always invalid

    with pytest.raises(OutputValidationFailed) as info:
        await function_model_runtime(script, output_retries=1).run(make_call())
    details = info.value.details
    assert details["trace_id"].startswith("trc_")
    assert details["role"] == "critic"
    assert details["usage"]["requests"] == 2  # first try + one retry
    assert details["usage"]["input_tokens"] == 80


async def test_a_revision_with_lost_fields_is_completed_in_the_same_call() -> None:
    from orange_core.explore.schemas import RevisedCard

    asked: list[str] = []
    whole = {"title": "t", "problem": "p", "hypothesis": "h", "method": "m", "claimed_delta": "c", "validation_idea": "v"}

    def reply(messages: list[Any], info: AgentInfo) -> ModelResponse:
        asked.append(str(messages[-1]))
        out = whole if len(asked) > 1 else {"title": "t", "problem": "p", "validation_idea": "v"}
        return ModelResponse(parts=[ToolCallPart(OUTPUT_TOOL, out)])

    runtime = PydanticAIRuntime(FakeResolver(), model_factory=lambda ref, provider: FunctionModel(reply))
    result = await runtime.run(make_call(output_type=RevisedCard))
    assert result.require_output().method == "m"
    assert len(asked) == 2 and "empty: hypothesis, method, claimed_delta" in asked[1]


async def test_timeout_details() -> None:
    async def slow(turn: Turn):
        await asyncio.sleep(5)
        return final({"label": "late", "score": 0})

    with pytest.raises(AgentTimeout) as info:
        await function_model_runtime(slow).run(make_call(timeout_s=0.1))
    assert "trace_id" in info.value.details


async def test_request_limit_is_usage_limit_reached() -> None:
    with pytest.raises(UsageLimitReached) as info:
        await function_model_runtime(lambda t: call_tool("echo", text=str(t.index))).run(
            make_call(tools=[ToolSpec(name="echo", description="Echo.", func=_echo)], max_requests=2)
        )
    assert info.value.code == "runtime.usage_limit"
    assert info.value.details["max_requests"] == 2


async def test_tool_retries_exhausted_is_output_validation_failed() -> None:
    with pytest.raises(OutputValidationFailed) as info:
        await function_model_runtime(lambda t: call_tool("broken")).run(
            make_call(tools=[ToolSpec(name="broken", description="Fails.", func=_broken)])
        )
    assert info.value.details["reason"] == "UnexpectedModelBehavior"


async def test_orange_errors_from_tools_pass_through_unchanged() -> None:
    with pytest.raises(BudgetExceeded) as info:
        await function_model_runtime(lambda t: call_tool("spend")).run(
            make_call(tools=[ToolSpec(name="spend", description="Spends.", func=_over_budget)])
        )
    assert info.value.details["trace_id"].startswith("trc_")


async def test_unexpected_errors_are_redacted_runtime_failures() -> None:
    def script(turn: Turn):
        raise RuntimeError("database password=hunter2 refused")

    with pytest.raises(RuntimeFailure) as info:
        await function_model_runtime(script).run(make_call())
    assert type(info.value) is RuntimeFailure
    assert "hunter2" not in info.value.message
    assert info.value.details["reason"] == "RuntimeError"


async def test_user_errors_during_a_run_are_model_unavailable() -> None:
    def script(turn: Turn):
        raise UserError(
            "Set the `XYZ_API_KEY` environment variable or pass it via `XYZProvider(api_key=...)`"
        )

    with pytest.raises(ModelUnavailable) as info:
        await function_model_runtime(script).run(make_call())
    assert info.value.details["trace_id"].startswith("trc_")


class _RefusingModel(FunctionModel):
    """A model that rejects the request while preparing it (e.g. an unsupported setting)."""

    def prepare_request(self, *args: Any, **kwargs: Any) -> Any:
        raise UserError("this model does not support `temperature`")


async def test_user_errors_while_a_model_prepares_a_request_are_model_unavailable() -> None:
    def never(messages: Any, info: AgentInfo) -> ModelResponse:
        raise AssertionError("not reached")

    runtime = PydanticAIRuntime(FakeResolver(), model_factory=lambda ref, p: _RefusingModel(never))
    with pytest.raises(ModelUnavailable) as info:
        await runtime.run(make_call(temperature=0.2))
    assert info.value.details["trace_id"].startswith("trc_")


async def test_user_errors_outside_the_model_are_call_errors() -> None:
    """A ``UserError`` from the agent graph (resume misuse...) is the call's fault, not the provider's."""
    runtime = function_model_runtime(lambda t: final({"label": "x", "score": 1}))
    call = make_call()
    refs = [call.model]
    mapped = runtime._map_error(UserError("Processed history cannot be empty."), call, "trc_1", [], refs, {})
    assert type(mapped) is RuntimeFailure
    assert mapped.details["reason"] == "invalid_call" and mapped.details["trace_id"] == "trc_1"
    from_model = UserError("Set the `XYZ_API_KEY` environment variable")
    from_model._orange_from_model = True  # type: ignore[attr-defined]  # what _TaggedModel sets
    assert type(runtime._map_error(from_model, call, "trc_1", [], refs, {})) is ModelUnavailable


@pytest.mark.parametrize("allow_needs_input", [False, True])
@pytest.mark.parametrize("name", sorted(RESERVED_TOOL_NAMES))
async def test_reserved_tool_names_are_call_errors(name: str, allow_needs_input: bool) -> None:
    requests: list[int] = []

    def script(turn: Turn):
        requests.append(turn.index)
        return final({"label": "x", "score": 1})

    spec = ToolSpec(name=name, description="Collides with an output tool.", func=_echo)
    with pytest.raises(RuntimeFailure) as info:
        await function_model_runtime(script).run(make_call(tools=[spec], allow_needs_input=allow_needs_input))
    assert not isinstance(info.value, ModelUnavailable)
    assert info.value.details["reason"] == "reserved_tool_name"
    assert info.value.details["tool"] == name
    assert info.value.details["trace_id"].startswith("trc_")
    assert requests == []  # rejected before any model request


async def test_duplicate_tool_names_are_call_errors() -> None:
    specs = [
        ToolSpec(name="echo", description="Echo.", func=_echo),
        ToolSpec(name="echo", description="Echo again.", func=_echo),
    ]
    with pytest.raises(RuntimeFailure) as info:
        await function_model_runtime(lambda t: final({"label": "x", "score": 1})).run(make_call(tools=specs))
    assert not isinstance(info.value, ModelUnavailable)
    assert info.value.details["reason"] == "duplicate_tool_name"


class _Opaque:
    pass


class _Unschematizable(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    thing: _Opaque


async def test_output_type_without_json_schema_is_a_runtime_failure() -> None:
    runtime = function_model_runtime(lambda t: final({"thing": 1}))
    with pytest.raises(RuntimeFailure) as info:
        await runtime.run(make_call(output_type=_Unschematizable))
    assert type(info.value) is RuntimeFailure
    assert info.value.details["trace_id"].startswith("trc_")
    assert info.value.details["reason"] == "PydanticInvalidForJsonSchema"


async def test_unusable_tool_signature_is_a_runtime_failure_with_trace_id() -> None:
    def positional(a: int, /) -> int:
        return a

    with pytest.raises(RuntimeFailure) as info:
        await function_model_runtime(lambda t: final({"label": "x", "score": 1})).run(
            make_call(tools=[ToolSpec(name="positional", description="d", func=positional)])
        )
    assert info.value.details["tool"] == "positional"
    assert info.value.details["trace_id"].startswith("trc_")


@pytest.mark.parametrize(("status", "transient"), [(401, False), (404, False), (429, True), (503, True)])
async def test_provider_errors_are_model_unavailable(status: int, transient: bool) -> None:
    def script(turn: Turn):
        raise ModelHTTPError(status_code=status, model_name="scripted-model", body="nope")

    with pytest.raises(ModelUnavailable) as info:
        await function_model_runtime(script).run(make_call())
    assert info.value.details["transient"] is transient
    assert info.value.details["errors"][0]["status_code"] == status


NON_HTTP_ERRORS = [
    (ModelEmptyResponseError, True),
    (ModelInvalidResponseError, False),
    (ModelRequestRejectedError, False),
    (ModelContextWindowExceededError, False),
    (ModelSchemaTooComplexError, False),
    (ModelQuotaExceededError, False),
    (ModelConnectionError, True),
]


@pytest.mark.parametrize("fallback", [False, True], ids=["single", "with_fallback"])
@pytest.mark.parametrize(
    ("error", "transient"), NON_HTTP_ERRORS, ids=[e.__name__ for e, _ in NON_HTTP_ERRORS]
)
async def test_non_http_provider_errors_are_model_unavailable(
    error: type[Exception], transient: bool, fallback: bool
) -> None:
    def script(turn: Turn):
        raise error(turn.model, "provider said no")

    backup = [ModelRef(provider="test", model="backup")] if fallback else []
    with pytest.raises(ModelUnavailable) as info:
        await function_model_runtime(script).run(make_call(fallback_models=backup))
    assert info.value.details["transient"] is transient
    assert [e["type"] for e in info.value.details["errors"]] == [error.__name__] * (1 + len(backup))


def test_http_429_is_transient_unless_quota_is_exhausted() -> None:
    assert not is_transient_api_error(
        ModelHTTPError.for_category(ModelQuotaExceededError, status_code=429, model_name="m")
    )
    assert is_transient_api_error(ModelHTTPError(status_code=429, model_name="m"))
    assert is_transient_api_error(
        ModelHTTPError.for_category(ModelRateLimitError, status_code=429, model_name="m")
    )


def only_backup_supports_tools(ref: ModelRef, provider: ResolvedProvider) -> FunctionModel:
    def respond(messages: list[Any], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart(OUTPUT_TOOL, {"label": ref.model, "score": 1})])

    return FunctionModel(
        respond, model_name=ref.model, profile=ModelProfile(supports_tools=ref.model == "backup")
    )


async def test_model_without_tool_output_is_permanently_unavailable() -> None:
    runtime = PydanticAIRuntime(FakeResolver(), model_factory=only_backup_supports_tools)
    with pytest.raises(ModelUnavailable) as info:
        await runtime.run(make_call())
    assert info.value.details["transient"] is False
    assert info.value.details["errors"][0]["type"] == "ModelFeatureUnsupportedError"


async def test_model_without_tool_output_falls_back_to_capable_model() -> None:
    backup = ModelRef(provider="test", model="backup")
    runtime = PydanticAIRuntime(FakeResolver(), model_factory=only_backup_supports_tools)
    result = await runtime.run(make_call(fallback_models=[backup]))
    assert result.model == backup
    assert result.output == Verdict(label="backup", score=1)


# --- model resolution and fallbacks ------------------------------------------------------------------


async def test_unresolvable_fallback_is_skipped() -> None:
    resolver = FakeResolver(missing_keys={"nokey"})
    runtime = function_model_runtime(lambda t: final({"label": "p", "score": 1}), resolver=resolver)
    result = await runtime.run(make_call(fallback_models=[ModelRef(provider="nokey", model="m")]))
    assert result.model == ModelRef(provider="test", model="scripted-model")
    assert resolver.calls == ["test", "nokey"]


async def test_unresolvable_primary_uses_fallback() -> None:
    backup = ModelRef(provider="ok", model="backup")
    runtime = function_model_runtime(
        lambda t: final({"label": t.model, "score": 1}), resolver=FakeResolver(missing_keys={"test"})
    )
    result = await runtime.run(make_call(fallback_models=[backup]))
    assert result.model == backup
    assert result.output == Verdict(label="backup", score=1)


async def test_no_usable_model_lists_problems() -> None:
    runtime = function_model_runtime(
        lambda t: final({}), resolver=FakeResolver(missing_keys={"test", "other"})
    )
    with pytest.raises(ModelUnavailable) as info:
        await runtime.run(make_call(fallback_models=[ModelRef(provider="other", model="m")]))
    assert [p["model"] for p in info.value.details["models"]] == ["test:scripted-model", "other:m"]


async def test_duplicate_fallbacks_are_ignored() -> None:
    resolver = FakeResolver()
    runtime = function_model_runtime(lambda t: final({"label": "x", "score": 1}), resolver=resolver)
    await runtime.run(make_call(fallback_models=[ModelRef(provider="test", model="scripted-model")]))
    assert resolver.calls == ["test"]


async def test_models_are_cached_per_ref_and_provider_fingerprint() -> None:
    built: list[str] = []
    providers = {
        "p": ResolvedProvider(
            id="p", protocol=ApiProtocol.OPENAI_CHAT, base_url="http://x/v1", api_key="k1-aaaaaa"
        )
    }
    resolver = FakeResolver(providers)

    def factory(ref: ModelRef, provider: ResolvedProvider) -> FunctionModel:
        built.append(ref.ref)
        return FunctionModel(
            lambda m, i: ModelResponse(parts=[ToolCallPart(OUTPUT_TOOL, {"label": "c", "score": 1})])
        )

    runtime = PydanticAIRuntime(resolver, model_factory=factory)
    call = make_call(model=ModelRef(provider="p", model="m"))
    await runtime.run(call)
    await runtime.run(call)
    assert built == ["p:m"]
    resolver.providers["p"] = providers["p"].model_copy(update={"api_key": "k2-bbbbbb"})  # rotated key
    await runtime.run(call)
    assert built == ["p:m", "p:m"]


async def test_real_factory_never_reads_environment_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-sentinel-must-not-be-used")
    monkeypatch.setenv("OPENAI_ORG_ID", "org-env-sentinel")
    monkeypatch.setenv("GOOGLE_API_KEY", "AIza-env-sentinel")
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "http://env-gemini.invalid/")
    provider = ResolvedProvider(
        id="openai", protocol=ApiProtocol.OPENAI_CHAT, native="openai", api_key="sk-orange-123456"
    )
    gemini = ResolvedProvider(id="google", protocol=ApiProtocol.GEMINI, api_key="AIza-orange-123456")
    runtime = PydanticAIRuntime(FakeResolver({"openai": provider, "google": gemini}))
    model = runtime.models.get(ModelRef(provider="openai", model="gpt-4o"), provider)
    assert model.client.api_key == "sk-orange-123456"  # type: ignore[attr-defined]
    assert model.client.organization is None  # type: ignore[attr-defined]
    google = runtime.models.get(ModelRef(provider="google", model="gemini-2.5-flash"), gemini)
    api_client = google.client._api_client  # type: ignore[attr-defined]
    assert api_client.api_key == "AIza-orange-123456"
    assert api_client._http_options.base_url == "https://generativelanguage.googleapis.com/"


# --- tools inside the runtime ------------------------------------------------------------------------


async def test_tool_schema_seen_by_model_hides_tool_context() -> None:
    seen: dict[str, Any] = {}
    runtime = capturing_runtime(seen)
    spec = ToolSpec(name="annotate", description="Annotate a point.", func=_annotate)
    await runtime.run(make_call(tools=[spec]))
    (tool,) = seen["infos"][0].function_tools
    assert tool.name == "annotate"
    assert tool.description == "Annotate a point."
    schema = tool.parameters_json_schema
    assert set(schema["properties"]) == {"point_id", "note", "tags"}
    assert schema["required"] == ["point_id", "note"]
    assert schema["properties"]["point_id"]["description"] == "Display id such as P0007."


async def test_sync_tools_run_off_the_event_loop() -> None:
    threads: dict[str, int] = {}

    def which_thread() -> str:
        threads["tool"] = threading.get_ident()
        return "ok"

    def script(turn: Turn):
        if not turn.tool_results:
            return call_tool("which_thread")
        return final({"label": turn.result("which_thread").content, "score": 1})

    threads["loop"] = threading.get_ident()
    result = await function_model_runtime(script).run(
        make_call(tools=[ToolSpec(name="which_thread", description="Thread probe.", func=which_thread)])
    )
    assert result.output == Verdict(label="ok", score=1)
    assert threads["tool"] != threads["loop"]


async def test_needs_input_with_tools_still_works() -> None:
    def script(turn: Turn):
        if not turn.tool_results:
            return call_tool("echo", text="context")
        return ask("Which metric?", options=["F1", "AUROC"])

    result = await function_model_runtime(script).run(
        make_call(allow_needs_input=True, tools=[ToolSpec(name="echo", description="Echo.", func=_echo)])
    )
    assert result.needs_input is not None and result.needs_input.options == ["F1", "AUROC"]


# --- size of later requests --------------------------------------------------------------------------


@pytest.mark.parametrize("size", [100, 5000])
@pytest.mark.parametrize("kind", ["tool", "correction"])
async def test_a_later_request_over_the_feedback_limit_is_not_sent(kind: str, size: int) -> None:
    turns: list[int] = []

    def script(turn: Turn) -> Any:
        turns.append(turn.index)
        if turn.index:
            return final({"label": "ok", "score": 1})
        return call_tool("echo", text="x" * size) if kind == "tool" else final({"label": "ok", "score": "y" * size})

    call = make_call(tools=[ToolSpec(name="echo", description="Echo.", func=_echo)], instructions="long " * 2000)
    # neither the prompt nor the model's own answer counts, only what is added to it
    if size == 100:
        await function_model_runtime(script, max_feedback_bytes=1500).run(call)
        assert turns == [0, 1]
        return
    with pytest.raises(RuntimeFailure) as exc:
        await function_model_runtime(script, max_feedback_bytes=1500).run(call)
    assert exc.value.details["reason"] == "feedback_limit" and turns == [0]
    turns.clear()
    await function_model_runtime(script).run(call)  # no limit unless one is asked for
    assert turns == [0, 1]


# --- helpers -----------------------------------------------------------------------------------------


def _with_usage(reply: Any, usage: tuple[int, int]) -> Any:
    reply.usage = usage
    return reply


def _echo(text: str) -> str:
    return text


def _broken() -> str:
    raise OSError("disk on fire")


def _over_budget() -> str:
    raise BudgetExceeded("project budget used up")


def _annotate(ctx: ToolContext, point_id: str, note: str, tags: list[str] | None = None) -> str:
    """Annotate.

    Args:
        point_id: Display id such as P0007.
        note: Free text.
        tags: Optional labels.
    """
    return f"{point_id}:{note}:{tags}"
