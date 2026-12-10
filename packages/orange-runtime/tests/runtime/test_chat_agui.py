"""Foreground chat agent (Skills + AskUser) and its AG-UI endpoint, via starlette's TestClient."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orange_core.errors import BudgetExceeded
from orange_core.runtime_api import CallAttribution, ModelRef, ModelUnavailable, ToolContext, ToolSpec
from orange_core.secrets import is_sensitive_key
from orange_runtime.agui import (
    ASK_USER_EVENT,
    dispatch_agui,
    public_error,
    redact_tool_text,
    validate_ask_user_answer,
)
from orange_runtime.chat import build_chat_agent, load_skill_catalog
from orange_runtime.conversations import SqliteConversationStore
from orange_runtime.errors import InvalidAnswer
from orange_runtime.testing import CallTools, FakeResolver, Turn, call_tool, function_model, text
from pydantic_ai import (
    ModelEmptyResponseError,
    ModelFeatureUnsupportedError,
    ModelHTTPError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    UserError,
)
from pydantic_ai.messages import ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from pydantic_ai_harness.ask_user import DECLINED, AskUserRequest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.testclient import TestClient

QUESTIONS = [
    {
        "header": "Field",
        "question": "Which field should we focus on?",
        "options": [{"label": "CS"}, {"label": "Mechanics", "description": "Computational mechanics"}],
        "multi_select": False,
    }
]

SEEN: dict[str, Any] = {}


def note_tool(ctx: ToolContext, text: str) -> str:
    SEEN["note"] = (ctx.attribution.role, text)
    return f"noted {text}"


def delete_point(point_id: str) -> str:
    SEEN["deleted"] = point_id
    return f"deleted {point_id}"


TOOLS = [
    ToolSpec(name="note", description="Write a note.", func=note_tool),
    ToolSpec(
        name="delete_point",
        description="Delete a point.",
        func=delete_point,
        requires_approval=True,
        side_effects=True,
    ),
]


def write_skill(root: Path, name: str, description: str) -> None:
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / "SKILL.md").write_text(
        f"---\ndescription: {description}\n---\nBody of {name} ({description}).\n"
    )


@pytest.fixture
def skill_dirs(tmp_path: Path) -> list[Path]:
    project, user, builtin = tmp_path / "project", tmp_path / "user", tmp_path / "builtin"
    write_skill(project, "lit-review", "project lit review")
    write_skill(user, "lit-review", "user lit review")
    write_skill(user, "stats-check", "user stats check")
    write_skill(builtin, "venue-fit", "builtin venue fit")
    return [project, user, builtin, tmp_path / "missing"]


def chat_agent(script: Any, *, skill_dirs: list[Path] | None = None, **kwargs: Any) -> Any:
    return build_chat_agent(
        model_ref=ModelRef(provider="test", model="chat-model"),
        resolver=FakeResolver(),
        tools=TOOLS,
        skill_dirs=skill_dirs or [],
        instructions="You are Orange.",
        output_language=kwargs.pop("output_language", "en"),
        model_factory=lambda ref, p: function_model(script, model_name=ref.model),
        **kwargs,
    )


def client_for(agent: Any, **kwargs: Any) -> TestClient:
    async def endpoint(request: Request) -> Response:
        return await dispatch_agui(request, agent, **kwargs)

    return TestClient(Starlette(routes=[Route("/chat", endpoint, methods=["POST"])]))


def body(*messages: dict[str, Any], thread: str = "thread-1", **extra: Any) -> dict[str, Any]:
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


def types(evs: list[dict[str, Any]]) -> list[str]:
    return [e["type"] for e in evs]


def ask_script(turn: Turn) -> Any:
    if turn.tool_results:
        return text(f"answer was {json.dumps(turn.tool_results[0].content)}")
    return CallTools(calls=[("ask_user_question", {"questions": QUESTIONS})])


# --- agent construction ---------------------------------------------------------------------------------


async def test_chat_agent_wires_tools_skills_askuser_and_language(skill_dirs: list[Path]) -> None:
    seen: dict[str, Any] = {}

    def script(turn: Turn) -> Any:
        seen["tools"] = turn.tools
        seen["instructions"] = turn.instructions
        return text("hi")

    agent = chat_agent(script, skill_dirs=skill_dirs, output_language="zh-CN")
    with pytest.warns(UserWarning, match="already taken"):
        result = await agent.run("hello")
    assert result.output == "hi"
    assert {"note", "delete_point", "ask_user_question", "load_capability"} <= set(seen["tools"])
    instructions = seen["instructions"]
    assert instructions.startswith("You are Orange.") and "Simplified Chinese" in instructions
    assert "project lit review" in instructions and "user lit review" not in instructions
    assert "user stats check" in instructions and "builtin venue fit" in instructions


async def test_chat_tools_receive_chat_attribution() -> None:
    SEEN.clear()

    def script(turn: Turn) -> Any:
        if not turn.tool_results:
            return call_tool("note", text="remember")
        return text(turn.tool_results[0].content)

    result = await chat_agent(script).run("go")
    assert result.output == "noted remember"
    assert SEEN["note"] == ("chat", "remember")
    custom = chat_agent(script, attribution=CallAttribution(role="orchestrator", workspace_id="ws_9"))
    await custom.run("go")
    assert SEEN["note"] == ("orchestrator", "remember")


def test_chat_agent_without_a_usable_model() -> None:
    with pytest.raises(ModelUnavailable):
        build_chat_agent(
            model_ref=ModelRef(provider="nokey", model="m"),
            resolver=FakeResolver(missing_keys={"nokey"}),
            tools=[],
            skill_dirs=[],
            instructions="x",
        )


async def test_chat_agent_falls_back_to_second_model() -> None:
    def down(turn: Turn) -> Any:
        raise ModelHTTPError(status_code=503, model_name="chat-model", body="down")

    handlers = {"chat-model": down, "backup": lambda turn: text("from backup")}
    agent = build_chat_agent(
        model_ref=ModelRef(provider="test", model="chat-model"),
        fallback_models=[ModelRef(provider="test", model="backup")],
        resolver=FakeResolver(),
        tools=[],
        skill_dirs=[],
        instructions="x",
        model_factory=lambda ref, p: function_model(handlers[ref.model], model_name=ref.model),
    )
    assert (await agent.run("hi")).output == "from backup"


async def test_skill_catalog_layers(skill_dirs: list[Path]) -> None:
    catalog = await load_skill_catalog(skill_dirs)
    by_name = {s.name: s for s in catalog.skills}
    assert set(by_name) == {"lit-review", "stats-check", "venue-fit"}
    assert (by_name["lit-review"].layer, by_name["stats-check"].layer, by_name["venue-fit"].layer) == (
        0,
        1,
        2,
    )
    assert by_name["lit-review"].description == "project lit review"
    assert any("lit-review" in reason for reason in catalog.skipped)
    assert (await load_skill_catalog([skill_dirs[-1]])).skills == []


# --- AG-UI endpoint -------------------------------------------------------------------------------------


def test_plain_text_run() -> None:
    response = client_for(chat_agent(lambda t: text("Hello from Orange"))).post(
        "/chat", json=body(user("hi"))
    )
    assert response.status_code == 200
    evs = events(response)
    assert types(evs)[0] == "RUN_STARTED" and types(evs)[-1] == "RUN_FINISHED"
    assert (
        "".join(e.get("delta", "") for e in evs if e["type"] == "TEXT_MESSAGE_CONTENT") == "Hello from Orange"
    )


def test_errors_are_generic_and_redacted() -> None:
    def boom(turn: Turn) -> Any:
        raise RuntimeError("db password=hunter2 at sk-proj-abcdefghijklmnop")

    response = client_for(chat_agent(boom)).post("/chat", json=body(user("hi")))
    evs = events(response)
    assert types(evs) == ["RUN_STARTED", "RUN_ERROR"]
    error = evs[-1]
    assert error["code"] == "runtime.failure"
    assert error["message"] == "The AI model call failed."
    assert "hunter2" not in response.text and "abcdefghijklmnop" not in response.text


def test_orange_errors_keep_their_code_and_are_localized() -> None:
    def broke(turn: Turn) -> Any:
        raise BudgetExceeded("budget of project X: 12.34 USD spent")

    response = client_for(chat_agent(broke), locale="zh-CN").post("/chat", json=body(user("hi")))
    error = events(response)[-1]
    assert error["type"] == "RUN_ERROR" and error["code"] == "budget.exceeded"
    assert error["message"] != "budget of project X: 12.34 USD spent"
    assert any("一" <= ch <= "鿿" for ch in error["message"])


PROTOCOL_EN = "The chat request could not be processed. Reload the conversation and try again."
PROTOCOL_ZH = "无法处理这次对话请求。请重新加载对话后再试。"


def test_public_error_mapping() -> None:
    assert public_error(UsageLimitExceeded("too many"))[0] == "runtime.usage_limit"
    assert public_error(ModelHTTPError(status_code=500, model_name="m"))[0] == "runtime.model_unavailable"
    # Empty responses are also UnexpectedModelBehavior; unsupported features are also UserError.
    assert public_error(ModelEmptyResponseError("m", "no choices"))[0] == "runtime.model_unavailable"
    assert public_error(UnexpectedModelBehavior("bad output"))[0] == "runtime.output_invalid"
    unsupported = ModelFeatureUnsupportedError("m", "tool_output", "Tool output is unavailable")
    assert public_error(unsupported)[0] == "runtime.model_unavailable"
    # UserError text (paths, ids, English framework prose) never reaches the client: catalog message only.
    leaky = UserError("Skill library '/Users/alice/secret-project/.orange/skills' token=abcdef1234567890")
    assert public_error(leaky) == ("agui.protocol_error", PROTOCOL_EN)
    assert public_error(leaky, locale="zh-CN") == ("agui.protocol_error", PROTOCOL_ZH)
    assert public_error(UserError("")) == ("agui.protocol_error", PROTOCOL_EN)


def test_ask_user_is_forwarded_and_pending() -> None:
    response = client_for(chat_agent(ask_script)).post("/chat", json=body(user("help me choose")))
    evs = events(response)
    kinds = types(evs)
    assert "TOOL_CALL_START" in kinds and "TOOL_CALL_END" in kinds
    custom = [e for e in evs if e["type"] == "CUSTOM" and e["name"] == ASK_USER_EVENT]
    assert len(custom) == 1
    value = custom[0]["value"]
    assert value["questions"][0]["header"] == "Field"
    assert [o["label"] for o in value["questions"][0]["options"]] == ["CS", "Mechanics"]
    assert kinds.index("CUSTOM") > kinds.index("TOOL_CALL_END")
    assert evs[-1]["outcome"] == {"type": "success", "pendingToolCallIds": [value["request_id"]]}


def _ask_then_answer(client: TestClient, answer: Any, *, thread: str, full_history: bool) -> Any:
    first = events(client.post("/chat", json=body(user("choose"), thread=thread)))
    call_id = next(e for e in first if e["type"] == "CUSTOM" and e["name"] == ASK_USER_EVENT)["value"][
        "request_id"
    ]
    tool_message = {
        "id": "t1",
        "role": "tool",
        "toolCallId": call_id,
        "content": answer if isinstance(answer, str) else json.dumps(answer),
    }
    if full_history:
        assistant = {
            "id": "a1",
            "role": "assistant",
            "toolCalls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": "ask_user_question",
                        "arguments": json.dumps({"questions": QUESTIONS}),
                    },
                }
            ],
        }
        return client.post("/chat", json=body(user("choose"), assistant, tool_message, thread=thread))
    return client.post("/chat", json=body(tool_message, thread=thread))


@pytest.mark.parametrize("held", ["client", "sqlite"])
@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"Field": ["Mechanics"]}, '{"Field": ["Mechanics"]}'),
        ({"Field": ["Fluid dynamics, please"]}, '{"Field": ["Fluid dynamics, please"]}'),
        (DECLINED, json.dumps(DECLINED)),
    ],
)
def test_valid_answers_resume_the_run(held: str, answer: Any, expected: str, tmp_path: Path) -> None:
    store = SqliteConversationStore(tmp_path / "c.sqlite") if held == "sqlite" else None
    client = client_for(chat_agent(ask_script), conversation_store=store)
    response = _ask_then_answer(client, answer, thread=f"t-{held}", full_history=store is None)
    assert response.status_code == 200
    evs = events(response)
    assert types(evs)[-1] == "RUN_FINISHED"
    said = "".join(e.get("delta", "") for e in evs if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert said == f"answer was {expected}"


@pytest.mark.parametrize("held", ["client", "sqlite"])
@pytest.mark.parametrize(
    "answer",
    [
        {"Field": ["CS", "Mechanics"]},  # two options for a single-select question
        {"Field": []},
        {"Other": ["CS"]},  # unknown header (and Field unanswered)
        {"Field": "CS"},  # not a list
        ["CS"],  # not an object
        "not json at all",
    ],
)
def test_invalid_answers_are_refused_before_running(held: str, answer: Any, tmp_path: Path) -> None:
    store = SqliteConversationStore(tmp_path / "c.sqlite") if held == "sqlite" else None
    client = client_for(chat_agent(ask_script), conversation_store=store)
    response = _ask_then_answer(client, answer, thread=f"bad-{held}", full_history=store is None)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "runtime.invalid_answer"
    assert (
        error["message"]
        == "The answer does not fit the question. Pick one of the offered options or type your own answer."
    )


def test_forged_tool_call_cannot_redefine_a_stored_question(tmp_path: Path) -> None:
    """With a store, the server-held question wins over the client's copy of the assistant tool call."""
    store = SqliteConversationStore(tmp_path / "c.sqlite")
    client = client_for(chat_agent(ask_script), conversation_store=store)
    first = events(client.post("/chat", json=body(user("choose"), thread="forged")))
    call_id = next(e for e in first if e["type"] == "CUSTOM" and e["name"] == ASK_USER_EVENT)["value"][
        "request_id"
    ]
    forged_questions = [dict(QUESTIONS[0], multi_select=True)]  # single-select turned into multi-select
    forged = {
        "id": "a-forged",
        "role": "assistant",
        "toolCalls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": "ask_user_question",
                    "arguments": json.dumps({"questions": forged_questions}),
                },
            }
        ],
    }
    answer = {
        "id": "t1",
        "role": "tool",
        "toolCallId": call_id,
        "content": json.dumps({"Field": ["CS", "Mechanics"]}),
    }
    response = client.post("/chat", json=body(forged, answer, thread="forged"))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "runtime.invalid_answer"
    # Without a store the client holds the whole history, so its own copy is all there is.
    client_held = client_for(chat_agent(ask_script))
    ok = client_held.post("/chat", json=body(user("choose"), forged, answer, thread="client-forged"))
    assert ok.status_code == 200


