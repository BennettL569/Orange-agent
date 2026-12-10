# Harness API notes (written for 0.76.0 / slim 2.76.0, Orange now pins slim 2.78.0 / harness 0.78.0)

Runtime used by the original probes on 2026-11-27: `pydantic-ai-slim==2.76.0`, `pydantic-ai-harness==0.76.0`, `dbos==3.7.0`, Python 3.12.
Each claim below comes from the installed source or READMEs, and most were confirmed by running a probe script
with `FunctionModel`/`TestModel` (there were no API keys). Probe scripts: `scratchpad/recon/harness/p01..p18_*.py`
(see the index at the end). Anything not run is marked **UNVERIFIED**.

---

## Changes up to 0.78.0 (checked against the installed source on 2026-12-10)

- (0.77+) `pydantic_ai_harness.conversation_store` ships `SqliteConversationStore`, `PostgresConversationStore`
  and `MongoConversationStore`. Orange continues to use its own SQLite store for chat history.
- (0.78+) `CurrentTime` is deprecated. Its new name and module are
  `pydantic_ai_harness.announce_current_time.AnnounceCurrentTime`.
- (0.77+) Skills skip missing directories by default. Section 3 describes how to inspect skipped skills and
  advice without running an agent.

## 0. Package-level facts and cross-cutting gotchas

- **Imports.** `pydantic_ai_harness/__init__.py` exposes every capability lazily (module `__getattr__` + `_LAZY_EXPORTS`).
  `from pydantic_ai_harness import AskUser, SubAgents, SubAgent, Skills, ModelRouter, ModelChoice, SpendLimits,
  Permissions, Goal, GoalVerifier, TrajectoryJudge, StepPersistence, DenyUnanswered, ReportRemainingBudget, Planning,
  Memory, SlidingWindowCompaction, TieredCompaction, SummarizingCompaction, ClearToolResults, ...` all work.
  Helper types (requests, events, stores) come only from the submodules, e.g. `pydantic_ai_harness.ask_user`.
- **Version.** The package has no `__version__`. Use `from pydantic_ai_harness._version import harness_version`.
  The original probe returned `'0.76.0'` from `harness_version()` (read from dist metadata, `'unknown'` if missing). It is private API.
- **Renamed modules (verified, p15).** These still import but emit `HarnessDeprecationWarning`:
  `pydantic_ai_harness.subagents` (now `sub_agents`), `pydantic_ai_harness.spend` (now `spend_limits`), and
  `pydantic_ai_harness.experimental.{planning,step_persistence,subagents,compaction,context,docs,dynamic_workflow,media,overflow,authoring}`.
  The `experimental.*` paths are shims: those capabilities graduated to stable modules.
- **Experimental status.** The only real experimental module is `pydantic_ai_harness.experimental.acp` (the Agent Client
  Protocol server). It calls `warn_experimental` and needs the `acp` package, which isn't installed. The only other
  experimental item is "Background compaction" inside `compaction` (`background_start`). Nothing Orange plans to use is
  experimental. The whole harness is 0.x, though: minor releases may break APIs, announced with deprecation warnings.
- **First-run banner.** The first `Agent` run can print an ASCII "observability: off" banner to stderr.
  Orange sets `PYDANTIC_AI_NO_BANNER=1` to suppress it.
- **FunctionModel needs `stream_function` once events are observed (verified, p03).** If any capability uses
  `@on_event(...)`, or an `event_stream_handler` is set, `agent.run()` streams its model requests, and a `FunctionModel`
  built without `stream_function` fails with
  `AssertionError: FunctionModel must receive a stream_function to support streamed requests`. In tests, use the `dual()` helper
  (`scratchpad/recon/harness/fm.py`): it builds both `function` and `stream_function` from one function.
- **Tool `ModelRetry` shape in 2.76 (verified).** A tool that raises `ModelRetry` shows up in history as
  `ToolReturnPart(outcome='retried', content=<message>)`, not as `RetryPromptPart`. A validation error from an output
  retry (for example from `Goal`) arrives as a `UserPromptPart` with `<pyai:retry_feedback>`. Code that parses history
  must handle both.
- **Attaching.** Every module here is an `AbstractCapability`: pass it in `Agent(..., capabilities=[...])`, or
  per run with `agent.run(..., capabilities=[...])`. Exceptions: `SubAgents(include_self=True)` must be bound on
  the `Agent`, and `SpendLimits` refuses `defer_loading=True`. Several capabilities have a default `id`
  (`'ask_user'`, `'sub_agents'`, `'goal'`, `'model_router'`, `'spend_limits'`, `'step_persistence'`, `'planning'`,
  `'memory'`). Two instances that share an `id` merge if they are identical and raise `UserError` if they differ.

