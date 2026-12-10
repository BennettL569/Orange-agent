# pydantic-ai core API notes (written for 2.76.0, Orange now pins slim 2.78.0 / harness 0.78.0)

Original probes on 2026-11-27 used the installed package (Python 3.12, `pydantic-ai-slim==2.76.0`, `genai-prices==0.2.5`,
`openai==3.60.0`, `anthropic==2.14.0`). Every snippet below comes from a probe script that ran
(scripts: `scratchpad/recon/pydantic-ai-core/p01..p17_*.py`). No LLM keys were used: all runs used
`TestModel` / `FunctionModel`. Network calls to real providers are **UNVERIFIED**. Only the constructors
and URL resolution were checked.

## Changes up to 2.78.0 (checked against the installed source on 2026-12-10)

- **Provider failures.** Orange maps an empty or invalid provider response, rejected request, or exhausted quota to
  `ModelUnavailable` with or without fallbacks. Section 11 lists which failures a job step can retry.
- **History and streaming.** (2.78+) `ModelResponse.request_timestamp` records when the request started and
  `duration` measures time to completion (to the last provider event for streams). Older history can omit both.
  Output tool calls and their returns carry `tool_kind='output'`. `AgentStreamEvent` includes
  `ModelResponseRejectedEvent` for a streamed response that was retried or replaced, and (2.77+)
  `CompactionStartEvent` / `CompactionEndEvent` for history compaction.
- **Provider settings and warnings.** (2.73+) Settings a Claude, Gemini or Grok model rejects can be dropped
  with a warning before sending. A deprecated model emits `DeprecatedModelWarning` (a `UserWarning`) per request.
  Examples include `claude-sonnet-4-5`, `claude-opus-4-5`, `gemini-2.5-pro`, `gemini-2.5-flash`, `gpt-5.1` and
  `o3` (the lists are `pydantic_ai.providers._model_deprecations`).
  (2.76+) An Anthropic output tool call cut off by the output-token limit raises `IncompleteToolCall`,
  which Orange maps to `OutputValidationFailed`.
