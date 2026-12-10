# AG-UI and web stack notes (written for 2.76.0, Orange now pins slim 2.78.0 / harness 0.78.0)

Developer notes for Orange. The original 2.76.0 notes were **verified by running probes** on 2026-11-27
unless marked **UNVERIFIED**. Probe scripts are in the session scratchpad under `recon/agui-web/`
(p1 to p6 for Python, `node/p5_client.mjs` for the real `@ag-ui/client` round trip). They are not part of the repo.

Runtime used: Python 3.12, `pydantic-ai-slim==2.76.0` with the `[ag-ui]` extra (pulls `ag-ui-protocol==1.0.0`),
`pydantic-ai-harness==0.76.0`, `fastapi==0.165.0`, `starlette==1.10.0`, Node v24.14.1, npm 11.11.0.

---

## Changes up to 2.78.0 (checked against the installed source on 2026-12-10)

- (2.76+) A tool can set `ui_visibility` to `'public'`, `'redacted'` or `'private'`, overriding the
  adapter's `default_ui_visibility`. The base adapter passes the default to Orange's event stream.
- (2.78+) A rejected streamed response emits a `CUSTOM` event named `pydantic_ai_model_response_rejected`.
  The retry starts a new assistant message. A `RUN_ERROR` from an `on_error` override, `on_complete`
  or `on_cancel` is terminal. Orange's explicit `self._error = True` is redundant but harmless.
- (2.78+) Conflicting answers for the same `interruptId` in one resume produce `RUN_ERROR`.
  Identical duplicates are accepted. `AGUIAdapter.load_messages` restores inline user images as `BinaryImage`.
- (0.77+) The harness includes persistent conversation stores alongside the in-memory store in slim (section 7).

## 0. Things you will probably get wrong (read first)

| Assumption | Reality in 2.76.0 |
|---|---|
| `agent.to_ag_ui()` / `AGUIApp` / `handle_ag_ui_request()` | **None of these exist.** Use `AGUIAdapter.dispatch_request(request, agent=...)`. (`Agent.to_web()` exists, but it serves the Pydantic chat UI over the **Vercel AI** protocol, not AG-UI.) |
| A tool exception shows a generic error | `RUN_ERROR.message` is `str(exception)`, sent to the client as is. Override `on_error` (see section 9). |
| HTTP status signals failure | Model and tool errors arrive as `RUN_ERROR` inside an **HTTP 200** SSE stream. Only a body that fails validation (422) or the wrong Content-Type (415) produces a non-200 status. |
| `FunctionModel(fn)` works for UI tests | UI adapters always stream. You need `FunctionModel(stream_function=...)`. Otherwise you get `RUN_ERROR "FunctionModel must receive a stream_function..."`. |
| Pending deferred calls are listed in `RUN_FINISHED` | `outcome.pendingToolCallIds` is emitted **only if the request declares `"protocolVersion": "1.0"`**. `@ag-ui/client` 1.0.5 sends it. A bare curl request does not. |
| AskUser shows up as a special event | It does not. It is a normal `TOOL_CALL_*` for tool `ask_user_question` plus `pendingToolCallIds`. `AskUserRequestedEvent` is a `CapabilityEvent`, and UI streams **drop** those unless you forward them (section 6.3). |
| Approval resume IDs | The interrupt id is `"int-" + toolCallId`. Send it back verbatim in `resume[].interruptId`. |
| `@ag-ui/client` README: `agent.runAgent({ messages: [...] })` | Type error in 1.0.5 (`'messages' does not exist in type 'RunHttpAgentConfig'`). Use `agent.addMessage(...)` or `setMessages(...)`, then call `runAgent()`. |
| Latest TypeScript works with everything | TS **7.0.2** (the native port) is `latest` on npm. `openapi-typescript@7.13.0` has peer `typescript ^5.x`, which makes npm fail with ERESOLVE. `typescript-eslint@8.74.0` requires `<6.1.0`. **Pin `typescript@5.9.3`.** |
| `react-router-dom` follows react-router | `react-router` is **8.5.3**, while `react-router-dom` stops at 7.18.7 (no v8 exists). Import everything from `react-router`. |
| A startup banner is harmless | pydantic-ai can print its first-run ASCII banner to stderr. Orange suppresses it with `PYDANTIC_AI_NO_BANNER=1`. |

---

## 1. Imports