---

## 1. `ask_user`: AskUser

```python
from pydantic_ai_harness import AskUser
from pydantic_ai_harness.ask_user import (
    TOOL_NAME,            # 'ask_user_question'
    AskUserRequest, AskUserResponse, AskUserAnswer, Question, QuestionOption,
    ask_user_result, check_response, DECLINED, TIMED_OUT,
    AskUserRequestedEvent, AskUserAnsweredEvent,
)
AskUser(*, answerer: Answerer | ContextAnswerer | TokenAnswerer | None,   # REQUIRED keyword, no default
        timeout: float | None = None, id='ask_user', description=None, defer_loading=False)
```

- It adds one tool, `ask_user_question(questions=[{header, question, options:[{label, description?}], multi_select?}])`.
  Limits: 1–10 questions, header ≤25 chars, 2–6 options, label ≤50 chars, no control or format characters. A call
  that breaks them goes back to the model as a validation retry. It also adds a short instruction about when to ask.
- **Answerer signature is picked by arity**: `async (request)`, `async (ctx, request)`, or
  `async (ctx, request, token) -> AskUserResponse | None`. With three positional parameters (the token form), returning
  `None` makes the run wait until `pydantic_ai.external_events.resolve_external_event(token, json_payload)` is called.
- Response forms: pick labels with `AskUserAnswer(header=..., selected=('Label',))`; give free text with
  `AskUserAnswer(header=..., custom_answer='...')`; decline with `AskUserResponse(cancelled=True)`, which sends
  `DECLINED` text to the model. A response that doesn't fit the request raises `ValueError` and fails the run.
- The model receives `{header: [labels]}` as a JSON tool result (verified: `{'Field': ['CS']}`).
- `timeout` (seconds) works only with an answerer. When it expires, the model gets the `TIMED_OUT` sentence and the run
  continues (verified). Passing both `answerer=None` and `timeout` raises `UserError` at construction (verified).

### Behaviour with `answerer=None`: run ends with `DeferredToolRequests` (verified p01, p02)

The agent's `output_type` must include `DeferredToolRequests`. The question is a deferred call with
`requests.kind(call_id) == 'question'`, and its metadata keys are `ask_user`, `questions` and `request_id`. It is **not**
an approval: `requests.approvals` is empty and the question is in `requests.calls`. To resume, start a new run with the
history and `DeferredToolResults(calls=...)`:

```python
agent = Agent(model, output_type=[str, DeferredToolRequests], capabilities=[AskUser(answerer=None)])
r = await agent.run('start')
assert isinstance(r.output, DeferredToolRequests)
pending = {c.tool_call_id: AskUserRequest.from_tool_call(c) for c in r.output.calls if c.tool_name == TOOL_NAME}
# ...persist r.all_messages() (ModelMessagesTypeAdapter.dump_json) + pending; show questions in UI...
resp = {cid: AskUserResponse(answers=(AskUserAnswer(header='Field', selected=('Mech Eng',)),)) for cid in pending}
calls = {cid: ask_user_result(req, resp[cid]) for cid, req in pending.items()}   # -> {'q1': {'Field': ['Mech Eng']}}
r2 = await agent.run(message_history=hist, deferred_tool_results=DeferredToolResults(calls=calls))
```

The message history survives a JSON round trip through `ModelMessagesTypeAdapter` (verified). With `answerer=None`,
`AskUserRequest.id` equals the `tool_call_id`, and `AskUserAnsweredEvent` doesn't fire.

### Durable execution: what actually happens (verified on DBOS, p02/p06; source `pydantic_ai/external_events.py`)

The answerer is never called inside the tool. The tool raises `CallDeferred(kind='question')`. Then
`AskUser.handle_deferred_tool_calls` calls the answerer through `wait_for_external_event(...)`. A durable run is wrapped
by `BaseDurabilityCapability.wrap_run`, which installs `_refuse_unsupported_external_events(engine_name)`. Only Temporal
(`TemporalDurability`) and AWS Lambda (`AWSLambdaDurability`) provide a real waiter.