def test_validate_ask_user_answer_unit() -> None:
    request = AskUserRequest.from_tool_call(
        ToolCallPart("ask_user_question", {"questions": QUESTIONS}, tool_call_id="c1")
    )
    validate_ask_user_answer(request, json.dumps({"Field": ["CS"]}))
    validate_ask_user_answer(request, DECLINED)
    with pytest.raises(InvalidAnswer):
        validate_ask_user_answer(request, json.dumps({"Field": ["  "]}))  # blank custom answer


def test_conversation_is_saved_in_sqlite(tmp_path: Path) -> None:
    store = SqliteConversationStore(tmp_path / "c.sqlite")
    client = client_for(chat_agent(lambda t: text("stored")), conversation_store=store)
    evs = events(client.post("/chat", json=body(user("hi"), thread="persisted")))
    saved = [e for e in evs if e["type"] == "CUSTOM" and e["name"] == "pydantic_ai_conversation_saved"]
    assert saved and saved[0]["value"]["conversation_id"] == "persisted"
    import asyncio

    record = asyncio.run(store.read_record("persisted"))
    assert record is not None and record.scope == "local"


def test_per_turn_request_cap_with_a_store(tmp_path: Path) -> None:
    store = SqliteConversationStore(tmp_path / "c.sqlite")

    def loop(turn: Turn) -> Any:
        return call_tool("note", text=str(turn.index))

    client = client_for(chat_agent(loop), conversation_store=store, max_requests_per_turn=3)
    error = events(client.post("/chat", json=body(user("loop"))))[-1]
    assert error["type"] == "RUN_ERROR" and error["code"] == "runtime.usage_limit"


