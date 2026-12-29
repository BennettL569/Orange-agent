# Model calls: rate limits, metering, provenance, the request cache, task routing

Plan references: §5.5 (machine-level scheduling: per-provider limits shared by workspaces), §5.7
(routing task → project → app), §5.9 (every call in the cost ledger), §5.20 (call provenance),
§5.1 (`.orange-cache/llm`), §5.14 item 3 and D5 constraint 5 (record / replay of LLM answers for
evaluations).

## 1. The stack

```
background jobs   MeteredRuntime ─▶ AgentContextRuntime ─▶ CachingRuntime (only with ORANGE_LLM_CACHE) ─▶ PydanticAIRuntime
                  (orange_core.budget)  (orange_core.agent_context) (orange_core.llm_cache)           (orange_runtime.runtime)
web chat          build_chat_agent(meter=RequestMeter) ─▶ MeteredChatModel ─▶ RateLimitedModel ─▶ provider
                  (orange_runtime.chat)                                       (orange_runtime.limits)
```

`AgentContextRuntime` adds the project briefing and the stage's skills (and the `load_skill` tool) to the
call *above* the cache, so they are part of the request key (§4): editing `ORANGE.md`,
the memory or a skill changes the key of every request that carries them, and a `replay` recording made
before the edit misses with `runtime.cache_miss`. The meter sees what it added in the result's metadata
(`context.briefing` / `context.skills`, and `added_tools` merged into `params.tools`).

`pydantic_ai` is imported only in `orange_runtime` (import-linter contract). `orange_core` sees
`AgentRuntime`, `AgentCall`, `AgentResult` and the `RequestMeter` duck type; the chat model wrapper
lives in the runtime package.

## 2. Per-provider rate limits (`orange_runtime/limits.py`)

* `[providers.<id>] max_concurrent` (default `DEFAULT_PROVIDER_MAX_CONCURRENT` = 8) and
  `requests_per_minute` (default: none) in `config.toml`; `ResolvedProvider` carries both, and
  `GET /providers` reports them.
* One `ProviderLimiterRegistry` per process (`global_provider_limiters()`), keyed by provider id.
  `PydanticAIRuntime` (one per server, all workspaces), the embedding client (`PydanticAIEmbedder` and
  the vector-size probe `probe_dimensions`), the rerank client (`HttpReranker`) and the chat model all
  take their slot there, so the limit is shared by every workspace, job, chat turn and knowledge search.
* `rate_limited(model, provider, registry)` wraps a pydantic-ai model in `RateLimitedModel`; a slot is
  held for the duration of one model request (streams included). The limits are re-applied every
  time a model is obtained, so `orange config set --app providers.<id>.max_concurrent N` takes
  effect on the next call. The wrapper does not change the model fingerprint used by the agent cache.
* Waiters are FIFO, cancellation-safe and served across threads / event loops (DBOS workflow threads
  and the web server loop). The wait counts toward the call's `timeout_s`; a wait over
  `SLOW_WAIT_S` is logged at INFO.

## 3. Metering and provenance

Every charge (`budget.charged`, `ChargeData`) now also records:

| field | what |
|---|---|
| `prompt_ref` | `<prompt id>@<version>#<hash>` of the versioned prompt (unchanged, now also for chat: `orchestrator.chat@1#…`) |
| `params` | the call parameters that shape the answer, from `budget.metered.call_params`: `output_language`, `temperature`, `max_output_tokens`, `max_requests`, `fallbacks`, `tools` (sorted names of every tool the model was offered, `load_skill` added by `AgentContextRuntime` included), `allow_needs_input`; empty / default values are left out (`clean_params`) |
| `context` | what was added to the instructions: `briefing` (sources and SHA-256 of `ORANGE.md` / memory) and, for background calls, `skills` (name, layer, hash, inlined or offered) |
| `cached` | `true` when the answer came from the LLM request cache (cost 0, `requests` 0) |
| `conversation_id` | the chat thread (AG-UI `threadId`), for chat charges |