| Engine and setup | Result |
|---|---|
| No durability, answerer set | Answerer runs in process; the run waits (verified) |
| `DBOSDurability`, `agent.run()` **outside** a `@DBOS.workflow` | Capability is transparent; answerer works (verified) |
| `DBOSDurability`, inside `@DBOS.workflow`, answerer set | **`UserError: DBOS does not support waiting for external events yet ... (pydantic-ai#12975)`**; the workflow fails (verified). Nothing suspends, nothing hangs |
| `DBOSDurability`, inside workflow, `answerer=None` | Run ends with `DeferredToolRequests`; the workflow returns normally. A **new** workflow resumes it with `DeferredToolResults` (verified) |
| Temporal / AWS Lambda | Answerer runs in a local activity or step and must return fast; use the token form for real humans. **UNVERIFIED** (not installed) |
| `wait_for_external_event` called inside a durable unit (a tool or step) | `UserError` (source) |

**Orange rule:** under DBOS, always use `AskUser(answerer=None)` and handle pause and resume in the app (FastAPI and CLI
loop). The same refusal hits any `HandleDeferredToolCalls` handler that takes a resume token, including
`permissions.approval_ask`. On DBOS, use a two-parameter handler or defer to the caller.

### "AskUser kills background tasks": what actually happens (verified p04/p05/p06/p18)

- **`SubAgents(task_control=TaskControl())` background tasks are cancelled silently** when the parent run ends with
  `DeferredToolRequests`, for example from a question with `answerer=None`. The cause is in
  `SubAgents.after_output_process`, which returns at once when the output is `DeferredToolRequests` and so doesn't wait
  for tasks. The run-owned `DelegationTasks` owner then closes, and `owner.opened()` cancels and drains its workers.
  The child's model call gets `CancelledError`, **no `TaskCancelledEvent` is emitted**, and the report is lost.
  This happens in a plain run (p04) and inside a DBOS workflow (p06, where DBOS logs
  `Asyncio task cancelled for workflow or step ... capability_step`).
  With an inline answerer the run finishes normally, waits for the task and gets its report (p04, scenario 2).
- **Workaround outside durable execution (verified, p05):** bind your own owner, and the task outlives the paused run.
  Its report arrives as a `TaskOutputPart` in the resumed run:
  ```python
  tasks = DelegationTasks(directory=Path('.task-history'))
  async with tasks.opened():
      with tasks.bind():
          r = await agent.run('go', conversation_id='c1', capabilities=[DelegationReports(tasks, conversation_id='c1')])
          ...  # later, resume with deferred_tool_results + the same DelegationReports
  ```
- **Under DBOS that workaround is forbidden.** `_require_durable_support` raises `UserError` for task control or
  `dynamic_agents` inside a bound `DelegationTasks` owner (source). Durable tasks also can't ask questions, take
  messages, or be resumed, and `auto_background_after` and `max_running_tasks` work only on Temporal. **Orange rule:** on
  DBOS, don't mix background delegation with deferred pauses. Use foreground delegation or wait for tasks before asking.
- **`BackgroundTools` is not affected (verified, p18).** A run waits for its background tools before it pauses on
  deferred calls, so the `DeferredToolRequests` output is delayed until the slowest tool finishes. Results are stored in
  history as `BackgroundToolResultPart`. With DBOS, put durable work in an explicit DBOS step (README; not run).

---

## 2. `sub_agents` vs `subagents`

`subagents` is a **deprecated alias** of `sub_agents`. Its names are the same objects (`a.SubAgents is b.SubAgents`), and
importing it warns. Always use `pydantic_ai_harness.sub_agents`.

```python
from pydantic_ai_harness import SubAgent, SubAgents
from pydantic_ai_harness.sub_agents import (ModelOption, TaskControl, DelegationTasks, DelegationReports,
    DelegationStartedEvent, DelegationFinishedEvent, TaskOutputPart, delegated_requests, delegated_results)

SubAgents(agents=(), models={}, agent_folders=None, agent_overrides={}, tool_resolver=None,
          forward_usage=True, shared_capabilities=(), event_stream_handler=None, tool_name='delegate_task',
          id='sub_agents', tool_retries=2, contain_errors=False, forward_deferred_calls=False,
          include_self=False, max_depth=3, task_control=None, dynamic_agents=None, workspace=None, workspace_resolver=None)
SubAgent(agent, name=None, description=None, models=None, usage_limits=None, timeout_seconds=None, max_calls=None,
         on_failure=None, contain_errors=None, on_model_error=None, read_only=False, resumable=True,
         can_ask_questions=True, keep_partial_output=False)
```

- One tool, `delegate_task(agent_name, task[, model])`. The roster and the model menu go in the instructions.
  A child agent needs `name=`, or a `SubAgent(name=...)`. Children get the parent's `deps` but **not** its tools.