def test_approval_tools_interrupt_the_run() -> None:
    SEEN.clear()

    def script(turn: Turn) -> Any:
        if not turn.tool_results:
            return call_tool("delete_point", point_id="P0001")
        return text("done")

    evs = events(client_for(chat_agent(script)).post("/chat", json=body(user("delete it"))))
    outcome = evs[-1]["outcome"]
    assert outcome["type"] == "interrupt"
    assert outcome["interrupts"][0]["id"].startswith("int-")
    assert "deleted" not in SEEN


@pytest.mark.parametrize(
    ("locale", "expected"), [(None, PROTOCOL_EN), ("en", PROTOCOL_EN), ("zh-CN", PROTOCOL_ZH)]
)
def test_protocol_errors_are_reported_without_leaking(locale: str | None, expected: str) -> None:
    bad_resume = body(
        user("hi"),
        resume=[{"interruptId": "int-unknown", "status": "resolved", "payload": {"approved": True}}],
    )
    response = client_for(chat_agent(lambda t: text("x")), locale=locale).post("/chat", json=bad_resume)
    assert response.status_code == 200
    error = events(response)[-1]
    assert error["type"] == "RUN_ERROR" and error["code"] == "agui.protocol_error"
    assert error["message"] == expected  # localized catalog text, not pydantic-ai's English exception
    assert "message history" not in response.text and "ModelResponse" not in response.text