```python
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, RunContext, ToolReturn, CustomEvent, CapabilityEvent
from pydantic_ai.ui import StateDeps, UIAdapter, UIEventStream, SSE_CONTENT_TYPE, DEFAULT_ALLOWED_CONTENT_TYPES
from pydantic_ai.ui.ag_ui import AGUIAdapter, AGUIEventStream, DEFAULT_AG_UI_VERSION   # '1.0.0'
from pydantic_ai.ui.vercel_ai import VercelAIAdapter, VercelAIEventStream
from pydantic_ai.conversation_store import ConversationStore, InMemoryConversationStore, ConversationConflict
from pydantic_ai.models.test import TestModel
from pydantic_ai.models.function import FunctionModel, AgentInfo, DeltaToolCall
from ag_ui.core import RunAgentInput, BaseEvent, EventType, StateSnapshotEvent, RunErrorEvent, CustomEvent as AGUICustomEvent
from pydantic_ai_harness import AskUser
from pydantic_ai_harness.ask_user import TOOL_NAME, AskUserRequest, AskUserResponse, AskUserAnswer, ask_user_result, check_response
```

`TOOL_NAME == 'ask_user_question'`. The `ag-ui` extra is required: without it, importing `pydantic_ai.ui.ag_ui` raises ImportError.

---

## 2. Minimal FastAPI endpoint (verified, p1_basic.py)

```python
agent = Agent(TestModel(custom_output_text='Hello from Orange'), instructions='Be terse.')

@agent.tool_plain
def search_papers(query: str) -> str:
    """Search papers."""
    return f'3 papers for {query}'

app = FastAPI()

@app.post('/agui')
async def agui(request: Request) -> Response:
    return await AGUIAdapter.dispatch_request(request, agent=agent)
```

`dispatch_request` does all of this: it checks the Content-Type, parses `RunAgentInput`, runs
`agent.run_stream_events`, encodes SSE, and returns a `StreamingResponse`.

### 2.1 `dispatch_request` / `from_request` parameters that matter

`AGUIAdapter.dispatch_request(request, *, agent, ...)` accepts every agent run parameter (`deps`, `model`,
`model_settings`, `instructions`, `usage_limits`, `toolsets`, `capabilities`, `output_type`, `message_history`,
`deferred_tool_results`, `conversation_id`, `run_id`, `timeout`, `cancellation_token`, `metadata`, `workspace`)
plus these adapter options:

| kwarg | default | meaning |
|---|---|---|
| `on_complete` | None | `async def f(result: AgentRunResult)`. Called after a successful run. It may `yield` extra AG-UI events. Use it to persist `result.all_messages()`. |
| `on_cancel` | None | Same idea, for `RunCancelled` and `RunTimedOut`. |
| `manage_system_prompt` | `'server'` | Strips client `SystemMessage`s (with a warning) and reinjects the agent's own system prompt. Keep the default. |
| `manage_message_history` | `'client'` | `'client'`: the client's messages are the conversation. `'server'`: you pass `message_history=` and only the client's new turn is used. |
| `conversation_store` / `conversation_scope` | None | Server-held history loaded and saved by the adapter (section 7). |
| `default_ui_visibility` | `'public'` | Use `'redacted'` or `'private'` to hide tool results from the client. This needs server-held history. |
| `allowed_content_types` | `{'application/json'}` | CSRF control. Any other type gets **415** before the body is read. |
| `allowed_file_url_schemes` | `{'http','https'}` | Client file URLs with other schemes are dropped. |
| `allow_uploaded_files` | False | Drops client `UploadedFile` references. |
| `ag_ui_version` | installed version (`'1.0.0'`) | Lower it only for an older client. |
| `include_usage` | False | Adds token usage to `RUN_FINISHED`. It reveals the provider and model. **UNVERIFIED** |
| `preserve_file_data` | False | Round-trips `FilePart` as activity messages. `@ag-ui/client` doesn't send them back. |

### 2.2 Low-level form (verified, p4_lowlevel.py)

Use this form when you need the adapter object, for example to read `adapter.run_input.forwarded_props`
or to persist history yourself.

```python
HISTORY: dict[str, list[ModelMessage]] = {}

@app.post('/agui/{thread}')
async def agui(thread: str, request: Request) -> Response:
    adapter = await AGUIAdapter.from_request(request, agent=agent, manage_message_history='server')

    async def on_complete(result: AgentRunResult):
        HISTORY[thread] = result.all_messages()
        return  # may also `yield` extra AG-UI events here
        yield

    stream = adapter.run_stream(message_history=HISTORY.get(thread, []), on_complete=on_complete)
    return adapter.streaming_response(stream)
```

Other building blocks are `adapter.run_stream_native(...)` (yields pydantic-ai events), `adapter.transform_stream(...)`,
and `adapter.encode_stream(...)`. Useful adapter properties: `adapter.messages` (loaded `ModelMessage`s),
`adapter.state`, `adapter.toolset` (frontend tools), `adapter.deferred_tool_results` (from `resume[]`),
`adapter.conversation_id` (equals `threadId`), and `adapter.run_input` (the raw `RunAgentInput`).
`context`, `forwardedProps` and `parentRunId` are deliberately **not** surfaced. Read them as `adapter.run_input.<field>`.