- **Per-delegation model choice (verified, p03).** If `models={'fast': m1, 'deep': ModelOption(m2, description=..., settings=...)}`
  is set, the tool schema gets `model: enum['fast','deep']`. Resolution order: the key passed, else the delegate's first
  allowed key (`SubAgent(models=['fast'])` pins it), else the child's own model, else the parent's model. The menu
  appears in the instructions, for example `- deep (function:deep-m): hard reasoning`.
- **Caps (verified, p03/p17).**
  - `max_calls=2`: the third delegation returns `"Delegate budget for 'researcher' is exhausted for this run (2 call(s))..."`.
  - `timeout_seconds=0.3`: the child is cancelled and the model gets
    `"Sub-agent 'slowpoke' exceeded its 0.3s time budget..."`, with event outcome `timeout`.
  - `usage_limits=UsageLimits(request_limit=2)` gives the child **its own** accounting. Hitting it is a soft outcome:
    `"Sub-agent 'digger' reached its usage budget..."`. With `keep_partial_output=True` the child's last text is appended
    as `<partial_output>`. The child's usage is added to the parent's afterwards.
  - Without per-delegate `usage_limits`, the child shares the parent's usage, and a parent
    `UsageLimits(request_limit=4)` breach raises `UsageLimitExceeded` from the parent run (hard error).
  - An unknown `agent_name` is a `ModelRetry`, which shows up as `ToolReturnPart(outcome='retried')`.
- **Events (verified):** `DelegationStartedEvent(agent_name, task, model)` and
  `DelegationFinishedEvent(agent_name, outcome in ok|timeout|budget|failed|contained, output, usage, duration_ms)`.
  `usage` is set only when the child has separate accounting.
- **A child that ends with `DeferredToolRequests`** (approval or question) is a soft `failed` steering message by default.
  `forward_deferred_calls=True` sends the calls up to the caller, but is not allowed under durable execution.
  If `AskUser` is bound to the child agent with an answerer, it **can** prompt the user from inside the delegation.
- **`task_control=TaskControl(...)`** adds `background`/`resume` to `delegate_task`, plus `list_tasks`, `check_task`,
  `message_task`, `answer_task`, `cancel_task`, and `ask_parent` for children. Read section 1 before using it.
- **DBOS (verified, p16).** By default delegation runs inline in the parent workflow. If the child has its own
  `DBOSDurability`, a menu model must be registered with **the child's** `DBOSDurability(models={'deep': deep_model})`.
  Otherwise: `UserError: The model instance 'function:deep-m' was not registered with DBOSDurability`. A child with no
  durability works but isn't checkpointed. Running delegates as child workflows takes
  `SetToolMetadata(tools=['delegate_task'], dbos={'child_workflow': {}})`, which rules out `models`, `max_calls`,
  `shared_capabilities` and `include_self` (README; **UNVERIFIED**).

---

## 3. `skills`: Skills

```python
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness import Skills
Skills(directories: str | Path | Sequence[str | Path], *, include=None, exclude=None,
       missing_directories: 'error'|'skip' = 'skip', duplicate_names: 'error'|'keep_first' = 'error',
       unknown_names: 'error'|'skip' = 'error', workspace: WorkspaceBackend | None = None,
       scanner: ArtifactScanner | None = None, read_files: bool = False)
```

- (0.77+) `missing_directories` defaults to `'skip'`. Orange passes this explicitly.
- Each **immediate child directory** of a library that contains `SKILL.md` is one skill. Libraries are read at the start
  of **every run** from the run's workspace, or from `workspace=` (an app-shipped backend, so the agent needs no workspace).
  A run with neither fails at start.
- **Directory order is precedence order.** With `duplicate_names='keep_first'` the earlier directory wins, and the other
  copy is skipped with a `UserWarning` (verified). Byte-identical copies and symlinked libraries count once. `~` is not
  expanded.
- **Frontmatter** (YAML, needs PyYAML, which is installed):
  `description` (required, ≤1024 chars recommended), `name` (optional, **must equal the directory name**, otherwise the
  skill is skipped as `invalid`, verified), `when_to_use` (appended to the catalog entry), `disable-model-invocation: true`
  (hidden from the model but still in `load()`), `user-invocable`. Fields such as `model`, `allowed-tools`, `tools` and
  `hooks` are **accepted but ignored**, with one aggregated warning (verified). Names: lowercase letters and digits,
  single hyphens, ≤64 chars.
