# Orange — engineering contract (build v0.1)

This file is the binding contract between Orange's packages. The product plan is
`docs/Orange-规划-v0.3.md` (Chinese); section numbers below (§5.2 etc.) refer to it.
Verified third-party API notes live in `docs/dev/api-notes/`. When this file and the plan
disagree, this file wins for code; raise the conflict in the PR / report.

## 0. Scope of build v0.1

* **M0 technical validations that can be automated** (P0-2 DBOS crash-recovery, P0-3 runtime
  contract tests, P1-6 web skeleton, P1-8 security self-test) as tests in the repo.
* **M1a node 1** (plan §6): the full CLI flow *direction → domain scan → explore → point
  management → quick verify (literature + reasoning verification) → tier-class venue assessment
  → inbox*, Model Registry + three-level model routing, read-only web board, `uv tool install`.
* Selected **node 2** items where cheap: Web pages (board, point detail, inbox, explore panel,
  settings), full en / zh-CN catalogs, tier venue profiles, explore report.
* Out of scope for v0.1 (stubs that say "planned for M1b/M2" are fine): MVE experiment runner
  beyond a local-subprocess `RunSpec` skeleton, writing/LaTeX, review, Docker/SSH executors,
  Elo tournament, Zotero, Word channel.

## 1. Packages and dependency rules

```
orange-core          domain layer; framework-free (no pydantic_ai, fastapi, dbos, typer)
orange-capabilities  framework-agnostic ToolSpec definitions over orange-core services
orange-runtime       AgentRuntime implementation on pydantic_ai + harness (ONLY importer of pydantic_ai*)
orange-server        FastAPI app, security, REST + SSE, DBOS job workflows, AG-UI chat
orange-cli           Typer + Rich; talks to the server ONLY via orange_cli.sdk (HTTP)
web/                 React + Vite + TypeScript, pnpm; built assets are served by orange-server
content/             prompts, skills, kb-venues (venue profiles), catalog (models), locales, templates
```

Enforced by import-linter (`uv run lint-imports`, contracts in root `pyproject.toml`).
`content/` is located at runtime by `orange_core.resources.content_root()` (repo checkout → `content/`,
installed wheel → `orange_core/_content`).

## 2. Conventions

* Python 3.12 (`>=3.11` compatible). `from __future__ import annotations` everywhere. Pydantic v2
  models for every persisted or transported structure. Type hints on all public functions.
* Stable English keys for statuses, event types, stage ids, file names (§5.13). Localized labels
  come from `content/locales`.
* Tests: `packages/<pkg>/tests/<area>/test_*.py`. **No network in tests** — HTTP is mocked with
  `respx` using fixtures under `packages/<pkg>/tests/fixtures/`. Live tests are marked
  `@pytest.mark.live` and skipped by default. LLMs are never called in tests: use
  `orange_core.testing.FakeRuntime` (domain tests) or pydantic_ai `FunctionModel`/`TestModel`
  (runtime tests).
* Every test that touches the filesystem uses `tmp_path` and sets `ORANGE_HOME` to a temp dir
  (fixture `orange_home` in `orange_core.testing`). Nothing may write to the real `~/.orange`.
* Time comes from `orange_core.clock` (injectable); ids from `orange_core.ids`.
* Do **not** edit another area's files. Shared files (`pyproject.toml`, `uv.lock`, this doc)
  are edited only by the integrator; if you need a new dependency, say so in your report.
* Logging: `logging.getLogger(__name__)`; never log secrets (use `orange_core.secrets.redact`).
* Errors: domain errors derive from `orange_core.errors.OrangeError` and carry a stable `code`
  (e.g. `point.invalid_transition`) used by the server to build `{"error": {"code", "message"}}`
  and by clients for i18n (`errors.<code>` message keys).

## 3. Workspace (plan §5.1)

`orange_core.workspace` owns `init_workspace(path, name, locale) -> Workspace` and
`open_workspace(path) -> Workspace`. Layout exactly as §5.1; `orange.toml` is validated by
`orange_core.config.ProjectConfig` (see `config.py` docstring for every key and default).
`Workspace` exposes `paths` (all well-known dirs), `config`, `events` (EventStore), `state`
(projected state), and `commit(events)` for appending + projecting atomically.