### 2.3 Reloading a thread into the UI (verified)

```python
AGUIAdapter.dump_messages(messages)  # -> list[ag_ui.core.Message]
[m.model_dump(by_alias=True, exclude_none=True, mode='json') for m in AGUIAdapter.dump_messages(msgs)]
# [{"id":"u1","role":"user","content":"hi"},{"id":"a04...","role":"assistant","content":"ok"}, ...]
```

`AGUIAdapter.load_messages(ag_ui_messages)` converts in the other direction. User message ids round-trip, because the adapter stamps them on parts.

---

## 3. Request format (`RunAgentInput`, camelCase JSON)

This is the exact body that `@ag-ui/client` 1.0.5 `HttpAgent` sends (captured in p5b_body.mjs):

```
POST /agui   Content-Type: application/json   Accept: text/event-stream
{"threadId":"t-x","runId":"40aa88c0-...","protocolVersion":"1.0","state":{},
 "messages":[{"id":"7951...","role":"user","content":"hi"}],
 "tools":[],"context":[],"forwardedProps":{"model":"x"}}
```

- Required fields: `threadId`, `runId`, `messages`. A body missing them gets **422** with a pydantic error list.
  All other fields are optional: `protocolVersion`, `parentRunId`, `state`, `tools`, `context`, `forwardedProps`, `resume`.
- Message roles: `user`, `assistant` (with `toolCalls:[{id,type:'function',function:{name,arguments}}]`),
  `tool` (`toolCallId`, `content`, optional `error`), `system`, `developer`, `activity`, `reasoning`.
- `threadId` becomes the agent `conversation_id`. The protocol's `runId` is **not** the agent's `run_id`; the two are never linked.
- `forwardedProps` is a reasonable place for per-request UI options such as a model choice. Read it yourself from `adapter.run_input.forwarded_props`.

## 4. Response format (SSE)

- Content type: `text/event-stream; charset=utf-8`. Each event is one line, `data: {json}`, followed by a blank line.
  There are **no `event:` or `id:` lines**. The discriminator is the JSON field `type`. Every event has a `timestamp` in milliseconds.
- Verified sample (TestModel with one tool, p1_basic.py, timestamps removed):

```
data: {"type":"RUN_STARTED","threadId":"thread-1","runId":"run-1","protocolVersion":"1.0"}
data: {"type":"TEXT_MESSAGE_START","messageId":"3338...","role":"assistant"}
data: {"type":"TEXT_MESSAGE_END","messageId":"3338..."}
data: {"type":"TOOL_CALL_START","toolCallId":"pyd_ai_tool_call_id__search_papers","toolCallName":"search_papers","parentMessageId":"3338..."}
data: {"type":"TOOL_CALL_ARGS","toolCallId":"pyd_ai_tool_call_id__search_papers","delta":"{\"query\":\"a\"}"}
data: {"type":"TOOL_CALL_END","toolCallId":"pyd_ai_tool_call_id__search_papers"}
data: {"type":"TOOL_CALL_RESULT","messageId":"e18b...","toolCallId":"pyd_ai_tool_call_id__search_papers","content":"3 papers for a","role":"tool"}
data: {"type":"TEXT_MESSAGE_START","messageId":"6934...","role":"assistant"}
data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"6934...","delta":"Hello "}
data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"6934...","delta":"from "}
data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"6934...","delta":"Orange"}
data: {"type":"TEXT_MESSAGE_END","messageId":"6934..."}
data: {"type":"RUN_FINISHED","threadId":"thread-1","runId":"run-1","outcome":{"type":"success"}}
```

### 4.1 Event types pydantic-ai emits