**Chat (`routes/chat.py`).** The orchestrator instructions are the versioned prompt
`content/prompts/orchestrator/chat.md` (`orchestrator.chat`), loaded through the workspace's
`PromptRegistry`. Each turn builds a `RequestMeter` (`orange_core.budget.meter`) with stage `chat`,
role `orchestrator`, the prompt ref, the params, the briefing's provenance (`context`) and the
conversation id. Before the agent runs,
`meter.check(*plan.models)` checks prices, the project budget and read-only mode (422 `budget.price_unknown`,
402 `budget.exceeded` or 423 before any model call). `MeteredChatModel` then checks before every model request and charges after it with
the request's own usage and duration. A stream that is abandoned or fails after it was opened is
charged synchronously with what it consumed (the provider bills it anyway). A turn is limited to
`CHAT_MAX_REQUESTS_PER_TURN` (50) model requests.

### Provider prices and relays

The ledger, discovery results and model pickers use `ModelCatalog.price_info`. Rates are USD per
million tokens. In descending priority, use the merged `[[models]]` cost in `models.toml`, the
exact `[providers.<id>.model_prices]` entry, then the preset's catalog price. For a configured
remote provider without a preset, look up a vendor reference instead. Only catalog and reference
rates take `price_multiplier` (0–1000, default 1). Local models without a price cost zero.
An explicit zero multiplier can also mark an unlisted model free. Convert CNY prices at the
project's `BudgetSection.usd_to_cny`, or its default for workspace-independent views.
Cache read and write rates default to the input rate. Editing refuses a new or changed price whose
`cache_read` exceeds `input` (a hand-written one in `config.toml` still loads), and does not carry a
stored cache rate over to another currency. Editing
only `input` and `output` for a model keeps stored `cache_read` / `cache_write` rates unless they
are explicitly set to `null` or the model entry is cleared.

`reference_price` searches nonzero snapshot entries by the whole ID, then the component after the
last slash, ignoring case and treating dots and dashes alike. Prefer vendors whose preset declares
the model's family, then the largest input plus output rate. Suffixes remain significant.
This lookup never changes routing, pinning or the identifier on the wire.

An explicit price takes precedence over reported `usage.cost_usd`. It also covers the exact snapshot
that routing puts in place of an alias. A multiplier applies to the listed or the reported cost,
whichever is higher (the runtime knows long-context surcharges). Otherwise the runtime's reported
cost wins, except a reported zero for used tokens that have a listed price. Token-derived costs carry
`cost_estimated=true`.

Some relays leave token counts out or send zeros. `orange_runtime/usage.py` then counts the missing
side from the text (one token per CJK character, one per three other characters) and sets
`Usage.estimated`, in the ledger `usage_estimated`. Hidden reasoning tokens cannot be counted. A
structured call that fails after it used tokens is charged with `failed=true`. A timeout, a stop or an
unreadable answer counts the text that was sent. When a fallback takes over during a call, every
model's share is priced separately (`usage_by_model`). Parallel calls can still pass a limit together:
a limit is checked before each call and stops the next one.

Both meters check
configured remote primaries and fallbacks before spending. Task overrides and judge panels also
undergo price checks. An unknown rate is a configuration error, `budget.price_unknown`. It fails
the job without a model retry. Routing surfaces `models.warning.price_unknown` ahead of time.
Embeddings and reranking remain outside the ledger. Unconfigured test and demo providers keep
their previous behavior. The [provider API examples](api-notes/relay-core.md) cover discovery,
workspace-free diagnostics, URL normalization and removal.

## 4. The LLM request cache (`orange_core/llm_cache.py`)