- **gpt-oss prompt framing on every host.** (2.78+, #15427) `openai_model_profile` gives every model whose name
  starts with `gpt-oss` `supports_inline_system_prompts=False` and `default_framing_announcement='always'`,
  whatever the host (`profiles/openai.py`, the `if model_name.startswith('gpt-oss')` branch). So every request
  Orange sends to gpt-oss through `OllamaModel` or `OpenAICompatibleProvider` (Ollama, LM Studio, SiliconFlow,
  vLLM, OpenRouter) starts with an extra system message of about 130 words ("Mid-conversation system messages
  from the application arrive inside user turns as `<system>` blocks … They have system authority …"), and a
  later system prompt goes into the user turn as a `<system>` block. It applies to background `AgentRuntime`
  calls and the chat, also when there is no mid-conversation system prompt. Upstream added it because gpt-oss
  keeps to its system prompt more reliably with it, so Orange keeps the default. The opt-out is the model
  setting `framing_announcement='never'` (`ModelSettings`, per request or on the model); a wire probe on
  2026-12-10 showed it restores the 2.71 request (the instructions, then the user message). Orange does not
  expose model settings in `orange.toml`, so a change would go into `orange_runtime.models` for gpt-oss
  names. Every other request body Orange sends over an OpenAI-compatible host (DeepSeek, Moonshot, DashScope,
  Z.ai, Volcengine, SiliconFlow, OpenRouter, Ollama, vLLM, non-gpt-oss) was byte-identical between 2.71 and
  2.78 in that probe.

## 0. Surprises and breaking differences (read first)

1. **`result.usage` is a property**, not a method. `result.usage()` still works but emits a deprecation warning.
2. **`agent.run_stream_events()` is an async context manager**: `async with agent.run_stream_events(p) as events: async for ev in events`. A bare `async for` raises `TypeError`.
3. **A tool retry is no longer a `RetryPromptPart`** (that class is deprecated). Raising `ModelRetry` in a tool produces
   `ToolReturnPart(outcome='retried', retry=RetryInfo(...))`, and the model sees `{"error": "..."}`. Output-validation retries produce
   `RetryFeedbackPart`. Code that inspects history must check `ToolReturnPart.outcome`
   (`'success'|'failed'|'denied'|'interrupted'|'retried'`).
4. **`'openai:<model>'` resolves to `OpenAIResponsesModel` (the Responses API)**, not Chat Completions. Use
   `'openai-chat:<model>'` or `OpenAIChatModel(...)` for Chat Completions and for any OpenAI-compatible server.
5. **Cost is computed automatically**: `RunUsage.cost` / `RequestUsage.cost` is a `Decimal` in USD, or `None` when the model can't be priced.
   `UsageLimits(cost_limit=Decimal(...))` exists. genai-prices has **no Alibaba/DashScope prices**, so `cost` is `None` for `alibaba:` models.
6. **Built-in cancellation and timeouts**: `agent.run(..., timeout=s)` raises `RunTimedOut`, `cancellation_token=CancellationToken()` and `ctx.cancel()` raise `RunCancelled`,
   `Agent(tool_timeout=s)` turns a slow tool into a retried tool result. Both exceptions keep the partial history (`e.all_messages()`).
7. **Plain exceptions raised in a tool abort the run** (they propagate as-is). Use `ModelRetry` (retry) or `ToolFailed` (terminal, model sees it).
8. **`UsageLimits()` defaults to `request_limit=50`**. Long research loops need an explicit higher limit.
9. **A first-run banner prints to stderr**. Set `pydantic_ai.BANNER_ENABLED = False` (before the first run) or the env var `PYDANTIC_AI_NO_BANNER=1` in CLI/server.
10. V1 names are gone: `OpenAIModel`, `result_type=`, `pydantic_ai.usage.Usage`, `DeferredToolCalls`, and `cached_async_http_client` raise ImportError/TypeError with a migration hint.
11. New first-class concepts: **capabilities** (`capabilities=[...]`, which replaces most ad-hoc hooks), and **`Conversation`** (bundles history, usage and id between turns).

## 1. Import cheat sheet

```python
from pydantic_ai import (
    Agent, RunContext, Tool, ModelRetry, ToolFailed, UserError,
    ToolOutput, NativeOutput, PromptedOutput, TextOutput, StructuredDict,
    AgentRunResult, RunUsage, RequestUsage, UsageLimits, ModelSettings, AgentRetries,
    DeferredToolRequests, DeferredToolResults, ToolApproved, ToolDenied, ApprovalRequired, CallDeferred,
    CancellationToken, RunCancelled, RunTimedOut, UnexpectedModelBehavior, UsageLimitExceeded,
    ModelAPIError, ModelHTTPError, FallbackExceptionGroup, capture_run_messages,
    ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart,
    ModelMessagesTypeAdapter, Conversation, ConversationTypeAdapter,
    FunctionToolCallEvent, FunctionToolResultEvent, AgentRunResultEvent, PartDeltaEvent, FinalResultEvent,
    Embedder, EmbeddingResult, EmbeddingSettings, ToolDefinition,
)
from pydantic_ai.models.test import TestModel
from pydantic_ai.models.function import FunctionModel, AgentInfo, DeltaToolCall
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.capabilities import AbstractCapability, Capability, Hooks, ModelFallback, Toolset, ValidatedToolArgs
from pydantic_ai.models import ModelRequestContext, infer_model
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.embeddings import EmbeddingModel, TestEmbeddingModel
```

## 2. `Agent(...)` constructor

```python
Agent(
    model=None,              # Model | 'provider:name' str | None (then must pass model= per run)
    *,
    output_type=str,         # type | ToolOutput | NativeOutput | PromptedOutput | list[...] (union)
    instructions=None,       # str | callable(ctx)->str | list of those. Stored on ModelRequest.instructions, not as a part
    system_prompt=(),        # legacy-style static system prompts (prefer instructions)
    deps_type=object,
    name=None, description=None,
    model_settings=None,     # ModelSettings dict, or callable(ctx)->ModelSettings (evaluated before each request)
    retries=None,            # int (both budgets) | AgentRetries {'tools': n, 'output': m}. Default 1 each
    tools=(),                # plain funcs (takes_ctx inferred from first param annotation) or Tool(...)
    toolsets=None,
    defer_model_check=False, # True: don't resolve the model string / env keys until the first run
    end_strategy='graceful',
    metadata=None,
    tool_timeout=None,       # seconds, default for all tools
    max_concurrency=None,    # limit concurrent runs of this agent
    capabilities=None,       # list[AbstractCapability | callable(ctx)->capability]
)
```
- `Agent('deepseek:deepseek-chat')` with no `DEEPSEEK_API_KEY` raises `UserError` **at construction**. Use
  `defer_model_check=True` when the model is chosen later (or for tests with `override`).
- Decorators: `@agent.tool` (first param `RunContext`), `@agent.tool_plain`, `@agent.instructions`,
  `@agent.output_validator`, `@agent.system_prompt`, `@agent.toolset`, `@agent.on_event`. Decorators accept kwargs:
  `@agent.tool_plain(requires_approval=True)`, `@agent.tool(retries=3, timeout=30)`.

## 3. Running

Run methods share these kwargs: `user_prompt, output_type, conversation, message_history,
deferred_tool_results, conversation_id, run_id, model, instructions (additive), deps, model_settings, usage_limits,
cancellation_token, timeout, usage, metadata, retries, toolsets, capabilities (additive), event_stream_handler
(run / run_sync / run_stream only)`. (2.77+) Pass `compact=True` or `compact=CompactionOptions(...)` to
request history compaction before the first model request.

| method | returns | notes |
|---|---|---|
| `await agent.run(...)` | `AgentRunResult` | drives the graph to completion |
| `agent.run_sync(...)` | `AgentRunResult` | **raises `RuntimeError: This event loop is already running` inside a running loop** (FastAPI, Jupyter). Use `await agent.run` there |
| `async with agent.iter(...) as run` | `AgentRun` | `async for node in run`, or `run.next(node)`. `run.result` set at the end |
| `async with agent.run_stream(...) as res` | `StreamedRunResult` | **stops at the first final output**: tool calls after it are NOT executed |
| `async with agent.run_stream_events(...) as evs` | `AgentRunEvents` | runs to completion. The last event is `AgentRunResultEvent(result=...)` |

`AgentRunResult` attributes: `output, usage (property), response (last ModelResponse), all_messages(),
new_messages(), all_messages_json(), new_messages_json(), run_id, conversation_id, conversation, metadata, timestamp`.

```python
# p05_iter_stream.py (verified)
async with agent.iter('hello') as run:
    async for node in run:          # UserPromptNode, ModelRequestNode, CallToolsNode, ..., End
        print(type(node).__name__)
    print(run.result.output, run.usage)

async with agent.iter('hello') as run:          # manual stepping
    node = run.next_node
    while not Agent.is_end_node(node):
        node = await run.next(node)

async with agent.run_stream('hello') as res:
    async for chunk in res.stream_text(delta=True):   # stream_text(*, delta=False, debounce_by=0.1)
        ...
    final = await res.get_output()
async with Agent(TestModel(), output_type=Out).run_stream('x') as res:
    async for partial in res.stream_output(debounce_by=None):   # partial validated Out objects
        ...

async with agent.run_stream_events('hello') as events:          # NOTE: context manager
    async for ev in events:
        if isinstance(ev, AgentRunResultEvent):
            print(ev.result.output)
# event kinds seen: PartStartEvent, PartDeltaEvent, PartEndEvent, FunctionToolCallEvent,
# FunctionToolResultEvent, FinalResultEvent, AgentRunResultEvent

async def handler(ctx: RunContext, stream):                     # run(event_stream_handler=...)
    async for ev in stream:
        if isinstance(ev, FunctionToolCallEvent):   print(ev.part.tool_name, ev.part.args)
        elif isinstance(ev, FunctionToolResultEvent): print(ev.part.content)   # .part (ToolReturnPart), not .result
r = await agent.run('hello', event_stream_handler=handler)
```
For SSE to the web UI, prefer `run(event_stream_handler=...)` or `run_stream_events` (both run to completion) over `run_stream`.

## 4. Structured output

```python
# p03_output_tools.py: what the model sees per output spec (verified via FunctionModel AgentInfo)
Agent(m, output_type=Paper)                         # mode=tool, output tool 'final_result', text not allowed
Agent(m, output_type=ToolOutput(Paper, name='emit_paper', description='...', max_retries=None, strict=None))
Agent(m, output_type=NativeOutput(Paper))           # mode=native (provider JSON schema / response_format)
Agent(m, output_type=PromptedOutput(Paper))         # mode=prompted (schema in prompt, parse text JSON)
Agent(m, output_type=[Paper, str])                  # union: tool 'final_result' and text allowed
Agent(m, output_type=[str, DeferredToolRequests])   # required for approval or deferred tools (section 10)
agent.run_sync('go', output_type=Paper)             # per-run override. Not allowed if output validators exist
```
- `StructuredDict(json_schema, name=None, description=None)` gives a dict output from a raw JSON schema.
- `TextOutput(fn)` passes the text output through `fn(text)`.
- Output validator (verified: the first attempt was rejected and the second accepted):
```python
@b.output_validator
async def check_year(ctx: RunContext[None], out: Paper) -> Paper:
    if out.year < 1900:
        raise ModelRetry('year must be >= 1900')
    return out
```
- Exceeding the output budget raises `UnexpectedModelBehavior('Exceeded maximum output retries (1)')`.

## 5. Function tools

```python
# p03_output_tools.py (verified schema output)
def fetch(ctx: RunContext[None], doi: str, max_chars: int = 2000) -> str:
    """Fetch full text for a DOI.

    Args:
        doi: The DOI, e.g. 10.1000/xyz.
        max_chars: Truncate to this many chars.
    """
t = Tool(fetch, max_retries=3, timeout=30)     # t.takes_ctx == True (auto-detected)
t.tool_def.parameters_json_schema
# {"additionalProperties": false, "properties": {"doi": {"description": "The DOI, e.g. 10.1000/xyz.", "type": "string"},
#  "max_chars": {"default": 2000, "description": "Truncate to this many chars.", "type": "integer"}},
#  "required": ["doi"], "type": "object"}
t.tool_def.description == 'Fetch full text for a DOI.'   # param docs are moved into the schema
Tool(plain_fn, name='double')                             # takes_ctx False
```
`Tool(function, *, takes_ctx=None, max_retries=None, name=None, description=None, prepare=None, args_validator=None,
docstring_format='auto', require_parameter_descriptions=False, strict=None, sequential=False, requires_approval=False,
metadata=None, timeout=None, defer_loading=False, ...)`.

Errors inside tools (all verified):
| raised in tool | effect |
|---|---|
| `ModelRetry('msg')` | `ToolReturnPart(outcome='retried', content='msg')` goes to the model. Counts against `retries['tools']`. Exhausted: `UnexpectedModelBehavior("Tool 'x' exceeded max retries count of N")` |
| `ToolFailed('msg')` | `ToolReturnPart(outcome='failed')`. Does not consume the retry budget. The model adapts |
| any other exception | **propagates out of `agent.run`** and the run aborts |
| exceeds `timeout`/`tool_timeout` | `outcome='retried'`, content `'Timed out after 0.2 seconds.'` |

`ctx.retry` / `ctx.max_retries` are visible inside the tool (e.g. `(0,3),(1,3),(2,3),(3,3)` for `retries=3`).
`RunUsage.tool_calls` counts **successful** tool calls only. Sync tool functions are fine (run in a thread executor).

## 6. deps, RunContext, instructions

```python
@dataclass
class Deps: user: str
prod = Agent('openai:gpt-5.2', deps_type=Deps, defer_model_check=True, instructions='Static part.')
@prod.instructions
def who(ctx: RunContext[Deps]) -> str:
    return f'User is {ctx.deps.user}.'
# model sees: 'Static part.\n\nUser is alice.'
# run(instructions='Per-run extra.') -> 'Static part.\n\nPer-run extra.\n\nUser is bob.'
```
Useful `RunContext` fields: `deps, model, usage, usage_limits, deadline, prompt, messages, retry, max_retries,
tool_name, tool_call_id, tool_call_approved, run_step, run_id, conversation_id, metadata, model_settings`. Method: `ctx.cancel()`.

## 7. Models and providers

### Model strings (`infer_model`, verified offline)
| string | class | system |
|---|---|---|
| `openai:gpt-5.2` | **OpenAIResponsesModel** | openai |
| `openai-chat:gpt-4o` | OpenAIChatModel | openai |
| `openai-responses:...` | OpenAIResponsesModel | openai |
| `anthropic:claude-sonnet-4-5` | AnthropicModel | anthropic |
| `deepseek:deepseek-chat` | OpenAIChatModel | deepseek |
| `moonshotai:kimi-k2` | OpenAIChatModel | moonshotai |
| `alibaba:qwen-max` | OpenAIChatModel | alibaba |
| `zai:glm-4.6` | ZaiModel | zai |
| `ollama:qwen3:8b` | OllamaModel | ollama |
| `openrouter:anthropic/claude-sonnet-4.5` | OpenRouterModel | openrouter |
| `test` | TestModel | test |

Other OpenAI-chat-compatible prefixes: `azure, cerebras, crusoe, fireworks, github, github-copilot, heroku, litellm, meta,
nebius, otari, ovhcloud, sambanova, snowflake, stav, together, vercel, vllm`. Also `google, google-cloud, groq,
cohere, mistral, bedrock, huggingface, xai`.

### Provider classes (module `pydantic_ai.providers.<mod>`), env vars and defaults
| class | module | env key | default base_url |
|---|---|---|---|
| `OpenAIProvider(base_url=None, api_key=None, openai_client=None, http_client=None)` | `openai` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` | api.openai.com/v1 |
| `OpenAICompatibleProvider(name, *, base_url, api_key=None, http_client=None, profile=None)` | `openai_compatible` | none (never reads OPENAI_API_KEY) | required |
| `AnthropicProvider(*, api_key=None, base_url=None, http_client=None)` | `anthropic` | `ANTHROPIC_API_KEY` | api.anthropic.com |
| `DeepSeekProvider(*, api_key=None, base_url=None, ...)` | `deepseek` | `DEEPSEEK_API_KEY` | https://api.deepseek.com |
| `MoonshotAIProvider(*, api_key, base_url=None)` | `moonshotai` | `MOONSHOTAI_API_KEY`, `MOONSHOTAI_BASE_URL` | https://api.moonshot.ai/v1 (CN: `https://api.moonshot.cn/v1`) |
| `AlibabaProvider(*, api_key, base_url=None)` | `alibaba` | `ALIBABA_API_KEY` or `DASHSCOPE_API_KEY` | https://dashscope-intl.aliyuncs.com/compatible-mode/v1 (CN: `https://dashscope.aliyuncs.com/compatible-mode/v1`) |
| `ZaiProvider(*, api_key, base_url=None)` | `zai` | `ZAI_API_KEY` | https://api.z.ai/api/paas/v4 (CN bigmodel URL: pass `base_url`, UNVERIFIED) |
| `OllamaProvider(base_url=None, api_key=None)` | `ollama` | `OLLAMA_BASE_URL` (**required**), `OLLAMA_API_KEY` | none |
| `OpenRouterProvider(*, api_key=None, base_url=None, app_url=None, app_title=None)` | `openrouter` | `OPENROUTER_API_KEY` | https://openrouter.ai/api/v1 |

Also present: `AzureProvider, BedrockProvider, CerebrasProvider, CohereProvider, FireworksProvider, GitHubProvider, GoogleProvider,
GroqProvider, HuggingFaceProvider, LiteLLMProvider(api_key, api_base), MistralProvider, NebiusProvider, TogetherProvider,
VLLMProvider, XaiProvider, VoyageAIProvider, SentenceTransformersProvider`, and others.
There is **no `ZhipuProvider`, `QwenProvider`, or `DashScopeProvider`**. Use `ZaiProvider` and `AlibabaProvider`.

```python
# p07_build_models.py (constructed offline, verified .system / .base_url)
OpenAIChatModel('my-model', provider=OpenAIProvider(base_url='http://localhost:8000/v1', api_key='sk-x'))  # system='openai'
OpenAIChatModel('qwen3', provider=OpenAICompatibleProvider('mygw', base_url='https://gw.example/v1', api_key='k'))  # system='mygw'
AnthropicModel('claude-sonnet-4-5', provider=AnthropicProvider(api_key='x', base_url='https://proxy.example'))
OpenAIChatModel('deepseek-chat', provider=DeepSeekProvider(api_key='x'))
OpenAIChatModel('kimi-k2', provider=MoonshotAIProvider(api_key='x', base_url='https://api.moonshot.cn/v1'))
OpenAIChatModel('qwen-max', provider=AlibabaProvider(api_key='x', base_url='https://dashscope.aliyuncs.com/compatible-mode/v1'))
ZaiModel('glm-4.6', provider=ZaiProvider(api_key='x'))       # from pydantic_ai.models.zai (OpenAIChatModel also accepted)
OllamaModel('qwen3:8b', provider=OllamaProvider(base_url='http://localhost:11434/v1'))  # pydantic_ai.models.ollama
OpenRouterModel('anthropic/claude-sonnet-4.5', provider=OpenRouterProvider(api_key='x'))  # pydantic_ai.models.openrouter
```
- Model constructor: `OpenAIChatModel(model_name, *, provider='openai', profile=None, settings=None)`, and the same shape for `AnthropicModel`.
- For a generic OpenAI-compatible endpoint, prefer `OpenAICompatibleProvider(name, ...)`. `name` becomes `provider_name` in history and
  drives genai-prices lookup. `OpenAIProvider(base_url=...)` reports `system='openai'`.
- Per-run model override: `agent.run(..., model=TestModel())` or `model='anthropic:...'` (verified with `'test'`).
  A model-less `Agent()` raises `UserError('`model` must either be set on the agent or included when calling it.')`.

### ModelSettings keys (TypedDict)
`max_tokens, temperature, top_p, top_k, timeout, request_timeout, first_event_timeout, max_retries, parallel_tool_calls,
tool_choice, seed, presence_penalty, frequency_penalty, logit_bias, stop_sequences, extra_headers, thinking, citations,
cache, service_tier, extra_body`. Provider-specific keys are prefixed (`openai_*`, `anthropic_*`) in subclasses such as `OpenAIChatModelSettings`.
- `timeout`: per HTTP attempt (SDK level). `request_timeout`: pydantic-ai-enforced deadline across all SDK retries and stream reads.
  It raises `ModelRequestTimeout`. `first_event_timeout`: time to the first streamed event. `max_retries`: SDK retry count (default 2 for the OpenAI/Anthropic clients).
  Set it to 0 when DBOS or a FallbackModel owns retrying. (Docstring-sourced. Not exercised against a network.)
- `thinking`: `True|False|'minimal'|'low'|'medium'|'high'|'xhigh'|'max'` (unified).

## 8. Testing: TestModel and FunctionModel

`TestModel(*, call_tools='all'|list[str], custom_output_text=None, custom_output_args=None, seed=0, model_name='test')`
calls every tool once with schema-generated args (`'a'`, `0`, ...), then produces output. For `str` output the text is the JSON of the tool results
(e.g. `{"search":"res(a)"}`). For structured output it calls `final_result` with generated args (`Paper(title='a', year=0)`).
`TestModel(call_tools=[], custom_output_args={'title': 'T', 'year': 1999})` fixes the output.

`FunctionModel(function=None, *, stream_function=None, model_name=None, profile=None, settings=None)`. The function signature is
`(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse`. `AgentInfo` fields: `function_tools, allow_text_output,
output_tools, model_settings, model_request_parameters (.output_mode: 'tool'|'native'|'prompted'|'text'), instructions`.

**Verified: call a tool, then return structured output** (`p02_function_model.py`):
```python
class Answer(BaseModel):
    summary: str
    n_hits: int

def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    returns = [p for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
    if not returns:   # step 1: call our function tool
        return ModelResponse(parts=[ToolCallPart('search', {'query': 'graphene'}, tool_call_id='call_1')],
                             usage=RequestUsage(input_tokens=100, output_tokens=10))
    hits = returns[0].content   # step 2: final structured output via the output tool
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name,   # 'final_result'
                                             {'summary': f'found {len(hits)}', 'n_hits': len(hits)})],
                         usage=RequestUsage(input_tokens=150, output_tokens=20))

agent = Agent(FunctionModel(scripted), output_type=Answer)
@agent.tool_plain
def search(query: str) -> list[str]:
    """Search papers."""
    return [f'{query}-1', f'{query}-2', f'{query}-3']

r = agent.run_sync('find graphene papers')
# r.output == Answer(summary='found 3', n_hits=3)
# r.usage == RunUsage(input_tokens=250, output_tokens=30, requests=2, tool_calls=1); r.usage.total_tokens == 280
# history: Request[UserPrompt] > Response[ToolCall search] > Request[ToolReturn search]
#          > Response[ToolCall final_result] > Request[ToolReturn final_result]
```
- Text output: `ModelResponse(parts=[TextPart('hello world')])`.
- If you omit `usage=`, FunctionModel estimates tokens.
- **FunctionModel overwrites `response.model_name`** with its own (`'function:<fn>:'` by default). For priced fake responses, pass `FunctionModel(fn, model_name='gpt-4o')`.
- Streaming: `FunctionModel(stream_function=gen)` where `async def gen(messages, info)` yields `str` chunks or `{index: DeltaToolCall(name=..., json_args=...)}`.
- Simulating provider errors: raise `ModelHTTPError(status_code=503, model_name='primary', body='overloaded')` inside the function.
- Production agent in tests (verified):
```python
prod = Agent('openai:gpt-5.2', deps_type=Deps, defer_model_check=True)
with prod.override(model=FunctionModel(echo_instr)):    # override(name, deps, model, toolsets, tools, instructions, capabilities, model_settings, retries, ...)
    prod.run_sync('hello', deps=Deps('alice'))
```

## 9. Usage and cost

`RunUsage` fields: `requests, tool_calls, input_tokens, output_tokens, cache_write_tokens, cache_read_tokens,
cache_write_1h_tokens, output_reasoning_tokens, input_audio_tokens, cache_audio_read_tokens, output_audio_tokens, audio_seconds,
unmeasured_requests, details: dict[str,int], cost: Decimal|None`. Properties: `total_tokens` (= input + output), `cache_hit_ratio`.
`RunUsage` supports `+` and `-` (usage delta for a nested operation). `RequestUsage` has the same fields minus `requests/tool_calls`.

- Per-run total tokens: `result.usage.total_tokens`. Per request: `msg.usage` on each `ModelResponse`.
- Inside a tool: `ctx.usage` (live, shared). Pass `usage=ctx.usage` to a sub-agent run to accumulate into the parent run.
- **Cost (verified)**: after each response, pydantic-ai calls genai-prices with `(model_name, provider_url, provider_name)` and fills
  `response.usage.cost`. The run sums them:
```python
# p13_cost.py: FunctionModel(priced, model_name='gpt-4o'), response provider_name='openai', 1M in / 100k out
r.usage.cost            # Decimal('3.50')
r.response.cost()       # PriceCalculation: .total_price 3.50, .input_price 2.50, .output_price 1. Raises LookupError if unknown
from genai_prices import calc_price
calc_price(RequestUsage(input_tokens=1000, output_tokens=500), 'deepseek-chat', provider_id='deepseek').total_price  # 0.00082
```
  genai-prices provider ids include `anthropic, deepseek, moonshotai, openai, openrouter, zai, zhipuai, google, groq, mistral, ...`.
  **There is no `alibaba`/DashScope**, so keep a local fallback price table for Qwen. Unknown model leads to `cost=None` (never 0).
  `pydantic_ai.prices.update_in_background()` returns a `genai_prices.UpdatePrices`: it downloads fresh prices hourly. Call `.stop()` at shutdown. This needs the network (UNVERIFIED).
- `UsageLimits(*, cost_limit=None, request_limit=50, tool_calls_limit=None, input_tokens_limit=None, output_tokens_limit=None,
  total_tokens_limit=None, per_request_input_tokens_limit=None, count_tokens_before_request=False)`.
  Verified messages: `"The next request would exceed the request_limit of 1..."`, `"Exceeded the total_tokens_limit of 10 (total_tokens=53)..."`,
  ``"Exceeded the `cost_limit` of 1.00 (`usage.cost`=Decimal('3.50'))"``. A `cost_limit` on an unpriceable model emits a `CostNotFoundWarning`.
  `UsageLimitExceeded` does NOT carry the messages. Wrap the run in `with capture_run_messages() as msgs:` to keep them.

## 10. Deferred tools (human approval / external execution)

```python
# p09_deferred.py (verified)
agent = Agent(FunctionModel(model_fn), output_type=[str, DeferredToolRequests])   # REQUIRED, else UserError

@agent.tool_plain(requires_approval=True)
def delete_file(path: str) -> str: ...

@agent.tool
def run_job(ctx: RunContext[None], cmd: str) -> str:
    raise CallDeferred(metadata={'queue': 'hpc'})          # executed externally

@agent.tool
def write_note(ctx: RunContext[None], text: str) -> str:
    if not ctx.tool_call_approved:
        raise ApprovalRequired(metadata={'reason': 'writes to disk'})   # dynamic approval
    return f'wrote {text}'

r1 = agent.run_sync('do stuff')
out = r1.output                       # DeferredToolRequests
out.approvals  # [ToolCallPart write_note c3, ToolCallPart delete_file c1]
out.calls      # [ToolCallPart run_job c2]
out.metadata   # {'c2': {'queue': 'hpc'}, 'c3': {'reason': 'writes to disk'}}

results = DeferredToolResults()
results.approvals['c1'] = ToolDenied('user said no')      # or False
results.approvals['c3'] = True                            # or ToolApproved(override_args={...})
results.calls['c2'] = 'job finished: 42'                  # external result (or ModelRetry / ToolFailed)
r2 = agent.run_sync(message_history=r1.all_messages(), deferred_tool_results=results)
# model sees: delete_file[denied]=user said no; run_job[success]=job finished: 42; write_note[success]=wrote hi
```

## 11. Exceptions (hierarchy verified)

- `AgentRunError(RuntimeError)` is the base of: `UnexpectedModelBehavior`, `UsageLimitExceeded`, `RunCancelled`, `ModelAPIError`.
- `UnexpectedModelBehavior` subclasses: `OutputTokenLimitExceeded` (with subclass `IncompleteToolCall`) and `ContentFilterError`.
- `ModelAPIError` subclasses: `ModelHTTPError(status_code, model_name, body)`, `ModelRateLimitError`, `ModelServerError`,
  `ModelConnectionError` (with subclass `ModelTimeoutError`), `ModelRequestTimeout` (from `request_timeout`), `ModelRequestRejectedError`
  (subclasses `ModelAuthenticationError` and `ModelContextWindowExceededError`), `ModelQuotaExceededError`, `ModelUnavailableError`, `ModelOverloadedError`, `ModelNotFoundError`.
  HTTP errors can also carry a category. Orange treats a plain HTTP 429 or one categorized as `ModelRateLimitError`
  as transient. An explicit `ModelQuotaExceededError` (including HTTP 429 for exhausted credits) is permanent.
  For every other `ModelHTTPError`, Orange checks the status against `TRANSIENT_HTTP_STATUS`.
- (2.75+) `ModelEmptyResponseError` and `ModelInvalidResponseError` both inherit from `ModelAPIError` and
  `UnexpectedModelBehavior`. `FallbackModel` tries the next model on either. Orange checks `ModelAPIError` first
  and maps both to `ModelUnavailable`. An empty response is transient, as are connection errors and timeouts.
  A response that violates the provider's API schema is permanent. Exhausting the agent's output-validation
  retries still raises `OutputValidationFailed`.
- (2.76+) `ModelSchemaTooComplexError` is a `ModelRequestRejectedError`. (2.77+) `OpenAIChatModel` can raise
  `ModelRequestRejectedError` before sending GPT-5.4/5.6 requests that combine tools with reasoning.
  (2.78+) `ModelFeatureUnsupportedError(ModelRequestRejectedError, UserError)` signals a pre-send profile
  mismatch, such as a model without tool support receiving Orange's output tool. Orange marks non-HTTP
  rejections as permanent. `FallbackModel` advances to the next model and raises `FallbackExceptionGroup`
  if all are incapable. Orange maps the group to `ModelUnavailable` and sets `details["transient"]`
  to true only when every underlying error is transient.
- `RunTimedOut(RunCancelled, TimeoutError)`. `FallbackExceptionGroup(ExceptionGroup)`.
- `UserError(RuntimeError)` signals developer mistakes. `ModelRetry`, `ToolFailed`, `CallDeferred`, `ApprovalRequired` are control flow, raised by your code.

## 12. Capabilities (custom behaviour, hooks, tools)

Base class: `pydantic_ai.capabilities.AbstractCapability[DepsT]` (it is a dataclass, so subclass it with `@dataclass`). Fields: `id=None`,
`description=None`, `defer_loading=False`. Pass instances via `Agent(capabilities=[...])` or per run with `run(capabilities=[...])`.

Static contributions (collected at agent construction): `get_instructions()`, `get_toolset()`, `get_native_tools()`,
`get_model_settings()`, `get_model()`, `get_wrapper_toolset(toolset)`, `get_wrapper_model(model)`.
Per-run: `async for_run(ctx) -> capability` (return a fresh copy for per-run state).
Async hooks (all optional):
- run: `before_run(ctx)`, `after_run(ctx, *, result)`, `wrap_run(ctx, *, handler)`, `on_run_error(ctx, *, error)`
- node: `before_node_run`, `after_node_run`, `wrap_node_run`, `on_node_run_error`
- model: `before_model_request(ctx, request_context)` (once per step), `prepare_model_request(ctx, request_context)` (per attempt),
  `after_model_request(ctx, *, request_context, response)`, `wrap_model_request(ctx, *, request_context, handler)`, `on_model_request_error`
- tools: `prepare_tools(ctx, tool_defs) -> tool_defs`, `before/after/wrap/on_*_tool_validate`,
  `before_tool_execute(ctx, *, call, tool_def, args)`, `after_tool_execute(ctx, *, call, tool_def, args, result)`,
  `wrap_tool_execute(ctx, *, call, tool_def, args, handler)`, `on_tool_execute_error`
- output: `before/after/wrap/on_*_output_validate`, `before/after/wrap/on_*_output_process`, `prepare_output_tools`
- events: `on_event(ctx, *, event)`, `wrap_run_event_stream`. Deferred: `handle_deferred_tool_calls`.
`ModelRequestContext` fields: `model, messages, model_settings, model_request_parameters, model_id, streaming, attempt`.
Raise `ModelRetry` in `after_model_request` or `after_tool_execute` to reject. Raise `ApprovalRequired`/`CallDeferred` in `before_tool_execute` to defer.

```python
# p10_capability.py (verified hook order shown below)
@dataclass
class AuditCapability(AbstractCapability[Any]):
    log: list[str] = field(default_factory=list)
    def get_instructions(self): return 'Always cite sources.'            # appended after agent instructions
    def get_toolset(self): return FunctionToolset([lit_search])           # attach tools
    def get_model_settings(self): return {'temperature': 0.1}
    async def before_run(self, ctx): self.log.append('before_run')
    async def after_run(self, ctx, *, result): return result
    async def before_model_request(self, ctx, request_context: ModelRequestContext): return request_context
    async def before_tool_execute(self, ctx, *, call, tool_def, args: ValidatedToolArgs): return args
    async def after_tool_execute(self, ctx, *, call, tool_def, args, result): return result
    async def wrap_tool_execute(self, ctx, *, call, tool_def, args, handler):
        try: return await handler(args)
        finally: ...
# order: before_run > before_model_request(step=1) > wrap_tool_execute enter > before_tool_execute
#        > after_tool_execute > wrap exit > before_model_request(step=2) > after_run
# model saw instructions 'Base instructions.\n\nAlways cite sources.' and settings {'temperature': 0.1}
```
- No-subclass bundle: `Capability(instructions='...', tools=[fn], toolsets=None, id='summarizer', description=None, defer_loading=False)`.
  Also `Toolset(toolset)`.
- Decorator style: `hooks = Hooks()` then `@hooks.on.before_tool_execute async def f(ctx, *, call, tool_def, args): return args`.
- **The capability instance is shared across runs.** Mutable state on `self` leaks between concurrent runs unless you
  override `for_run`. Verified pattern (two concurrent runs each counted 1, agent-level instance stayed 0):
```python
async def for_run(self, ctx): return dataclasses.replace(self, calls=0)
async def prepare_tools(self, ctx, tool_defs): return [t for t in tool_defs if not t.name.startswith('danger_')]
```
- Built-ins worth knowing: `ModelFallback`, `RetryOnModelErrors(retry_on=..., max_attempts=3, initial_delay=1.0, max_delay=30.0)`,
  `PrepareTools`, `ProcessHistory`, `Thinking`, `WebSearch`, `WebFetch`, `MCP`, `ToolSearch`, `Caching`, `Instrumentation`, `HandleDeferredToolCalls`.

## 13. FallbackModel / ModelFallback

```python
# p11_fallback.py (verified)
FallbackModel(default_model, *fallback_models, fallback_on=(ModelAPIError,))   # tuple of exc types | callable(exc) | callable(ModelResponse)->bool
r = Agent(FallbackModel(primary, backup)).run_sync('hi')
r.response.model_name        # 'backup'
r.response.failed_attempts   # [ModelRequestAttempt(model_name='primary', ...)]
# all fail -> FallbackExceptionGroup with .exceptions == [ModelHTTPError, ModelHTTPError]
Agent(primary, capabilities=[ModelFallback(backup)])   # capability form. Default fallback_on also covers
                                                       # ContentFilterError and OutputTokenLimitExceeded. sticky=False
```
(2.78+) `RunUsage` includes tokens and cost from a streamed attempt the provider billed before it failed.
Failed fallback attempts do not increment `RunUsage.requests`. (2.77+) Reading `FallbackModel.profile` raises
an exception catchable as both `UserError` and `NotImplementedError`. Inspect the individual models' profiles.

## 14. Embeddings

```python
# p12_embeddings.py (verified)
e = Embedder(TestEmbeddingModel(dimensions=4))   # Embedder(model, *, settings=None, defer_model_check=True, instrument=None)
r = await e.embed_documents(['doc one', 'doc two'])   # also embed_query(str|list), embed(inputs, input_type='query'|'document')
r.embeddings      # [[1.0,1.0,1.0,1.0], [1.0,...]]  <- TestEmbeddingModel returns ALL 1.0 (useless for similarity tests)
r.usage           # RequestUsage(input_tokens=4)
r[0], r['doc two']   # index by position or by input text
Embedder(...).embed_query_sync('x')   # *_sync variants exist; also max_input_tokens(), count_tokens()
prod = Embedder('openai:text-embedding-3-small')   # defer_model_check=True by default, so no key is needed until use
with prod.override(model=TestEmbeddingModel(dimensions=2)): ...
OpenAIEmbeddingModel('bge-m3', provider=OpenAIProvider(base_url='http://localhost:11434/v1', api_key='x'))  # pydantic_ai.embeddings.openai
```
String prefixes resolve to `OpenAIEmbeddingModel` for every OpenAI-compatible provider (`alibaba:text-embedding-v3`, `ollama:nomic-embed-text`, and
`zai:embedding-3` were verified to construct). Others: `cohere:`, `bedrock:`, `google:`, `voyageai:`, `sentence-transformers:` (local, needs the extra package).
`EmbeddingSettings` keys: `dimensions`, `truncate`, and others. `EmbeddingResult(embeddings, *, inputs, input_type, model_name, provider_name, usage=..., ...)`,
with `.cost()`.

Content-dependent fake for tests (verified):
```python
class HashEmbeddingModel(EmbeddingModel):
    def __init__(self, dims=16): super().__init__(); self.dims = dims
    @property
    def model_name(self): return 'hash'
    @property
    def system(self): return 'fake'
    async def embed(self, inputs, *, input_type, settings=None) -> EmbeddingResult:
        inputs, settings = self.prepare_embed(inputs, settings)
        vecs = [[b / 255 for b in hashlib.sha256(t.encode()).digest()[: self.dims]] for t in inputs]
        return EmbeddingResult(vecs, inputs=inputs, input_type=input_type, model_name=self.model_name,
                               provider_name=self.system, usage=RequestUsage(input_tokens=sum(len(t.split()) for t in inputs)))
```

## 15. Cancellation and timeouts (all verified, `p08_cancel_limits.py`)

| mechanism | raises | history kept |
|---|---|---|
| `await agent.run(p, timeout=0.3)` | `RunTimedOut` (is a `RunCancelled` and a `TimeoutError`) | `e.all_messages()`. Unfinished tool calls get `outcome='interrupted'` on resume |
| `tok = CancellationToken(); run(..., cancellation_token=tok)`, then `tok.cancel()` from another task or thread | `RunCancelled` | `e.all_messages()`, `e.usage` |
| `ctx.cancel()` inside a tool | `RunCancelled('The agent run was cancelled.')` | yes |
| `task.cancel()` on the task running `agent.run` | `asyncio.CancelledError` (never translated) | not via the exception. Use `capture_run_messages` |
| `async with asyncio.timeout(s): await agent.run(...)` | `TimeoutError` | same as above |
| `Agent(tool_timeout=s)` / `Tool(timeout=s)` | none: the tool result is `outcome='retried'`, `'Timed out after s seconds.'` | n/a |
| `ModelSettings(request_timeout=s)` | `ModelRequestTimeout` (FallbackModel falls back on it) | UNVERIFIED (no network) |

- `ctx.deadline` (datetime UTC) is set inside tools when `timeout=` is used. Nested runs started from a tool inherit the deadline (they can shorten it, not extend it).
- **A `CancellationToken` is single-use**: create a fresh one per run. A cancelled token stops the next run from starting.
- Cancellation is terminal. Capability `wrap_run` sees `CancelledError` and can clean up but cannot recover.
- To resume after `RunCancelled`: `agent.run(new_prompt_or_None, message_history=e.all_messages())`.

## 16. Persisting conversations

```python
# p14_misc.py / p15_conversation.py (verified)
blob = r1.all_messages_json()                               # bytes
hist = ModelMessagesTypeAdapter.validate_json(blob)
r2 = agent.run_sync('again', message_history=hist)          # new_messages() == 2, all_messages() == 4
# or the newer bundle (history + cumulative usage + conversation_id):
r2 = agent.run_sync('turn 2', conversation=r1.conversation) # same conversation_id; conversation.usage accumulates
blob = ConversationTypeAdapter.dump_json(r2.conversation); conv = ConversationTypeAdapter.validate_json(blob)
```
`Conversation` fields: `conversation_id, messages, usage, new_message_index, deferred_tool_requests, revision`.
Passing both `conversation=` and `message_history=` raises `UserError`. `ModelRequest` carries `instructions`, `run_id`, `conversation_id`,
and `state`. Instructions are stored on the request, not as a `SystemPromptPart`.

## 17. Misc gotchas

- Banner goes to stderr on the first run: `import pydantic_ai; pydantic_ai.BANNER_ENABLED = False` or `PYDANTIC_AI_NO_BANNER=1`.
- `run_sync` cannot be called from inside an event loop (FastAPI handlers, Typer commands that already use `asyncio.run`).
- `retries` default is 1 (tools and output). `retries={'tools': 2, 'output': 1}` was verified (tool budget 2).
- `TestModel` with `output_type=str` returns a JSON string of tool results, not prose. Don't assert on natural text.
- `ModelResponse.failed_attempts` lists fallback or retry attempts.
- `OpenAICompatibleProvider` never reads `OPENAI_API_KEY`, so an OpenAI key can't leak to a third-party endpoint. `OpenAIProvider(base_url=...)` does read it.

## 18. UNVERIFIED (not run)

- Any real network call: provider auth, actual `NativeOutput` support per provider (DeepSeek, Moonshot, DashScope and Zai JSON-schema support),
  `request_timeout` / `first_event_timeout` behaviour, SDK `max_retries`, `prices.update_in_background()`.
- Zhipu mainland endpoint (`https://open.bigmodel.cn/api/paas/v4`) via `ZaiProvider(base_url=...)`, and genai-prices `zhipuai` vs `zai` id matching for it.
- `max_concurrency`, `Agent.from_spec`/`AgentSpec`, workspace, realtime, MCP, and native tools (`WebSearch` etc.) were not exercised.