| Event | When | Verified |
|---|---|---|
| `RUN_STARTED` | always first. Always carries `protocolVersion:"1.0"` with ag-ui-protocol 1.0 installed | yes |
| `TEXT_MESSAGE_START/CONTENT/END` | model text. A **content-free START/END pair** is emitted before tool calls when the response has no text, to announce `parentMessageId`. The UI must tolerate empty assistant messages. | yes |
| `TOOL_CALL_START/ARGS/END` | every tool call, including deferred calls, AskUser, and frontend tools. ARGS can arrive as several deltas. | yes |
| `TOOL_CALL_RESULT` | the result of a server-executed tool. `content` is a string (JSON for structured values). Not emitted for results the client supplied itself. | yes |
| `STATE_SNAPSHOT` / `STATE_DELTA` | **only** when a tool returns them in `ToolReturn(metadata=...)` (section 5). Nothing is emitted automatically. | SNAPSHOT yes |
| `CUSTOM` | `ctx.emit(MyCustomEvent(...))`, `pydantic_ai_conversation_saved` (store), your own forwarding, or (2.78+) `pydantic_ai_model_response_rejected` | 2.76 cases probed, 2.78 source checked |
| `REASONING_ENCRYPTED_VALUE` | after non-success tool results such as denied or failed, carrying `{"pydantic_ai":{"outcome":"denied"}}`. Also used for thinking signatures. | yes |
| `REASONING_START/MESSAGE_*/END` | model thinking parts | UNVERIFIED (TestModel has no thinking) |
| `ACTIVITY_SNAPSHOT` | tool-availability deltas, compaction, enqueued messages, MCP Apps | UNVERIFIED |
| `RUN_ERROR` | any exception or `UserError` (no `RUN_FINISHED` follows it) | yes |
| `RUN_FINISHED` | `outcome` is `{"type":"success"}`, `{"type":"success","pendingToolCallIds":[...]}`, `{"type":"interrupt","interrupts":[...]}`, or `{"type":"cancelled"}` (the last only for clients that declare 1.0) | success, pending, interrupt yes |

Not emitted by pydantic-ai: `MESSAGES_SNAPSHOT`, `STEP_*`, `SUBAGENT_*`, `TEXT_MESSAGE_CHUNK`, `TOOL_CALL_CHUNK`.

---

## 5. Shared state and custom events (verified, p3_approval_state.py)

```python
class ResearchState(BaseModel):
    topic: str = ''
    papers_found: int = 0

@dataclass(kw_only=True)
class ProgressEvent(CustomEvent):          # wire name derived from class: 'progress'
    done: int
    total: int

agent = Agent(model, deps_type=StateDeps[ResearchState], output_type=[str, DeferredToolRequests], ...)

@agent.tool
async def search(ctx: RunContext[StateDeps[ResearchState]], query: str) -> ToolReturn:
    await ctx.emit(ProgressEvent(done=1, total=2))            # -> CUSTOM {"name":"progress","value":{"done":1,"total":2}}
    ctx.deps.state.topic = query
    ctx.deps.state.papers_found = 7
    return ToolReturn(
        return_value='7 papers',
        metadata=[StateSnapshotEvent(type=EventType.STATE_SNAPSHOT, snapshot=ctx.deps.state.model_dump())],
    )   # -> TOOL_CALL_RESULT then STATE_SNAPSHOT {"snapshot":{"topic":"DFT","papers_found":7}}

@app.post('/agui')
async def agui(request: Request) -> Response:
    return await AGUIAdapter.dispatch_request(request, agent=agent, deps=StateDeps(ResearchState()))
```

- Pass **fresh deps for each request**. The adapter overwrites `deps.state` with `ResearchState.model_validate(run_input.state)`.
  If `deps` does not implement `StateHandler`, client state is ignored with a `UserWarning`.
- `ctx.emit` must be awaited, so it only works in async tools. Declare a `CustomEvent` subclass with `ui=False` as a class argument to keep it server-side only.
- Any `ag_ui.core.BaseEvent` placed in `ToolReturn.metadata` (a single event or a list) is forwarded verbatim after `TOOL_CALL_RESULT`.

---

## 6. Deferred tool calls: AskUser, approvals, frontend tools

The agent's `output_type` must include `DeferredToolRequests`. The adapter adds it automatically only when the client sent `tools`.

### 6.1 AskUser (`pydantic_ai_harness.AskUser(answerer=None)`), verified p2_askuser.py and p5

How it appears on the stream (client declared `protocolVersion: "1.0"`):

```
TEXT_MESSAGE_START / TEXT_MESSAGE_END                       (empty, announces parentMessageId)
TOOL_CALL_START {"toolCallId":"call_q1","toolCallName":"ask_user_question","parentMessageId":"..."}
TOOL_CALL_ARGS  {"toolCallId":"call_q1","delta":"{\"questions\": [{\"header\": \"Field\", \"question\": \"Which field?\", \"options\": [{\"label\": \"CS\"}, {\"label\": \"Mechanics\"}], \"multi_select\": false}]}"}
TOOL_CALL_END
RUN_FINISHED {"outcome":{"type":"success","pendingToolCallIds":["call_q1"]}}
```

Without `protocolVersion` the final event is only `{"outcome":{"type":"success"}}`, so the UI has to infer pending calls
from the tool calls that got no result. The question schema is
`{questions:[{header(<=25), question(<=500), options:[{label(<=50), description?}] (2..6), multi_select}] (1..10)}`.
The answer the model expects is a JSON object that maps each header to a list of labels, for example `{"Field": ["CS"]}`, or the
`DECLINED` sentence.

**Three verified ways to resume:**