- **What the model gets (verified, p07):** a `load_capability(id: str)` tool. The argument is `id`, **not** `name`. With
  `read_files=True` it also gets `read_skill_file(skill, path, offset?)`, which refuses until the skill is loaded. The
  catalog goes in the instructions as `- name: description when_to_use`. Loading returns
  `"Capability 'x' loaded..."`, and the body arrives as a `<system><pyai:context id="capability:x"># Skill: x ...` user
  part on the next request.
- With `workspace=`, `${SKILL_DIR}` and `${CLAUDE_SKILL_DIR}` are **not** substituted and the directory isn't named,
  because the model's file tools don't work there. Skills don't run scripts.
- Host-side use (for a CLI `/skill`): `catalog = await skills.load(backend)`, then `catalog.skills` (`SkillDefinition`
  with `name`, `description`, `body`, `directory`, `model_invocable`, `user_invocable`) and `catalog.skipped`
  (`SkippedSkill.reason` in `invalid|duplicate_name|not_a_directory|skill_package|flagged|unreadable`).
  (0.77+) `SkipReason` includes `'unreadable'` for permission errors, and `SkillCatalog.advice` reports issues
  with loaded skills, such as overlong descriptions or unsupported frontmatter.
  `skill.render('args')` replaces `$ARGUMENTS` (verified).
- (0.75+) Skills below `'operator'` workspace authority are exposed through `list_skills` and `load_skill`.
  Orange's `LocalWorkspaceBackend` gives its skills operator authority, so the catalog flow above applies.
- (by 0.78; 0.71 had a private `_normalize_name`) The loader's name normalizer is the public
  `normalize_skill_name`. The `_loader.parse_skill(text, skill_file)` signature used in Orange's parity tests
  is unchanged.

```python
skills = Skills(['project', 'personal', 'missing'], workspace=LocalWorkspaceBackend(ROOT),
                missing_directories='skip', duplicate_names='keep_first', read_files=True)
agent = Agent(model, capabilities=[skills])
```

---

## 4. `model_router`: ModelRouter (harness), plus `SelectModel` (core)

```python
from pydantic_ai_harness import ModelRouter, ModelChoice        # also pydantic_ai_harness.model_router
ModelRouter(choices: Mapping[str, ModelChoice], router_model: Model | str, default: str,
            mode: 'once'|'per_step' = 'once', probability_threshold: float | None = None, *, id='model_router')
ModelChoice(model: Model | str, description: str)
from pydantic_ai.capabilities import SelectModel                 # core: SelectModel(selector)
```

- `ModelRouter` runs an internal agent named `model_router` on `router_model`. Its output tool is `final_result` with
  `{"choice": anyOf[const key + description]}` (verified). The pick sets the model for the run (`'once'`) or for each step
  (`'per_step'`). It works with **no model on the `Agent`** (verified).
- A router exception or invalid output falls back to `default` (verified with a raising router). A bad `default`, an empty
  menu or a bad threshold raises `UserError` at construction (verified). A `UserError` raised while routing propagates.
- **Cost:** the router request counts toward the run's `RunUsage` and `UsageLimits`. A one-step run reports
  `requests == 2` (verified). The router reads the **whole message history**, so in `'per_step'` mode pair it with
  compaction.
- `run(model=...)` and `agent.override(model=...)` **bypass** routing. Under `DBOSDurability`, the router call is a durable
  op, and every `ModelChoice` model instance must be registered in `DBOSDurability(models=...)` (README; **UNVERIFIED**).