Off by default and never on for real users without them setting it. `ORANGE_LLM_CACHE` (read by
`ServerSettings` at start-up) selects the mode, `ORANGE_LLM_CACHE_DIR` an optional shared store;
the default store is the workspace's `WorkspacePaths.llm_cache` (`.orange-cache/llm/`, git-ignored
with the rest of `.orange-cache`).

| mode | on a hit | on a miss |
|---|---|---|
| `off` | – | – (no `CachingRuntime` at all) |
| `record` | calls the provider anyway and replaces the entry | calls the provider and stores the answer |
| `replay` | serves the entry | raises `LlmCacheMiss` (`runtime.cache_miss`); no provider is needed |
| `reuse` | serves the entry (except calls that offer side-effect tools) | calls the provider and stores the answer |

* The key (`request_key`, sha256) covers everything that shapes the answer: role, prompt ref,
  instructions, user prompt, output type name and JSON schema, model, fallbacks, tools (name,
  description, side effects, approval, parameter names; order-independent), `allow_needs_input`,
  output language, temperature, output-token and request limits. It leaves out who pays and
  bookkeeping (attribution, idempotency metadata, trace id, timeout).
* An entry (`CacheEntry`, `format` 1) stores the validated output or the `NeedsInput` question, the
  served model, the recorded usage and digests of the key parts. It never stores the prompt text.
  An unreadable entry or one whose output no longer validates is a miss.
* A served answer is an `AgentResult` with `cached=True`, `usage` zero (`cost_usd` 0.0). The
  `MeteredRuntime` above still runs its budget pre-check and writes a ledger line with
  `cached: true`, so replays stay visible in `orange budget`.
* While the cache is on, the server logs a warning at start-up and `orange doctor` shows the warn
  check `llm_cache` (`doctor.llm_cache_on`).
* Not covered: the web chat (streamed, multi-request turns) and embeddings. In `replay` a recorded
  answer is served without running the tools the model called while recording.

**Evaluations** (`evals/README.md`): `--runtime real --record-llm` records per set into
`evals/fixtures/llm/<set>/` with a `routing.json` (models and provider ids); `--runtime replay`
replays them with no provider and enforces the LLM gates as for a real run.

## 5. Task-level routing (`models` job parameter)

* Shape (`orange_core.models.routing.TaskModels`): `{role: "provider:model"}`, and for the panel roles
  `judge` and `review_panel` a list (or a comma-separated string). `normalize_task_models` accepts only chat roles that
  use an LLM, drops empty values, de-duplicates panel members and returns a sorted dict or `None`.
  `TaskModelsParam` is the Pydantic field type used by `ExploreParams`, `VerifyParams`, `ScanParams`,
  `AnalyzeParams`, `WriteParams` and `ReviewParams`.
* Start-time check (`orange_server.jobs.runner.check_job_models` → `check_task_models`): every
  override is resolved with `resolve_role(task_override=…)` / `plan_panel(task_override=…)` against
  the app and project routing and checked with `check_constraints` against the other overridden
  roles: panel size and families, reviewer ≠ writer family, `local_models_only`, `zdr_only` and prices for configured remote models. A refusal is a 422
  routing error and no job is created. Provider availability (a key, a reachable server) is not
  checked here; the call fails like any other call to a missing provider.
* In the pipelines: `services = services.for_task(params.models)` at the entry of the explore,
  verify, scan, analyze, write and review pipelines. `ExploreServices.for_task` returns a copy with
  `task_models` set (no new DBOS step, so recovery replays the same routing). `route(role)` takes, in
  order: an explicit `model_override`, the task model of the role or its base role (`explorer.gap` →
  `explorer`), then the configured routing; `judge_panel()` uses the task panel. Fallbacks stay as
  configured.
* Surfaces: the `models` body field of `POST /jobs` params, `/points:verify`, `/direction/scan`,
  `/papers/{id}/write` and `/papers/{id}/review`; the CLI's `--model/-m ROLE=PROVIDER:MODEL`
  (`orange_cli.commands.common.parse_model_options`, exit 2 `cli.model_option_invalid` on a malformed
  value); the exploration and writing start dialogs and the inline paper self-check form on the web
  board (`ModelOverridesField`).