A. **The client holds the history** (the default; @ag-ui/client behaves this way). The client appends a tool message and runs again:
```ts
agent.addMessage({ id: randomUUID(), role: 'tool', toolCallId: call.id, content: JSON.stringify({ Field: ['CS'] }) });
await agent.runAgent();
```
The JSON string is parsed back, so the model sees `{'Field': ['CS']}`. **Gotcha:** this bypasses `check_response`.
The client can put anything in that content.

B. **The server computes the answer** (recommended for validation). The UI POSTs the `AskUserResponse` to a separate
endpoint. The server validates it and resumes with `deferred_tool_results`. The client's run request then carries the history *without* the tool message:
```python
req = AskUserRequest.from_tool_call(ToolCallPart(TOOL_NAME, args_json, tool_call_id='call_q1'))
resp = AskUserResponse(answers=(AskUserAnswer(header='Field', selected=('Mechanics',)),))
results = DeferredToolResults(calls={'call_q1': ask_user_result(req, resp)})   # raises ValueError if resp doesn't fit
return await AGUIAdapter.dispatch_request(request, agent=agent, deferred_tool_results=results)
# stream: TOOL_CALL_RESULT {"toolCallId":"call_q1","content":"{\"Field\":[\"Mechanics\"]}"} then text
```

C. **`conversation_store`** (server-held history). The client can send **only** the `tool` message, because the adapter
pairs it with the stored pending call. It also works when @ag-ui/client sends its full history (verified in p5 against `/agui-store`).

The harness README says that with an `answerer` (not `None`), DBOS refuses the in-process wait with a `UserError`, so durable runs must use `answerer=None`. **UNVERIFIED** in this probe.

### 6.2 Tool approval: `requires_approval=True` becomes AG-UI interrupts (verified p3 and p5)

```python
@agent.tool(requires_approval=True)
async def delete_file(ctx: RunContext[...], path: str) -> str: ...
```
Stream:
```
TOOL_CALL_START/ARGS/END  (toolCallId "c_del")
RUN_FINISHED {"outcome":{"type":"interrupt","interrupts":[{"id":"int-c_del","reason":"tool_call",
  "message":"Approve delete_file({\"path\":\"/tmp/a\"})?","toolCallId":"c_del",
  "responseSchema":{"properties":{"approved":{"type":"boolean"},"editedArgs":{"type":"object"},"reason":{"type":"string"}},
                    "required":["approved"],"type":"object"}}]}}
```
To resume, the client sends the same history (assistant message with the tool call, **no** tool message) plus `resume`:
```json
"resume":[{"interruptId":"int-c_del","status":"resolved","payload":{"approved":true,"editedArgs":{"path":"/tmp/b"}}}]
```
- `approved: true` runs the tool. `editedArgs` **replaces** all arguments, and the stream shows `TOOL_CALL_RESULT "deleted /tmp/b"`.
- `approved: false, reason: "no way"` produces a denial. The model sees "no way" as the tool result, and the stream emits `REASONING_ENCRYPTED_VALUE` with outcome `denied`.
- `status: "cancelled"` is treated as a denial ("Cancelled by user.").
- A malformed payload such as `{"approved": "yes"}` produces `RUN_ERROR "...does not match the responseSchema... (approved: bool_type)"`. `approved` is a StrictBool.
- An interrupt id without the `int-` prefix produces `RUN_ERROR`.
- In TS: `buildResumeArray(agent.pendingInterrupts, { [intr.id]: { status: 'resolved', payload: {...} } })`, then `agent.runAgent({ resume })`.

### 6.3 Forwarding `AskUserRequestedEvent` (any `CapabilityEvent`) to the UI (verified p3)

`UIEventStream.handle_capability_event` is a no-op by default. To forward the event, subclass the stream and the adapter:

```python
class OrangeEventStream(AGUIEventStream):
    async def handle_capability_event(self, event: CapabilityEvent) -> AsyncIterator[BaseEvent]:
        if isinstance(event, AskUserRequestedEvent):
            yield AGUICustomEvent(name='orange.ask_user',
                                  value={'request_id': event.request.id,
                                         'questions': [q.model_dump() for q in event.request.questions]})

class OrangeAGUIAdapter(AGUIAdapter):
    def build_event_stream(self):
        return OrangeEventStream(self.run_input, accept=self.accept, ag_ui_version=self.ag_ui_version,
                                 include_usage=self.include_usage, manage_system_prompt=self.manage_system_prompt,
                                 preserve_file_data=self.preserve_file_data)
# -> CUSTOM {"name":"orange.ask_user","value":{"request_id":"c_q","questions":[...]}} right after TOOL_CALL_END
```
`request.id` equals the `tool_call_id`.

### 6.4 Frontend tools (client-declared `tools`), verified p3