def test_http_level_rejections() -> None:
    client = client_for(chat_agent(lambda t: text("x")))
    assert client.post("/chat", content=b"{}", headers={"content-type": "text/plain"}).status_code == 415
    assert client.post("/chat", json={"threadId": "t"}).status_code == 422


# --- structural redaction (F1) ------------------------------------------------------------------------


def test_is_sensitive_key() -> None:
    for name in ("api_key", "apikey", "API-KEY", "x_api_key", "password", "passwd", "token",
                 "access_token", "refresh-token", "client_secret", "secret_key", "secret",
                 "passphrase", "authorization", "proxy-authorization", "id_token", "auth_token"):
        assert is_sensitive_key(name), name
    for name in ("query", "text", "title", "monkey", "tokenizer", "secretary"):
        assert not is_sensitive_key(name), name


@pytest.mark.parametrize(
    "raw",
    [
        '{"password": 123456}',  # numeric secret
        '{"token": true}',  # boolean secret
        '{"api_key": {"nested": "sk-proj-abcdefghijklmnop", "n": 7}}',  # nested dict under a sensitive key
        '{"api_key": ["sk-proj-abcdefghijklmnop", 1, false]}',  # list under a sensitive key
        '{"note": "he said \\"sk-proj-abcdefghijklmnop\\" ok"}',  # escaped quotes around a secret
        '{"data": {"password": 999, "ok": true}}',  # nested sensitive key
    ],
)
def test_redact_tool_text_masks_structurally_and_stays_json(raw: str) -> None:
    out = redact_tool_text(raw)
    parsed = json.loads(out)  # output is valid JSON whenever the input was
    assert "123456" not in out and "sk-proj-abcdefghijklmnop" not in out
    assert isinstance(parsed, dict)