### Editing the routing (web Settings → Model routing, `orange model …`)

* `GET /models/routing` reports, per role, the effective model and fallbacks, their source
  (`fallback_source`), the scope's own values (`app` / `project`, `fallbacks_at: {app, project}`,
  `panel: {app, project}` for panel roles), `from_panel`, and `warnings`. The web
  (`pages/settings/RoutingSettings.tsx`) and the CLI (`orange model routing|set|panel|fallbacks`)
  render the warnings as localized notes (`models.pin.resolved` informational, everything else a
  warning; `models.pin.exact` is not shown). An alias warns *after* saving, never before.
* Panel roles (`judge`: at least 3 models of 2 families; `review_panel`: at least 2 of 2, used by the
  self-check's panel, `WRITING.md` part 3) report their limits as `panel_rule: {min_size, min_families}`
  in `GET /models/routing`, and the editors read them from there.
* Panel roles are edited as a panel, never as a single model: `orange model panel [NAME]
  MODEL… [--clear] [--app]` and the web panel editor send `panels: {judge: [...]}`. The server
  validates size and family diversity with `routing.check_panel` (422 `models.panel_too_small` /
  `models.panel_single_family`) and stores the refs as given (stripped, de-duplicated in order);
  pinning and the project privacy check happen at run time, and their warnings stay visible. A single
  `roles.judge` value or a judge fallback list is refused (422 `models.panel_role`); an old
  `roles.judge` value is reported as ignored (`models.warning.panel_role_model_ignored`) and can be
  cleared. `resolve_all` always reports the panel for a panel role. A `panels` entry for an unknown
  role is refused (422 `models.role_unknown`) and for a known non-panel role (422 `models.not_panel`);
  clearing a panel (`null` / `[]`) stays allowed for any name.
* Other roles have an editable ordered fallback list: `orange model fallbacks ROLE [MODEL…] [--clear]
  [--app]` and the web fallback editor send `fallbacks: {role: [...]}`. A fallback equal to the primary
  is accepted and dropped by the resolver.

## 6. Privacy modes, zero data retention and the approval reviewer

* `[privacy] local_models_only` and `zdr_only` (project) are checked by `routing.privacy_violation` for
  every resolved model — primary, fallback and panel member. A refused fallback is dropped with a
  warning (`models.warning.zdr_only_dropped`); a role left without a model raises
  `PrivacyModeViolation` (`models.privacy_mode`) or `ZdrOnlyViolation` (`models.zdr_only`).
  `zdr_only` accepts a provider when it is local (`provider_locality` ≠ `remote`) or the user attested
  `[providers.<id>] zero_data_retention = true` (`presets.provider_is_zdr`; `PUT
  /providers/{id}/zero_data_retention`, `orange provider zdr`). Orange cannot verify the attestation:
  every surface says it is the user's statement.
* `ProviderStatus.data_policy` is the preset's vendor statement (`training_use`, `retention`,
  `source_url`, `checked_at`) or, for a provider on this computer, `basis = local_inference` (derived
  from running locally, shown only while it stays local). `ProviderStatus.hosts` feeds the data-flow
  report and the egress allow-list (`docs/dev/PRIVACY.md`).
* The `approval_reviewer` role (chat model, no default) answers the chat agent's approval requests when
  `[permissions] approvals_reviewer = "auto_review"` (prompt `approval_reviewer.review`; metered with
  stage `chat`). It fails closed: any problem hands the request to the user.
* A tool with a per-call approval predicate (`ToolSpec.approval`, set by the permission policy) adds
  `per_call_approval` to the LLM request cache's tool fingerprint, so a cached answer recorded under
  other approval rules is not replayed; keys of tools without one are unchanged.