```json
"tools":[{"name":"open_pdf","description":"Open a PDF in the viewer",
          "parameters":{"type":"object","properties":{"doc_id":{"type":"string"}},"required":["doc_id"]}}]
```
These become an `ExternalToolset`. When the model calls one, the run ends with
`RUN_FINISHED {"outcome":{"type":"success","pendingToolCallIds":["c_fe"]}}`. The client executes the tool and resumes
exactly as in 6.1 A, by appending a `tool` message.

---

## 7. Server-held history: `manage_message_history='server'` and `conversation_store`

- `'server'` mode: you pass `message_history=`, and only the client's messages after its last assistant message are used,
  so the client can send its full history or only the new turn (verified in p4). Regenerate and edit are detected by user message id.
  A client tool result counts only if it answers a call still pending in your stored history.
- `conversation_store=` turns on server-held mode automatically. You cannot combine it with `message_history=` or `usage=` (`UserError`).
  After a successful save the stream emits
  `CUSTOM {"name":"pydantic_ai_conversation_saved","value":{"conversation_id":"t-C","entry_ids":[...]}}` before `RUN_FINISHED` (verified).
  Failed or cancelled runs are not saved. A concurrent save produces a protocol error asking the client to reload.
- `conversation_scope`: pass the same value on every request, for example `'local-user'` for a single-user local app. A conversation saved
  under a different scope (or under any scope when you pass `None`) is treated as **not found**. `dispatch_request` then returns
  HTTP 404 `{"detail":"Conversation not found."}` (verified, p7_scope.py). A `threadId` the store has never seen creates a new conversation.
- Usage accumulates across the stored conversation, so the default `request_limit=50` applies to the **whole chat**.
  Pass `usage_limits=UsageLimits(request_limit=None)` or set a deliberate limit.