def test_redact_tool_text_sensitive_value_any_type() -> None:
    assert json.loads(redact_tool_text('{"password": 123456}'))["password"] == "[REDACTED]"
    assert json.loads(redact_tool_text('{"token": true}'))["token"] == "[REDACTED]"
    assert json.loads(redact_tool_text('{"api_key": {"a": 1}}'))["api_key"] == "[REDACTED]"
    # a non-sensitive numeric value survives
    assert json.loads(redact_tool_text('{"count": 123456}'))["count"] == 123456


def test_redact_tool_text_non_json() -> None:
    assert redact_tool_text("key=sk-proj-abcdefghijklmnop") == "key=sk-[REDACTED]"
    assert redact_tool_text("plain text") == "plain text"
    assert redact_tool_text("") == ""


# --- argument buffering (F2) --------------------------------------------------------------------------


def test_tool_args_buffered_and_redacted_before_end() -> None:
    secret = "sk-proj-abcdefghijklmnop"

    async def stream_fn(messages: list[Any], info: Any) -> Any:
        last = messages[-1]
        if any(isinstance(p, ToolReturnPart) for p in getattr(last, "parts", [])):
            yield "done"
            return
        # the secret is split across two argument deltas
        yield {0: DeltaToolCall(name="note", json_args='{"text": "sk-proj-', tool_call_id="c1")}
        yield {0: DeltaToolCall(json_args='abcdefghijklmnop"}', tool_call_id="c1")}

    agent = build_chat_agent(
        model_ref=ModelRef(provider="test", model="chat-model"),
        resolver=FakeResolver(),
        tools=TOOLS,
        skill_dirs=[],
        instructions="You are Orange.",
        model_factory=lambda ref, p: FunctionModel(stream_function=stream_fn, model_name=ref.model),
    )
    response = client_for(agent).post("/chat", json=body(user("hi")))
    assert response.status_code == 200
    assert secret not in response.text  # absent from the WHOLE serialized SSE body
    evs = events(response)
    args = [e for e in evs if e["type"] == "TOOL_CALL_ARGS"]
    assert len(args) == 1  # exactly one ARGS event
    json.loads(args[0]["delta"])  # the joined args are valid JSON
    kinds = types(evs)
    assert kinds.index("TOOL_CALL_ARGS") < kinds.index("TOOL_CALL_END")  # ARGS precedes END
    assert kinds.count("TOOL_CALL_END") == 1