- **`SelectModel` (core)** takes a plain function selector with no LLM call: `SelectModel(lambda ctx: ...)`, where `ctx` is
  a `ModelSelectionContext` with `run_step` (1-based), `model` (previous step's model), `messages`, `usage`, `retry` and
  `deps`. Verified: `run_step=1` gives `fast`, `run_step=2` gives `capable`. Orange can use it for rule-based routing.

---

## 5. `spend_limits`: SpendLimits (`spend` is a deprecated alias)

```python
from decimal import Decimal
from pydantic_ai_harness import SpendLimits
from pydantic_ai_harness.spend_limits import (Budget, SpendLimitExceeded, SpendRecordedEvent, UnpricedModelError,
    UnpricedModelWarning, InMemorySpendStore, RedisSpendStore, PostgresSpendStore, BatchSpendStore)
SpendLimits(budgets=(), store=InMemorySpendStore(), price: Callable[[ModelResponse], Decimal | None] | None = None,
            on_unpriced: 'zero'|'raise' = 'zero', expose_tools=False, clock=utc_now, *, id='spend_limits')
Budget(usd: Decimal | Callable[[ctx], Decimal|None] | None = None, tokens: int | Callable | None = None,
       window: 'run'|'conversation'|'day'|'month'|'total' = 'day', scope: Callable[[ctx], str] | None = None,
       warn_at: float | None = None, name='default', retain='window default')
```

- **How cost is computed (verified, p09).** Each response is priced **on its own**, after it returns, in
  `wrap_model_request`:
  1. `price(response)` is called first. A finite value ≥0 is the full price. A negative value, NaN or an exception raises
     `UserError`.
  2. If it returns `None` or `price` is unset, `ModelResponse.cost()` is used (the `genai-prices` registry, per-request
     tiers and cache pricing). Example: 1M input tokens of `claude-sonnet-4-5` in one request gives `6.0` (long-context tier).
  3. If the model is unknown (for example `TestModel`), the default `on_unpriced='zero'` records $0, increments
     `Spent.unpriced_requests` and emits `UnpricedModelWarning` once. `on_unpriced='raise'` raises
     `UnpricedModelError: No price for model test...` (verified).
  Orange runs local or custom-endpoint models, so **always pass `price=`** for those (or `on_unpriced='raise'`).
- **Gate semantics (verified).** `before_model_request` reads every window. Once a window is spent, the **next**
  request raises `SpendLimitExceeded`, which subclasses `UsageLimitExceeded`. The request that crosses the line still
  completes. Verified message: `Budget 'default' exhausted for this day: spent $0.26 of $0.25.`
- State **outlives runs** (no `for_run`): `day`, `month` and `total` windows accumulate across runs on the same instance
  and store. The default `InMemorySpendStore` is per process. Use `PostgresSpendStore(pool)` or `RedisSpendStore` to
  share a store between processes.
- `await limits.status()` lists budgets outside a run, **omitting** `run` and `conversation` windows and callable
  ceilings (verified). `await limits.exhausted()` **raises `UserError`** if any budget can't be read without a run
  context, for example a `window='run'` budget (verified gotcha). Pass `scope=` or call it inside a run.
- `SpendRecordedEvent(model, usage, usd, priced, budgets, failed_attempt)` fires after each priced response. Make
  listeners idempotent, since under durable execution an event can be delivered again.
- Durable: the clock read, store read and accrual are separate durable ops. `price`, `scope` and ceiling callables must be
  deterministic. For a cap on one run only, core `UsageLimits(cost_limit=...)` is enough.

```python
limits = SpendLimits(budgets=[Budget(usd=Decimal('0.05'), window='run', name='per_run'),
                              Budget(usd=Decimal('0.25'), window='day', warn_at=0.5)],
                     price=lambda resp: Decimal('0.02'))
agent = Agent(model, capabilities=[limits])
```

---

## 6. `permissions`: Permissions (modes plus allow/ask/deny rules)

```python
from pydantic_ai_harness import Permissions
from pydantic_ai_harness.permissions import (PermissionRule, PermissionDecision, PermissionRequest,
    approval_ask, ask_permissions, permission_requests, DEFAULT_ASK_COMMANDS)
Permissions(mode: 'full'|'auto'|'read-only' | Callable[[ctx], mode] = 'full', rules=[...], ask_commands=DEFAULT_ASK_COMMANDS, ...)
PermissionRule(action: 'allow'|'ask'|'deny', *, tools='all'|[names]|selector, args={name: glob}, command='git push', reason=None)
```

- **Modes apply only to `FileSystem` writes** (`write_file`, `edit_file`, `create_directory`, matched by tool kind) **and
  shell-command tools** (`code_arg_language='shell'`). `'full'` runs both, `'auto'` asks for commands that match
  `ask_commands`, and `'read-only'` asks for both. **Other tools always run unless a rule matches** (verified).
- A rule match takes priority over the mode. Among matching rules, `deny` beats `ask` beats `allow`.
- Verified with custom tools (p10):
  - A `deny` rule doesn't run the tool, and the model gets `ToolReturnPart(outcome='denied')` with
    `"A permission rule denied this tool call, so it did not run. Do not retry it. Reason: Never delete papers."`.
  - An `ask` rule on a non-file, non-shell tool raises a plain `ApprovalRequired`. The run ends with
    `DeferredToolRequests.approvals` set, and `metadata={'reason': 'Sensitive path.'}`.
  - `permission_requests(requests)` returns only file and command asks, so it is `[]` for custom tools.
  - Resuming with `DeferredToolResults(approvals={'d': False})` makes the model see `'The tool call was denied.'`.
- Handling asks inside the run: `HandleDeferredToolCalls(approval_ask(approver))`. That form takes a resume token, so it is
  **refused on DBOS** (see section 1). On DBOS, use `HandleDeferredToolCalls(lambda ctx, requests: ask_permissions(requests, approve))`
  (README; **UNVERIFIED**) or let the run defer to the caller. `remember=True` approvals last per `conversation_id`, in
  process.
- `mode` may be a callable that is read on every call, so the UI can switch modes in the middle of a run.

---

## 7. `goal`: Goal

```python
from pydantic_ai_harness import Goal, GoalVerifier
Goal(*, goal: str, verify: async (ctx, output) -> str | None = None, headless: bool = True, id='goal')
```

- **There is no done/continue/blocked verdict type.** The verifier returns `None` to accept or a non-empty string that
  names the gap. A gap becomes a `ModelRetry` (`"Goal not met: <goal>\nWhat remains: <gap>..."`), which reaches the model
  as `<pyai:retry_feedback>` (verified). A "blocked" result is up to the app: the model explains the blocker in its answer,
  and the verifier accepts or rejects that.
- Retries come out of `Agent(retries={'output': n})`. When they run out, the run raises
  `UnexpectedModelBehavior: Exceeded maximum output retries (n)` (verified). Without `verify`, `Goal` only adds the
  instruction text. With `headless=True`, the instructions say nobody can answer questions.
- Durable: `verify` is a durable op (`<agent>__capability__goal.verify`), so on replay the recorded verdict is reused.
  Keep output functions and verifiers idempotent.

```python
async def verify(ctx: RunContext[None], output: object) -> str | None:
    return None if '[1]' in str(output) else 'Every claim needs a numbered citation.'
agent = Agent(model, retries={'output': 3}, capabilities=[Goal(goal='Write a cited summary.', verify=verify)])
```

---

## 8. `trajectory_judge`: TrajectoryJudge

```python
from pydantic_ai_harness import TrajectoryJudge
from pydantic_ai_harness.trajectory_judge import AllGood, Steer
TrajectoryJudge(model=None | instructions=None | agent=Agent(..., output_type=[AllGood, Steer]),
                every: int = 10, window: int = 20_000, name=None, on_verdict=None, id=None)
```

- Every `every` model requests, the last `window` tokens of the transcript go to the judge. Its output tools are
  `final_result_AllGood` and `final_result_Steer` (verified). `Steer(message)` is enqueued and delivered on the next
  request as user-channel `<judge_feedback ref=...>` with a system note (verified: it arrived in request 3 with
  `every=2`). Outside durable execution it runs concurrently and never blocks the run. The judge's usage counts toward
  the run (verified: 5 requests = 4 worker + 1 judge).
- **Under durable execution (DBOS) an `id` is required**, otherwise `UserError` (source). The evaluation is then awaited
  inline and checkpointed. `on_verdict` runs again on replay.

---

## 9. `step_persistence`: StepPersistence

```python
from pydantic_ai_harness import StepPersistence
from pydantic_ai_harness.step_persistence import (SqliteStepStore, FileStepStore, InMemoryStepStore, PostgresStepStore,
    continue_run, fork_run, annotate_tool_effect)
StepPersistence(store=InMemoryStepStore(), agent_name=None, run_id=None, parent_run_id=None, metadata={},
                capture_frontier=False, *, id='step_persistence')
```

- It snapshots the message history at every settled step and on failure, plus an append-only event trail and a
  tool-effect ledger. Verified events: `run_started, model_request_started, model_request_completed,
  tool_call_started, tool_call_completed, ..., run_completed`. `continue_run(store, run_id=...)` returns
  `list[ModelMessage]` to pass as `message_history` (verified: equal to `all_messages()`).
  `store.list_unresolved_tool_effects(run_id=...)` lists side effects whose outcome is unknown.
- It does **not** restore capability state or workspace files. The README now points to core `ConversationStore`
  for chat sessions. Use `StepPersistence` for crash forensics and fork/continue. It composes with DBOS: its store calls
  are durable ops.
- Reusing an explicit `run_id` on one instance raises `ValueError`. `SqliteStepStore(database=path)` uses WAL mode.

---

## 10. Brief notes (one line each, all verified unless marked)

- **`DenyUnanswered()`** (`message=`, `question_message=`): inside the run, denies held approvals and answers deferred
  `AskUser` questions, so an unattended run finishes instead of pausing. Verified: the model sees
  `'No one is available to answer in this run; continue without the answer.'` and
  `'No one was available to approve it, so it did not run.'`. It is forwarded to inline `SubAgents` children.
- **`ReportRemainingBudget(spend_limits=limits)`** adds a request-scoped `<system>Budget remaining: - this run: 5 requests
  including this one, about 10k total tokens - today: $2.00</system>` part to every request. It only reports; it never
  enforces. It reads `RunContext.usage_limits` plus the given `SpendLimits` (verified).
- **`Planning(store=InMemoryPlanStore(), enable_subtasks=False, inject=True, ...)`** adds the tools `write_plan, read_plan,
  add_task, update_task_status, update_task_statuses, remove_task` (plus `add_subtask` and `set_dependency` with
  subtasks). Results end in a `<plan_reminder>` checklist, so the cached prefix stays stable. Stores: InMemory, Sqlite,
  Redis, Postgres. Plan events are available.
- **`Memory(store=InMemoryMemoryStore(), namespace='', inject_memory=True, max_tokens=2000, ...)`** adds the tools
  `write_memory(content, file='MEMORY.md', old_text=None)`, `read_memory`, `delete_memory` and `search_memory`. On the
  next run it injects a `<memory>` excerpt of `MEMORY.md` as user-role context. Stores: File, Sqlite, Postgres, InMemory.
  Use `namespace=lambda ctx: ctx.deps.user_id` to keep users apart.
- **Compaction** (`pydantic_ai_harness.compaction`): each strategy is a capability that rewrites history before a request,
  and the rewrite **persists** in the run's history. `SlidingWindowCompaction(max_messages|max_tokens|max_fraction,
  keep_messages=40)` drops old messages (verified to trim). `ClearToolResults` blanks old tool results.
  `SummarizingCompaction(model=...)` makes one LLM call. `TieredCompaction(tiers=[...], target_tokens=...)` runs cheap
  tiers first. `ClampOversizedMessages`, `DeduplicateFileReads`, `RelevanceCompaction`, `FallbackCompaction`,
  `CompactOnRequest` and `PruneToolResults` are model-driven or specialized variants. `WarnNearLimits` and
  `ReportContextUsage` never edit history. Tool calls stay paired with their returns. `pin()` protects content.
  Background compaction is experimental. (Only SlidingWindow was run.)

---

## 11. Orange integration checklist

1. Set `PYDANTIC_AI_NO_BANNER=1` in the CLI, server and tests. For test models, use `dual()` FunctionModels.
2. On DBOS, use `AskUser(answerer=None)` plus `output_type=[..., DeferredToolRequests]`. Persist `all_messages()` and the
   pending `AskUserRequest`s, then resume in a **new** workflow with `DeferredToolResults(calls=...)`.
   Never use an inline or token answerer inside `@DBOS.workflow`.
3. Don't combine `TaskControl` background delegation with deferred pauses on DBOS, because tasks are cancelled silently.
4. For per-delegation model choice under DBOS, register the menu models in every durable child's
   `DBOSDurability(models=...)` and in the parent's.
5. Always give `SpendLimits` a `price=` for unregistered or local models, and use `PostgresSpendStore` across processes.
   Don't call `exhausted()` without `scope=` when run or conversation windows exist.
6. Give `TrajectoryJudge` an explicit `id` when it runs under DBOS.

## Probe index (`/private/tmp/claude-501/-Volumes-CF700-Work-CC-Orange-agent/9299bf71-95a7-4efc-b7eb-fa827b914b4a/scratchpad/recon/harness/`)

`fm.py` (dual FunctionModel), `p01_ask_user.py`, `p02_ask_user_dbos.py`, `p03_sub_agents.py`,
`p04_bg_tasks_vs_ask_user.py`, `p05_bound_owner.py`, `p06_dbos_bg_tasks.py`, `p07_skills.py` (+ `skillsdemo/`),
`p08_model_router.py`, `p09_spend_limits.py`, `p10_permissions.py`, `p11_goal_judge.py`, `p12_deny_budget.py`,
`p13_step_persistence.py`, `p14_planning_memory_compaction.py`, `p14b_compaction_trigger.py`, `p15_imports.py`,
`p16_dbos_sub_agents.py <plain|unregistered|registered>`, `p17_sub_budget.py`, `p18_bgtools_ask_user.py`.
Run with `.../scratchpad/probe/bin/python <script>` from that directory.