Orange home (`ORANGE_HOME`, default `~/.orange`): `config.toml` (app defaults: providers, model
routing, locale), `durable.sqlite` (DBOS), `server.json` (0600: pid, port, token, version),
`server.sock`, `workspaces.json` (registry id → path), `skills/`, `knowledge/`, `memory/`,
`venues/imports/`, `cache/`.

## 4. Event log and projection (plan §5.1, §5.19)

* Authoritative log: `.orange/events/YYYY-MM.jsonl`, append-only, one JSON object per line:

  ```json
  {"v":1,"seq":42,"id":"evt_01J...","ts":"2026-11-27T12:00:00Z","type":"point.created",
   "actor":{"kind":"user|agent|system","id":"cli|web|explorer|..."},
   "subject":"P0007","data":{...},"idem":"optional idempotency key"}
  ```
* `seq` is strictly increasing per workspace (starts at 1). Appends hold a file lock.
  An event whose `idem` was already written is skipped (makes durable-job replays safe).
* Event types are `<aggregate>.<past_tense_verb>`; each domain module registers a **slice**
  (`orange_core.events.register_slice`) with an initial state factory and reducers keyed by
  event type. Reducers are pure: `(slice_state, event) -> None` (mutate the slice) and must not
  do I/O. The projection is `fold(all events)`; `state.db` (`.orange-cache/state.db`, SQLite WAL)
  persists entity rows + `last_seq` for fast start and SQL queries and can always be rebuilt
  (`orange doctor --rebuild`).
* Editable entities carry `revision` (int, +1 per change). Commands that edit take
  `expected_revision`; mismatch raises `ConflictError` (HTTP 409).
* Slice owners: `workspace.*`, `config.*` → foundation; `point.*` → points; `question.*`,
  `assumption.*` → questions; `budget.*` → budget; `direction.*`, `job.*`, `memory.*`,
  `report.*` → explore; `venue.*` → venues; `kb.*` → kb.

## 5. AgentRuntime contract (`orange_core/runtime_api.py`)

Domain code calls LLMs only through `AgentRuntime.run(AgentCall) -> AgentResult` (read the
module; it is the source of truth). Key rules:
* `AgentCall.output_type` is a Pydantic model; the runtime must return a validated instance or
  raise `OutputValidationFailed` after retries.
* If `allow_needs_input=True` the model may instead return `NeedsInput` (a typed question);
  background jobs turn it into an inbox question (never AskUser in background jobs).
* `usage` is always filled (zeros allowed for fakes); `cost_usd=None` when the price is unknown.
* Budget enforcement and ledger writes are done by `orange_core.budget.MeteredRuntime`, a
  decorator around any runtime — runtimes themselves don't know about budgets.
* Role → model resolution happens **before** the call (`orange_core.models.routing`); the
  runtime receives concrete `ModelRef`s and resolves credentials through `ProviderResolver`.

## 6. Durable jobs contract (`orange_core/jobs.py`)

Long-running domain pipelines (explore, verify, scan) are written in orange-core as
`async def pipeline(ctx: JobContext, params) -> result`. Rules (DBOS determinism, plan §D5):
* Everything non-deterministic or side-effecting goes through `await ctx.step(name, fn, ...)`:
  LLM calls, HTTP, reading the clock, random, writing events/files. Step results must be
  JSON-serializable (`model_dump(mode="json")`); re-validate after the step returns.
* Event writes inside steps pass an `idem` key derived from `(job_id, step name, round)`.
* Blocking questions: create the question in a step, then `await ctx.wait_for_answer(qid)`
  (DBOS.recv in production). Only the affected point/branch waits; others continue.
* Control: call `await ctx.checkpoint()` between rounds; it raises `JobPaused` / `JobCancelled`
  when requested.
* `InMemoryJobContext` (tests, CLI dry runs) executes steps directly; `DbosJobContext` lives in
  orange-server.

## 7. REST + SSE API (server ↔ CLI/web)