- Slim ships `InMemoryConversationStore`. (0.77+) The harness also ships SQLite, Postgres and MongoDB backends.
  Orange's SQLite store subclasses `ConversationStore` and implements
  `read_record(conversation_id)`, `read_records(*, scope, limit)`, `write_record(record, *, new_entries, expected_revision)`
  (raise `ConversationConflict` when the revision doesn't match), `delete_record(conversation_id, *, expected_revision)`, and `read_entry(entry_id)`.
  Optionally implement `write_details(...)` for `store.update(title=..., metadata=...)`, and override `read_history` for one-query loads.
  `ConversationEntry(id, parent_id, message, kind='message')` forms a linked list. `ConversationRecord` holds `head_id`, `usage`,
  `deferred_tool_requests`, `scope`, `title`, `metadata`, `branches`, `revision`, and `updated_at`.
- Direct API without the adapter: `conv = await store.load(id, scope=s) or Conversation(conversation_id=id)`, then
  `result = await agent.run(..., conversation=conv)`, then `await store.save(result, scope=s)`.

---

## 8. Vercel AI adapter (alternative protocol), smoke-tested in p4

```python
await VercelAIAdapter.dispatch_request(request, agent=agent, sdk_version=6)   # 5 (default) | 6 | 7; 6+ streams tool approvals
```
Request: `{"trigger":"submit-message","id":"chat1","messages":[{"id":"m1","role":"user","parts":[{"type":"text","text":"hello"}]}]}`.
Response headers include `x-vercel-ai-ui-message-stream: v1`. The stream is
`start, start-step, text-start, text-delta, text-end, message-metadata, finish-step, finish, [DONE]`.
The adapter options are the same as for AG-UI (conversation_store, manage_message_history, and so on). Tool approval with sdk_version 6 is **UNVERIFIED**.

---

## 9. Error handling: do not leak exception text (verified p4 and p6)

By default a tool that raises `RuntimeError('secret db password=hunter2')` produces
`RUN_ERROR {"message":"secret db password=hunter2"}`. Override `on_error`:

```python
class SafeStream(AGUIEventStream):
    async def on_error(self, error: Exception) -> AsyncIterator[BaseEvent]:
        logging.getLogger('orange').exception('run failed', exc_info=error)
        self._error = True  # needed by this override on 2.76; RUN_ERROR is terminal in 2.78+
        msg = str(error) if isinstance(error, UserError) else f'Internal error ({type(error).__name__})'
        yield RunErrorEvent(message=msg, code='internal_error')
# -> {'type': 'RUN_ERROR', 'message': 'Internal error (RuntimeError)', 'code': 'internal_error'}
```
Wire it in through `build_event_stream()` as shown in 6.3. One combined `OrangeAGUIAdapter` should do both jobs.
Orange localizes protocol errors such as a bad resume payload. (2.78+) Its handler checks `ModelAPIError`
before `UserError` so an unsupported model feature gets `runtime.model_unavailable`.

---

## 10. Testing recipe (no API keys)

- Use `TestModel(custom_output_text=...)` for simple runs. It calls **every** tool once with generated arguments such as `{"query":"a"}`,
  and its tool-call ids look like `pyd_ai_tool_call_id__<tool_name>`.
- Use `FunctionModel(stream_function=async_gen)` for scripted turns. Yield either `str` chunks or
  `{0: DeltaToolCall(name=..., json_args=..., tool_call_id=...)}`, never both kinds in one response:
```python
async def stream_fn(messages: list[ModelMessage], info: AgentInfo):
    last = messages[-1]
    if any(isinstance(p, ToolReturnPart) for p in last.parts):
        yield 'done'
        return
    yield {0: DeltaToolCall(name='ask_user_question', json_args=json.dumps(q), tool_call_id='call_q1')}
```
- Parse the stream with `[json.loads(l[6:]) for l in r.text.splitlines() if l.startswith('data: ')]` (FastAPI `TestClient`).
- For end-to-end tests with the real JS client, run uvicorn and call `@ag-ui/client` from Node (p5). This works unchanged with `dispatch_request`.

---

## 11. Frontend: `@ag-ui/client` 1.0.5 API (verified by type-check and live round trip)

`npm i @ag-ui/client zod`. zod `^3.25.18 || ^4` is a **peer dependency** and validates every event. `@ag-ui/client` re-exports all of `@ag-ui/core`.

```ts
import { HttpAgent, buildResumeArray, randomUUID, type Message } from '@ag-ui/client';

const agent = new HttpAgent({ url: '/api/agui', threadId, headers?: {...}, initialMessages?, initialState?, fetch? });
agent.addMessage({ id: randomUUID(), role: 'user', content: 'hi' });       // or setMessages([...])
const { newMessages, result } = await agent.runAgent(
  { forwardedProps: { model: 'x' }, tools: [...], context: [...], resume?: ResumeEntry[] },   // all optional
  {                                                                                            // AgentSubscriber, all optional
    onTextMessageContentEvent: ({ event, textMessageBuffer }) => {...},
    onToolCallEndEvent: ({ event, toolCallName, toolCallArgs }) => {...},
    onStateSnapshotEvent: ({ event }) => {...},
    onCustomEvent: ({ event }) => {...},                 // event.name / event.value
    onRunFinishedEvent: ({ outcome, pendingToolCallIds, interrupts }) => {...},  // outcome: 'success'|'interrupt'|'cancelled'
    onRunErrorEvent: ({ event }) => {...},
    onMessagesChanged: ({ messages }) => {...},          // easiest hook for React state
    onStateChanged: ({ state }) => {...},
  },
);
agent.messages; agent.state; agent.pendingInterrupts; agent.isRunning;
agent.abortRun(); agent.subscribe(subscriber) /* -> {unsubscribe} */; agent.clone();
```

- `HttpAgent` sends `Content-Type: application/json` and `Accept: text/event-stream`, a fresh `runId`, and `protocolVersion: "1.0"`, along with the **full** `agent.messages`.
- Verified round trips against `AGUIAdapter`: plain text, AskUser pause and resume with a tool message, and approval interrupt and resume via `buildResumeArray`.
  After a successful resume, `pendingInterrupts` is `[]`. Plain-text `newMessages` looks like `[{"id":"...","role":"assistant","content":"Hello world"}]`.
- Other exports: `AbstractAgent` (custom transports), `Middleware` / `FunctionMiddleware` / `FilterToolCallsMiddleware` with `agent.use(...)`,
  `verifyEvents`, `parseSSEStream`, `getRunOutcome`, `isInterruptExpired`, `compactEvents`, and `AGUIEnforcementLimitError`
  (raised above 1,000,000 container entries per event; change the limit with `maxEnforcedEntries`).
- Bundle cost: adding `HttpAgent` grew a Vite build from 348 kB to 682 kB minified (+79 kB gzip), because it pulls in rxjs, protobuf, and
  the zod schemas. Load the chat route lazily (`React.lazy` or a dynamic `import()`).
- `abortRun()` and server-side `on_cancel` were **UNVERIFIED** (client disconnect was not exercised).

---

## 12. Web stack: current npm versions (queried with `npm view <pkg> version`, 2026-11-27)

| Package | Latest | Notes (peer and engine constraints, verified with `npm view`) |
|---|---|---|
| react / react-dom | 19.3.1 | |
| @types/react / @types/react-dom | 19.3.3 / 19.3.0 | |
| vite | 8.4.0 | Rolldown-based. Node `^20.19 \|\| >=22.12`. Chunk options live under `build.rolldownOptions`. |
| @vitejs/plugin-react | 6.3.0 | peer `vite ^8` |
| typescript | **7.0.2** (latest) | Native compiler. **Pin 5.9.3** (see section 0). 6.0.3 also exists but still breaks openapi-typescript. |
| react-intl | 12.2.2 | peer react >=18 |
| @formatjs/cli | 6.23.1 | |
| i18next | 27.2.10 | |
| react-i18next | 18.0.3 | peer `i18next >=27.0.1`, `typescript ^5\|\|^6\|\|^7`. Node >=22. |
| @tanstack/react-query | 5.108.4 | |
| react-router | **8.5.3** | peer react >=19.2.7. Node >=22.22.0. Exports `createBrowserRouter` and `RouterProvider` (verified build). |
| react-router-dom | 7.18.7 | v7 line only. **Do not use** with react-router 8. |
| @ag-ui/client / @ag-ui/core | 1.0.5 / 1.0.5 | peer zod `^3.25.18 \|\| ^4`. Matches the Python `ag-ui-protocol 1.0.0` (verified live). |
| zod | 4.6.7 | |
| vitest | 5.1.2 | peer `vite ^6\|\|^7\|\|^8`. Node `^22.12 \|\| ^24 \|\| >=26`. |
| @testing-library/react | 16.3.3 | **peer `@testing-library/dom ^10`, which you must install yourself** (10.4.2) |
| jsdom | 31.0.1 | Node `^22.22.2 \|\| ^24.15.0 \|\| >=26`. **Local Node 24.14.1 gives an EBADENGINE warning** (tests still passed). jsdom 30 has the same constraint, so upgrade Node to >=24.15. |
| openapi-typescript | 7.13.0 | **peer `typescript ^5.x`** |
| openapi-fetch | 0.17.0 | no peers |
| tailwindcss / @tailwindcss/vite | 4.3.5 / 4.3.5 | v4: no config file. CSS is `@import "tailwindcss";` and the plugin is `tailwindcss()` in vite.config. |
| eslint | 10.15.0 | flat config only. Node `^20.19 \|\| ^22.13 \|\| >=24`. |
| typescript-eslint | 8.74.0 | peer `eslint ^8.57\|\|^9\|\|^10`, **`typescript >=4.8.4 <6.1.0`** |
| eslint-plugin-react-hooks / @eslint/js / globals | 7.1.1 / 10.0.1 / 17.14.0 | |

### 12.1 Verified install and smoke test

Running `npm install` with every package above at the listed versions, except **typescript@5.9.3**, resolved with no peer conflicts
(only the jsdom EBADENGINE warning). With **typescript@7.0.2** it fails:
`ERESOLVE ... peer typescript@"^5.x" from openapi-typescript@7.13.0`.

With TS 5.9.3, these all passed on a minimal app (React 19, react-router 8 `createBrowserRouter`, react-query, Tailwind 4, and an `HttpAgent` import):
`vite build`, `vitest run` (jsdom and @testing-library/react), and `tsc --noEmit`.

OpenAPI flow (verified): FastAPI `app.openapi()` is written to `openapi.json`, then `npx openapi-typescript openapi.json -o src/api.d.ts`, then:
```ts
import createClient from 'openapi-fetch';
import type { paths } from './api';
const client = createClient<paths>({ baseUrl: '' });
const { data, error } = await client.GET('/api/papers/{paper_id}', { params: { path: { paper_id: id } } });
```
Python `int | None = None` becomes `year?: number | null`.

Minimal `vite.config.ts` that worked:
```ts
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
  test: { environment: 'jsdom' },   // for typed config use defineConfig from 'vitest/config'
});
```

---

## 13. Recommended wiring for Orange (summary)

1. Run one `POST /api/agui` route through an `OrangeAGUIAdapter` that combines the section 6.3 forwarding with the section 9 `on_error`.
   Pass per-request `deps=StateDeps(...)`, use `conversation_store=<SQLite store>` with `conversation_scope='local'`, and set `PYDANTIC_AI_NO_BANNER=1`.
2. Agent: `output_type=[..., DeferredToolRequests]` and `AskUser(answerer=None)`. Use `requires_approval=True` on destructive tools.
3. AskUser answers: prefer path 6.1 B (a server endpoint that validates with `ask_user_result` and resumes with `deferred_tool_results`),
   or validate the client's tool message before running. Approvals use `resume[]` with `int-<toolCallId>`.
4. Frontend: `HttpAgent` loaded lazily on the chat route. Drive React state from `onMessagesChanged` and `onStateChanged`, and detect
   `ask_user_question` tool calls through `pendingToolCallIds` (or the `orange.ask_user` CUSTOM event).
5. Reload a thread with `AGUIAdapter.dump_messages(conv.messages)` from a `GET /api/threads/{id}/messages` route, then call `agent.setMessages(...)`.