Base `http://127.0.0.1:<port>/api` (CLI may use the unix socket `~/.orange/server.sock`).
Auth: `Authorization: Bearer <token>` (CLI, token in `server.json`) or HttpOnly SameSite=Strict
cookie obtained by the web via `POST /api/auth/session {code}` with a one-time code printed by
`orange web`. Mutating requests also require header `X-Orange-Client: cli|web`. Host and Origin
checks per §5.17. Errors: `{"error": {"code": str, "message": str, "details": {}}}`.

| Method & path | Purpose |
|---|---|
| GET `/version` | `{name, version, api_version: 1, min_client_version}` (no auth) |
| POST `/auth/session` | exchange one-time code for cookie |
| GET/POST `/workspaces` | list / open-or-init `{path, init: bool, name?, locale?}` |
| GET `/workspaces/{ws}` | summary: counts by status, open questions, budget, running jobs |
| GET/PATCH `/workspaces/{ws}/config` | project config (orange.toml) |
| GET/PUT `/workspaces/{ws}/direction` | direction text + clarification checklist |
| POST `/workspaces/{ws}/direction/scan` | start domain-scan job |
| GET/POST `/workspaces/{ws}/points` | list (filters `status`, `origin`, `archived`) / add |
| GET/PATCH `/workspaces/{ws}/points/{pid}` | detail / edit (`revision` required) |
| POST `/workspaces/{ws}/points/{pid}/{action}` | `verify, select, archive, restore, pin, unpin, pause, resume` |
| POST `/workspaces/{ws}/points:verify` | batch verify `{ids}` |
| GET `/workspaces/{ws}/questions` | inbox (`status=open` default) |
| POST `/workspaces/{ws}/questions/{qid}/answer` | `{answer, option_index?}` |
| GET/POST `/workspaces/{ws}/jobs` | list / start `{kind: explore|verify|scan, params}` |
| GET `/workspaces/{ws}/jobs/{jid}` / POST `.../{pause,resume,cancel}` | status / control |
| GET `/workspaces/{ws}/jobs/{jid}/report` | markdown report |
| GET `/workspaces/{ws}/venues` | available profiles + configured targets |
| GET `/workspaces/{ws}/budget` | budget + ledger summary |
| GET `/workspaces/{ws}/events` | SSE; `id:` = event seq; resume with `Last-Event-ID` or `?since=` |
| POST `/workspaces/{ws}/chat` | AG-UI run (foreground orchestrator agent) |
| GET `/models`, GET/PUT `/models/routing` | catalog; routing per scope `app|project` |
| GET/POST `/providers`, POST `/providers/{id}/test` | providers (keys go to keyring only) |
| GET/POST `/apis`, POST `/apis/{id}/test` | non-model API credentials (OpenAlex, Crossref mailto…) |
| GET `/kb`, POST `/kb`, GET `/skills` | knowledge packs and skills by layer |
| GET `/doctor` | health checks |

SSE frame: `id: <seq>\nevent: <type>\ndata: <event JSON>\n\n`; a `: ping` comment every 15 s.

## 8. i18n (plan §5.13)

Catalogs: `content/locales/<locale>/<namespace>.json` with flat dotted keys
(`points.status.verified`) and ICU MessageFormat values (subset: `{x}`, `{n, plural, …}` with `#`,
`{x, select, …}`, `{n, number}`). Locales: `en` (source), `zh-CN`. Each area owns its namespace
files. Python: `orange_core.i18n.t(key, locale=None, **args)`; web: react-intl reading the same
files. `uv run python -m orange_core.i18n.check` verifies identical key sets and placeholders.
Three settings: `ui_locale`, `agent_language`, `paper_language`.

## 9. Security baseline (plan §5.17)

127.0.0.1 only (refuse other hosts unless `--host X --insecure-remote`); Host header allow-list;
Origin must equal the server origin for browser requests; `X-Orange-Client` on mutations; token
0600; one-time code → cookie; real-path containment for file endpoints; subprocesses get a clean
env; keys only in keyring (or passphrase-encrypted file on headless Linux; `ORANGE_SECRET_<ID>`
env override for CI); zero telemetry (DBOS conductor/OTLP, HF, LanceDB, Logfire all off).
