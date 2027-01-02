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
  → inbox*, Model Registry + three-level model routing, read-only web board, the one-line installer
  (`packaging/install.sh`) and `orange self update`.
* Selected **node 2** items where cheap: Web pages (board, point detail, inbox, explore panel,
  settings), full en / zh-CN catalogs, tier venue profiles, explore report.
* The web has an **Experiments** page and a run page over the runs routes: list, import and mark runs,
  view their curves, ledger entries and data manifest, and a paper's ledger values and external-review
  dialog (`docs/dev/COMPUTE.md` §10–12, `docs/dev/WRITING.md` §4–5).
* The **chat** history is server-held (the chapter profile, `orange chat` CLI) and the web has a
  conversation list for it (rename, delete, reopen; attachments). **Skills** have an override lifecycle
  in Settings (copy a builtin, diff, keep, review scripts, confirm / withdraw) and through
  `orange skill` (`docs/dev/ORANGE-MD.md`).
* **Settings** has model panel and fallback routing (with pinning notes and warnings), and verification
  and questions settings. `[notifications] os` sends a desktop notification when a question is created
  (macOS / Linux; no third-party service).
* Out of scope for v0.1 (stubs that say "planned for M1b/M2" are fine): the experiment executor
  (MVE runner, sandbox, Docker/SSH execution), the remaining M2 parts of writing and review (the layout check of the
  PDF; the reviewer panel with an area chair exists, off by default, `docs/dev/WRITING.md` part 3),
  Elo tournament, Zotero. (The one-way Word export is in: `docs/dev/WRITING.md` §11.) What exists instead (`docs/dev/COMPUTE.md`): the fixed `RunSpec`, `run.json` with
  provenance, the `ComputeBackend` interface with `local` / `ssh` connection checks and plugins,
  `orange run import` of results computed elsewhere into the evidence ledger, and self-hosted model
  servers as providers. The writing stage exports a versioned **writing package**
  (`orange paper pack`, `orange_core.papers`, `docs/dev/WRITING-PACK.md`) and has the deterministic
  writing infrastructure (`docs/dev/WRITING.md`): paper projects (`papers/<ID>-<venue>/paper.toml`,
  slice `papers` and its state machine), `orange-values.tex` from the ledger, `orange lint-numbers`,
  the citation gate, templates, the LaTeX sanitizer and the safe TeX build, the AI-use ledger with
  the disclosure statement; and the durable **writing job** (`JobKind.WRITE`, `docs/dev/WRITING.md`
  part 2): outline with claims grounding → blocking confirmation by the user → one section per call
  through the deterministic gates (a visible `\todo{}` instead of an invalid citation or number) →
  proposed (not cited) missing references → safe build with a bounded fix loop → gates and report;
  and the **review stage** (`JobKind.REVIEW`, `docs/dev/WRITING.md` part 3): the PDF's visible text
  with hidden text stripped → a methods / statistics reviewer (numbers against the ledger) and a
  citation reviewer → items whose evidence and quotes Orange checks → revision through the writing gates
  → review again (round cap), every round a pre-submission self-check that gates "submittable";
  the **citation support check** (`JobKind.CITE_SUPPORT`, `docs/dev/WRITING.md` part 5): checks each
  `(citing sentence, cited key)` pair against that cited work's stored local full text (or abstract)
  with deterministic quote verification (automated judgement; real-model quality unmeasured); and
  `orange paper review-external` for someone else's manuscript (local models, local folder only).
  The web UI has a **Papers** page and a paper page over these routes (start a paper from points,
  outline confirm / edit, sections, build and log, checks, proposed references, AI use, self-check
  rounds, the submittable checklist, the timeline; `docs/dev/WRITING.md` part 4).
* Experiment data (plan §5.10; `docs/dev/COMPUTE.md` §11–12, `docs/dev/WRITING.md` §7): the **dataset
  registry** (slice `datasets`, `D` ids: source, licence, version, SHA-256 fingerprint; import of a local
  file or folder into `data/raw/` (read-only) or `data/processed/`, registration in place;
  `data/MANIFEST.sha256` and `data/DATASHEET.md` generated; a run's recorded data-manifest hash compared
  with the current one), **figures and tables from the ledger** (`orange_core.results`: Orange's own
  chart drawing to PDF + SVG with provenance, `\ov` tables, provenance registration of figures made
  elsewhere, no events), and **reproduction packages** for a paper or chosen runs (`orange_core.repro`).
  The web has a **Data & figures** page over these routes.
* Venue data (`docs/dev/VENUES.md`): profile format version and JSON Schema, SHA-256 integrity of the
  built-in profiles, expiry listing in CI, the evaluation basis and the systems registry (incl. SJR,
  Scopus, CSSCI), ranking lists the user imports (CSV) or downloads on request (official CCF list,
  DOAJ, OpenAlex facts), and the judgment record of every venue verdict.
* Literature layer (`docs/dev/LITERATURE.md`): the search sources (OpenAlex, Crossref, arXiv, dblp,
  OpenReview, Europe PMC; Semantic Scholar only as a non-commercial opt-in) and the identifier helpers
  (doi.org, DataCite, OpenCitations, Unpaywall), what each receives per privacy mode, per-service pacing,
  back-off and today's usage with a rate-limit status (plan §5.9, §7), the DataCite verification layer,
  and the DOI cross-check that replaces OpenDraft's 2-of-3 rule.
* M0 P1-4 tooling: the cost baseline report (`orange budget report`, `scripts/cost_baseline.py`,
  `docs/dev/COST-BASELINE.md`), with literature requests counted per job and point
  (`budget.literature_used`).

## 1. Packages and dependency rules

```
orange-core          domain layer; framework-free (no pydantic_ai, fastapi, dbos, typer)
orange-capabilities  framework-agnostic ToolSpec definitions over orange-core services
orange-runtime       AgentRuntime implementation on pydantic_ai + harness (ONLY importer of pydantic_ai*)
orange-server        FastAPI app, security, REST + SSE, DBOS job workflows, AG-UI chat
orange-cli           Typer + Rich; talks to the server ONLY via orange_cli.sdk (HTTP)
web/                 React + Vite + TypeScript, pnpm; built assets are served by orange-server
content/             prompts, skills, kb-venues (venue profiles), catalog (models), locales, templates, fonts (of charts)
```

Enforced by import-linter (`uv run lint-imports`, contracts in root `pyproject.toml`). Inside
orange-core, `orange_core.pdftext` (reading PDF text with pypdf where pypdf alone gets it wrong: Type 0
fonts without `/ToUnicode` decoded through Adobe's character collections, U+FFFD and a report for the
rest, the tables as package data) also holds the visible text of a PDF (`orange_core.pdftext.visible`:
hidden text — white, tiny, clipped, off-page, invisible render mode — dropped and reported). Both
knowledge-base ingestion (`orange_core.kb.ingest`) and the review stage read PDFs through it
(`orange_core.papers.visible` re-exports it for the review stage); it imports neither, and `orange_core.kb`
never imports `orange_core.papers` (which imports kb), both as contracts. `orange_core.components`
(optional components: install, workers, the `local` models, MinerU and GROBID; `docs/dev/COMPONENTS.md`)
imports neither kb nor papers (a contract); kb reaches it only lazily, for the tier-1 PDF parser and
metadata — whose output passes the same visible-text check (`orange_core.kb.ingest.read_pdf`: tier 1's
text only on pages without hidden glyphs). `orange_core.references` (the reference library outside the
writing job: add / confirm / remove, retraction re-checks, guarded open-access downloads, arXiv LaTeX →
Markdown; `docs/dev/REFERENCES.md`) never imports `orange_core.papers` (papers imports it; a contract) and
reaches kb only lazily, to read a PDF. How the knowledge base is wired into the services (the
`embedder` / `reranker` roles through `orange_runtime.embeddings.build_embedder` / `build_reranker`, which
serve `local:` component models and provider APIs alike), indexed in the background and searched:
`docs/dev/KNOWLEDGE.md`.
`content/` is located at runtime by `orange_core.resources.content_root()` (`ORANGE_CONTENT_ROOT`
override → installed wheel `orange_core/_content` → repo checkout `content/`).

Packaging (plan §5.16, details in `packaging/README.md`): `scripts/build_release.sh` builds the five
wheels. The orange-core wheel force-includes `content/` as `orange_core/_content`. The orange-server
wheel carries the web build that `scripts/build_web.sh` copies to `orange_server/static/`; the
built files are not committed, so git installs have no web UI. Only wheels ship, because an sdist
of orange-core cannot rebuild the force-included content. A release also carries `requirements.txt`
(every third-party package of `uv.lock` with its sha256), its own `install.sh` and `SHA256SUMS`.
`packaging/install.sh` installs into `~/.orange/runtime/env`, a relocatable venv filled with `uv pip sync
--require-hashes` (the Orange wheels by path with their sha256), so user installs are hash-checked like
`uv sync --frozen` (plan §5.15, §7). `.github/workflows/release.yml` turns a version tag into a draft
GitHub release; a human publishes it. Updates: `orange_core.updates` + `orange self check|update|backup`
(plan §5.16; `packaging/README.md` §8).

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
`server.sock`, `server.lock` (held by the running server), `server.port` (the port of the last start, taken again when
it is free, so that an open page finds the server after a restart), `workspaces.json` (registry id → path: the folder
an id belongs to; another folder with the id is a copy and refused, `docs/dev/WORKSPACE.md` §6),
`jobs_orphaned.json` (jobs whose workspace was unreachable at recovery), `scores-seen/` (per project, the research
points the web page has shown with their score: `docs/dev/EXPLORE-PIPELINE.md`), `skills/`, `knowledge/`,
`memory/`, `venues/imports/`, `cache/` (incl. `server-start.log` of a CLI-spawned server and
`update-check.json`, the last update check and the reminder bookkeeping), `backups/` (one folder per
`orange self backup` / pre-update backup: `orange-home.tar.gz` + `manifest.json`), `runtime/` (written by
`packaging/install.sh`: `env/` Orange's environment, `python/` the uv-managed interpreter, `bin/uv`,
`wheels/<version>/`, `install.toml` the installer's record; `runtime/components/<id>/`: an installed
optional component with its own uv environment, models, caches, logs and `component.json`,
`docs/dev/COMPONENTS.md`).

Generated point views (§5.1): while a workspace is open, the server subscribes
`orange_core.points.views.subscribe_views`, so every point change rewrites
`points/<id>-<slug>/{point,evidence,critique,venue-fit}.md`. `orange point sync <id>`
(`POST …/points/{pid}/sync`) imports user edits between the `orange:begin/end` markers.

Experiment plans: the server also subscribes `orange_core.plans.files.subscribe_plan_files`, which writes the locked
plan of a point as `contract.yaml` (and `contract-v<n>.yaml`) into the folder of its experiment. It is subscribed before
the snapshots, so the files are in the version that a lock makes. The log is the truth; the files are never read back.

Git snapshots (`[git] auto_commit`, default on): while a workspace is open, the server also subscribes
`orange_core.snapshots.subscribe_snapshots`, which commits the workspace (`git add -A`, git-ignored
state stays out; author `Orange <orange@localhost>`, hooks and signing off) on a background thread
after a job ends, after `direction.set`, after any user change of a point, and after the changes listed in
`snapshots.py` (run imports and marks, paper milestones, any `dataset.*` event). Registered data are
git-ignored (`data/raw/`, `data/processed/`, the import staging folders): only `data/MANIFEST.sha256` and
`data/DATASHEET.md` are committed. Workspaces without
their own repository (`orange init --no-git`) are skipped; git problems are only logged. Every git call
passes `-c core.hooksPath=/dev/null -c core.fsmonitor=false`.

Workspace infrastructure (details in `docs/dev/WORKSPACE.md`):
* **Format version.** `schema_version` in `orange.toml`. An older workspace is not opened
  (`workspace.needs_migration`, 409); `orange migrate` (`orange_core.migrations`) backs it up, runs the
  forward-only steps on a copy, verifies the copy and installs it (`orange.toml` last). A newer workspace
  opens read-only. Every release's frozen sample workspace (`tests/fixtures/workspaces/<release>/`) is
  migrated and checked in CI.
* **Import.** `orange import` (`orange_core.archive`) unpacks an `orange export` archive as untrusted input
  (validated members, size limits, staging folder, never overwrites). A new id is given when this machine
  knows the id. Active jobs become `failed` with `jobs.needs_restart`. An archived `.git/` is kept with a
  sanitized configuration.
* **Cache location.** `WorkspacePaths.cache_dir` is `<workspace>/.orange-cache/` or, after `orange cache
  move`, `~/.orange/workspaces/<id>/` (marker `orange-cache.json`; `orange_core.cache_location`).
* **Storage warnings.** `Workspace.storage_warnings`: sync folders, network file systems and external
  drives (`detect_storage_warnings`); shown by the CLI, `orange doctor` and the web banner.
* **Version history and rollback.** `orange_core.history` (see §4 for the projection rule).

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
* **Rollback** (`orange_core.events.rollback`, plan §8 Q17). A rollback never removes events: it appends
  `workspace.rolled_back` `{to_commit, to_seq, before_commit, effective: [[a, b], …]}`. Rule: let R be the
  **last** rollback event. An event is in effect iff there is no R, or `seq >= R.seq`, or its seq lies in
  `R.data.effective`. Events that are not in effect are folded only into slices registered with
  `register_slice(..., keep_on_rollback=True)`: the display-id counters (no id is handed out twice), the
  budget (money spent stays spent) and `authorship` (which opinions are the user's own:
  `docs/dev/EXPLORE-PIPELINE.md` §2). `Projector` replays from scratch when it applies or catches up over a
  rollback. Code that reads raw events to build user-visible content uses
  `EventStore.effective_events()`. Idempotency follows the rule: a key that only voided events used is
  free again (`append` writes a new event, `get_by_idem` returns the newest event with the key that is in
  effect), so an action repeated on something the rollback reopened takes effect; `budget.*` ledger events
  keep their keys (`events.rollback.IDEM_SURVIVES_ROLLBACK_PREFIXES`).
* **Payload models (the source of truth).** Every event type's `data` is described by a Pydantic model
  registered in `orange_core.events.payloads` (`register_payload` / `payload_model` /
  `registered_payloads` / `check_payload`): foundation in `events/foundation_payloads.py`, each domain in
  `<domain>/event_payloads.py` (the budget models live in `budget/events.py`), registered when
  `load_all_slices()` imports the domain's `events.py`. The models use `extra="allow"` (a newer Orange
  may add fields; reducers ignore unknown keys) and `use_attribute_docstrings=True`. `check_payload`
  validates the **JSON form** of `data` (`pydantic_core.to_jsonable_python` then `model_validate`); a
  mismatch raises `EventPayloadError` (a developer `ValueError`, not an `OrangeError`, no locale entry).
  `scripts/export_schemas.py` exports these models as `schemas/events/<type>.schema.json` (each
  `allOf` the envelope) and generates `web/sdk/src/events.generated.ts` from those schema files;
  `--check` fails when model, schema or TS drift apart (`schemas/events/README.md`). Nobody hand-edits
  the JSON or the TS.
* **Strict test mode.** `ORANGE_STRICT_EVENT_PAYLOADS=1` (also `true`/`yes`) makes `EventStore.append`
  run `check_payload` on every event before writing. The autouse `_orange_isolation` fixture sets it
  (next to `ORANGE_STRICT_REDUCERS`), so the suite checks that the models accept what the code really
  writes — except for tests that opt out explicitly with `monkeypatch.delenv` (store-mechanics and
  reducer-robustness tests whose synthetic or deliberately malformed payloads are the point;
  `grep ORANGE_STRICT_EVENT_PAYLOADS` lists them). It is off by default: production behaviour and
  performance do not change.
* **A newer event log opens read-only (plan §5.19).** The envelope `v` is the event log's format version
  (`ENVELOPE_VERSION`) — its `schema_version` in the sense of §5.19. `EventStore` tracks the highest `v`
  it indexed (`max_event_version`); `append` refuses to write when it exceeds `ENVELOPE_VERSION`
  (`ReadOnlyWorkspace`, `details.event_version` / `supported_event_version`), and a line that fails to
  parse but carries a newer integer `v` raises `ReadOnlyWorkspace` instead of `events.corrupted`.
  `open_workspace` probes the tail (`probe_event_log_version`, last ~64 KiB only) before building the
  workspace and opens read-only when it is newer; a newer event elsewhere in the log is caught after the
  replay, and one appended later by another process switches the workspace on `refresh` / `transaction`.
  `Workspace.read_only_reason` records `schema` (newer `orange.toml`) or `events` (newer log);
  `orange doctor` reports `doctor.schema_newer` / `doctor.events_newer`. `orange import` refuses an
  archive whose log is newer (`import.newer_events`), `orange migrate` refuses such a workspace, and
  `write_kb_lock` never downgrades a newer lock. See `migrations/README.md`.
* Slice owners: `workspace.*`, `config.*` → foundation; `point.*` → points; `question.*`,
  `assumption.*`, `approval.*` (audit only, no projected state) → questions; `budget.*` → budget; `direction.*`, `job.*`, `memory.*`,
  `report.*` → explore; `venue.*` → venues; `kb.*` → kb; `experiment.*`, `run.*` → experiments;
  `plan.*` (the experiment plan of a point, subject = point id) → plans;
  `paper.*` → papers; `reference.*` → references (`library.json` stays authoritative,
  `docs/dev/REFERENCES.md` §5); `dataset.*` → datasets.
* `point.evidence_recorded {evidence}` stores the user's experiment evidence; the points reducer derives E, rigor and
  the evidence type from it after every event that could overwrite them, and invalidates it on `run.marked` void or
  when the hypothesis or method changes; two rigor items may come from the point's experiment plan (`evidence.plan`,
  computed by `orange_core.plans.rules` at the recording and stored with it); verdicts made before it are listed in
  `outdated_verdicts`
  (`docs/dev/EVIDENCE.md`).

## 5. AgentRuntime contract (`orange_core/runtime_api.py`)

Domain code calls LLMs only through `AgentRuntime.run(AgentCall) -> AgentResult` (read the
module; it is the source of truth). Key rules:
* `AgentCall.output_type` is a Pydantic model; the runtime must return a validated instance or
  raise `OutputValidationFailed` after retries. A provider failure raises `ModelUnavailable` once the
  call's fallback models are used up (a model whose profile cannot serve the request, e.g. without tool
  output, is skipped before anything is sent). Job steps retry it only when `details["transient"]` is
  true: empty responses, connection errors, timeouts, rate limits and 5xx are; rejected requests, invalid
  provider responses and exhausted credits (even as HTTP 429) are not; behind fallbacks every model's
  failure must be transient.
* If `allow_needs_input=True` the model may instead return `NeedsInput` (a typed question);
  background jobs turn it into an inbox question. Never use AskUser in background jobs: it cannot
  work inside a DBOS workflow, because a tool call cannot wait for an external event there. The
  pipeline creates the question in a step and waits with `ctx.wait_for_answer` (`DBOS.recv`), §6.
  Question options are plain text and never carry numbering prefixes ("1. …"); clients number them.
* `usage` is always filled (zeros allowed for fakes); `cost_usd=None` when the price is unknown.
  An answer whose usage is missing or incomplete keeps its vectors, and its input tokens are estimated.
* Budget enforcement and ledger writes are done by `orange_core.budget.MeteredRuntime`, a
  decorator around any runtime. Chat uses `RequestMeter`; remote embedding and reranking batches use it
  too, with job / point attribution supplied by their surrounding durable step and charge idempotency
  keys when that step has an idem. Local and self-hosted models bypass these meters. All paths check
  configured remote model prices, including fallbacks, before sending requests and before taking a
  provider-limiter slot. An unpriced served alias is priced by the requested model even when its answer
  reports zero cost. Request numbers belong to the `request_metering` scope; a re-executed paid request
  uses the next unused `attempt_idem` key, selected and appended in one workspace transaction. A recorded
  durable step neither resends nor recharges embedding / reranking requests on replay. Price or provider
  changes rebuild the live KB's meters and propagate them to cached retrievers and session views.
  Background refreshes run with an isolated context and charge the workspace at stage `kb`. Unknown prices
  leave optional semantic operations unavailable; budget exhaustion propagates in a durable job, while
  non-job searches keep keyword results without reranking. Non-explicit indexing commits every successful
  vector batch and marks incomplete documents `vectors_pending` with a localized reason; catch-up submits
  only rows still missing vectors. A failed explicit refresh preserves that retry, and session reads
  schedule due catch-up without waiting; catch-up itself never touches the idle marker. Explicit refreshes
  show the refusal. Venue assessment records completed literature requests in `finally`, including when an
  embedding budget pause propagates. See [provider prices](MODEL-RUNTIME.md#provider-prices-and-relays).
* Role → model resolution happens **before** the call (`orange_core.models.routing`); the
  runtime receives concrete `ModelRef`s and resolves credentials through `ProviderResolver`.
* `orange_core.agent_context.AgentContextRuntime` (inside `MeteredRuntime`, built by `build_services`) adds
  the project briefing (`ORANGE.md`, else `AGENTS.md`, plus `~/.orange/memory/`; symbolic links never
  followed) and the skills of the call's stage to `AgentCall.instructions`, quoted as data; not for
  `review_external` (someone else's manuscript). What it added is returned in `AgentResult.metadata` and
  recorded by the meter in the call's `budget.charged` event (`context`). Details in
  `docs/dev/KNOWLEDGE.md` §5.
  Task-level routing (the `models` job parameter) is applied by `ExploreServices.for_task` at the
  start of each pipeline; it is checked against the routing rules when the job is started.
* The server's stack is `MeteredRuntime(AgentContextRuntime(CachingRuntime(PydanticAIRuntime)))`; the
  cache layer exists only when `ORANGE_LLM_CACHE` is set. The briefing and the skills are added above the
  cache, so they are part of the request key: editing `ORANGE.md`, the memory or a skill changes the key
  of every request that carries them (a `replay` recording then misses with `runtime.cache_miss`). Per-provider rate limits live in the runtime
  (`orange_runtime.limits`) and are shared by every workspace, job and the chat. Details:
  `docs/dev/MODEL-RUNTIME.md`.

## 6. Durable jobs contract (`orange_core/jobs.py`)

Long-running domain pipelines are written in orange-core (`orange_core.explore.pipelines`) as
`async def pipeline(ctx: JobContext, services, params) -> result`. The job kinds are listed below
(`JobKind`; the writing and review jobs live in `orange_core.papers.writing` / `.reviewing` and follow
the same rules):

| Kind | Pipeline | Started by |
|---|---|---|
| `explore` | `explore_pipeline` | `POST …/jobs {kind: explore}` |
| `verify` | `verify_pipeline` | `POST …/points:verify`, point `verify` action; with `[points] verify_mode = "auto"` the job host's `AutoVerifier` (`orange_server/jobs/auto_verify.py`) for points queued with reason `verify_mode_auto` |
| `assess` | `assess_pipeline` | `POST …/points:assess`, `POST …/jobs {kind: assess}`, `orange point assess`; and the job host's `AutoAssessor` (`orange_server/jobs/auto_assess.py`) after a point is selected (`[venues] assess_on_select`, default on; actor `system:auto_assess`, params `trigger: "selected"`): the judge panel plus the `venue_assessor` models assess verified points against venue profiles (plan D11a option C). Verdicts only, no status change |
| `rescore` | `rescore_pipeline` | `POST …/points:rescore`, `POST …/jobs {kind: rescore}`: literature, novelty screen and judge panel again for points scored under an older `RUBRIC_VERSION` (nothing else changes) |
| `draft` | `orange_core.explore.drafting.draft_pipeline` | `POST …/points {draft: true}` (one point: resolve its papers / PDFs, then `explorer.complete_card` fills only empty fields while it is still a draft), `POST …/points:import` (read the stored notes / PDF, `explorer.extract_points`, dedupe against every point incl. archived, create drafts, then draft each), answering the open question of a draft (a new `draft` job when none holds the point), `POST …/jobs {kind: draft, params: {point_ids}}`. Results go to `progress` (`created`, `duplicates`, `outcomes`, `truncated`, `hidden_text_removed`; the web's job page lists them) |
| `scan` | `scan_pipeline` | `POST …/direction/scan` |
| `analyze` | `analyze_direction_pipeline` | `PUT …/direction` when the text changed |
| `write` | `orange_core.papers.writing.write_pipeline` | `POST …/papers/{pid}/write` (one active per paper) |
| `review` | `orange_core.papers.reviewing.review_pipeline` | `POST …/papers/{pid}/review` (one active per paper) |
| `cite_support` | `orange_core.papers.cite_support_job.cite_support_pipeline` | `POST …/papers/{pid}/cite-support` (one active per paper; runs independently of `write` / `review`) |

Rules (DBOS determinism, plan §D5):
* Everything non-deterministic or side-effecting goes through `await ctx.step(name, fn, ...)`:
  LLM calls, HTTP, reading the clock, random, writing events/files. Step results must be
  JSON-serializable (`model_dump(mode="json")`); re-validate after the step returns. Step names are
  unique within a run (they embed round, point id and item index).
* **Granularity: one `AgentCall` = one DBOS step.** The explore pipelines run each structured call
  as `ctx.step(name, _llm_step, services, spec)` (metered runtime, one bounded retry inside the
  step); `orange_runtime.durable.run_call_step` / `run_call_durably` are the same pattern for
  other callers. DBOS checkpoints the call's JSON result. A finished call is never repeated on recovery (no double charge); an
  interrupted one re-runs from scratch (steps are at-least-once). The provider bills both executions,
  so `MeteredRuntime` charges both: the one that never returned as `interrupted` (estimated from the
  next one), a re-execution under `<charge key>#attempt<n>` (`orange_core/budget/metered.py`,
  "Executions"; measured by `docs/dev/M0-CRASH-DRILL.md`). pydantic-ai's `DBOSAgent` is
  deprecated, and its replacement `DBOSDurability` is deliberately **not** used for background
  pipelines, for three reasons. It would make every model request a step. Replays would need
  every agent registered before `DBOS.launch()`, which does not fit per-call agents built from the
  routing table. And function tools are not steps under it anyway
  (`docs/dev/api-notes/dbos-durable.md`, `orange_runtime/durable.py`).
* Idempotency keys of event writes: `<job_id>:a<attempt>:<step>[:<item>]`, where `attempt` is the
  number of resumes of the job (`JobService` increments it on `run`). A step that runs twice writes
  once, and a resumed attempt never collides with an earlier one.
* State changes come last: a pipeline writes the job's report and its `job.progress` for the new
  phase *before* the `job.state_changed` (completed, paused, cancelled, blocked, waiting_input), so
  a client that sees the new state also sees the matching progress
  (`packages/orange-core/tests/explore/test_progress_before_state.py`).
* Blocking questions: create the question in a step, then `await ctx.wait_for_answer(qid)`
  (`DBOS.recv_async(topic="answer:<qid>")` in chunks, re-checking the inbox after each chunk).
  Only the affected point/branch waits; others continue.
* Control: call `await ctx.checkpoint()` between rounds / points; it raises `JobPaused` /
  `JobCancelled` when requested.
* Job states: `pending → running → waiting_input | paused | completed | failed | cancelled | orphaned`.
  `orphaned` means the workspace folder was unreachable when the run was recovered. It is **not**
  terminal: the job can be resumed (`POST …/jobs/{jid}/resume`, or `POST /jobs/orphaned/{ws}/{jid}/resume`)
  or cancelled, and it is in `JobService.ACTIVE_STATES`, so a second exploration is refused
  (`job.already_running`) while one is pending, running, waiting, paused or orphaned. The
  orphan gate runs before any DBOS operation and is not a step, so the recorded step sequence is
  the same whether or not a run had to wait.
* Jobs never move between machines or versions: `orange import` and a rollback mark every job that is
  active in the restored state `failed` with reason `jobs.needs_restart`. Maintenance that closes the
  workspace (cache move, rollback) is refused while a job of the workspace is active or being started
  (`workspace.jobs_active`).
* Workflow names `orange.job.<kind>` and `ORANGE_WF_VERSION` are persisted compatibility data;
  workflows have no recovery-attempt limit (a job may wait for an answer for weeks).
* `InMemoryJobContext` (tests, CLI dry runs) executes steps directly; `DbosJobContext`
  (`orange_server/jobs/context.py`) lives in orange-server.

**Job contracts (plan D1′; DeerFlow `batch_task`, reference rebuild — `docs/porting/README.md`).**
* *Acceptance criteria.* `JobService.create` records the kind's criteria (`orange_core.explore.acceptance.CRITERIA`,
  labels `jobs.criterion.<id>`) in `job.created` (`contract: {version, acceptance_criteria}`). They are
  checkable facts of the workspace, never model judgements: explore — `report_written`,
  `needs_input_asked`, `within_budget`; verify — `points_settled`, `scores_have_evidence`,
  `needs_input_asked`, `within_budget`; rescore — `points_settled`, `current_rubric`, `within_budget`;
  scan — `scan_written`, `scope_question_asked`; analyze — `direction_analyzed`; write —
  `outline_confirmed`, `sections_written`, `build_attempted`, `within_budget`; review —
  `review_round_recorded`, `within_budget`; cite_support — `cite_support_recorded`, `within_budget`; draft — `drafts_completed` (every requested or imported
  point drafted, waiting for an answer, stopped at its own budget or already confirmed),
  `within_budget`; assess — `venues_assessed` (every target of every assessable point has a verdict
  recorded since the job started, unless the point's own budget ran out), `within_budget`.
  `build_attempted` = a build recorded by this job (a `paper.built` event whose idempotency key
  starts with the job id, ok or not); `not_applicable` when no TeX engine was found (the job's
  progress `no_tex`), the receipt then still passes; a build from before the job does not count.
* *Verification receipt.* A workflow, control route or recovery operation ending a job as
  `completed`, `cancelled` or `failed` evaluates its criteria (`evaluate_receipt`) and appends `job.receipt_recorded` with idempotency key
  `<job_id>:receipt` (recorded once; a replay or a second run of the bookkeeping writes nothing).
  Each criterion is `passed` / `failed` / `not_applicable` (a cancelled job had no obligation to
  finish: unmet criteria are not applicable) / `error` (the check raised; the job is not affected).
  A failed job always has `passed: false`, even if its outputs meet every criterion. Otherwise
  `passed` means no criterion failed or errored. Older terminal jobs may have no receipt. The receipt never changes the job's state: it tells the
  user what to look at. It is bookkeeping outside the pipeline (no step), like the state changes.
* *Delegation ledger.* `job.created` carries `created_by` (actor) and `delegation: {via, conversation_id?,
  question_id?}` — `via` ∈ `user` (CLI / web), `chat` (the chat agent's `start_exploration`),
  `auto_verify` (`[points] verify_mode = "auto"`), `auto_assess` (the fine assessment after a select,
  `[venues] assess_on_select`), `answer` (a new verification or card draft after an answer), `api`. `GET …/jobs?via=` filters on it.
* *Capacity controller.* `[jobs] max_running` (app config, default 4, 1–64) jobs *execute* at the same
  time on this computer, across all projects (`orange_server/jobs/capacity.py`). `run_job` takes a
  slot after the workspace gate. A new job waits as `pending`. A resumed job or a job continuing
  after an answer may already be `running`. The transient `queued: true` flag identifies any slot wait. `wait_for_answer` gives the slot back
  while it waits and takes one again before continuing, so a job waiting days for an answer blocks
  nobody (the reason DBOS queue concurrency is not used: a queue slot is held for the whole
  workflow). Slots are plain asyncio state on the host's loop, never steps, so replay is unchanged.
  The limit is read at every check (a changed `max_running` applies without a restart). A queued job
  can be paused or cancelled immediately through the control route. This includes the transition
  `pending → paused`. Executing pipelines observe controls at their durable checkpoints.

**Demo mode.** With `ORANGE_RUNTIME=demo` (read by the server at start-up), `orange_server.jobs.runtime_select`
runs every pipeline on `orange_core.explore.demo`: a deterministic `FakeRuntime` that dispatches on
the prompt id, demo model ids from distinct families (a valid judge panel), and offline literature
(repository fixtures, or a small embedded list in an installed wheel). Everything generated is
tagged `[DEMO]`, nothing touches the network, and the chat route answers with a scripted stream.
`ORANGE_DEMO_LATENCY_S` delays each demo call; the crash-recovery test uses it to kill the server
mid-call. `ORANGE_DEMO_LITERATURE_LATENCY_S` delays each demo literature search, and
`ORANGE_DEMO_TRACE=<file>` makes the simulated provider append one JSON line per request and response
(the model request lines carry usage and price: the demo provider's bill), which
`scripts/m0_crash_drill.py` uses to aim its kills and reconcile the ledger.

## 7. REST + SSE API (server ↔ CLI/web)

Base `http://127.0.0.1:<port>/api` (CLI may use the unix socket `~/.orange/server.sock`).
Auth: `Authorization: Bearer <token>` (CLI, token in `server.json`) or HttpOnly SameSite=Strict
cookie obtained by the web via `POST /api/auth/session {code}` with a one-time code printed by
`orange web`. Mutating requests also require header `X-Orange-Client: cli|web`. Host and Origin
checks per §5.17. Errors: `{"error": {"code": str, "message": str, "details": {}}}`.

The SSE event payloads are typed for the web SDK: `schemas/events/*.schema.json` (exported from the
core payload models, §4) generate `web/sdk/src/events.generated.ts` — `EventEnvelope`, one payload type
per event, `EventDataByType`, `EventType`, `EVENT_TYPES` and `TypedOrangeEvent`. The SDK's
`KNOWN_EVENT_TYPES` is the generated `EVENT_TYPES`, and `contract.ts` (`EventContract`) checks the
generated envelope and `job.progress` payload against the hand-written `OrangeEvent` /
`JobProgressEventData`, so a server shape change fails the web typecheck. SSE frames and on-disk lines
are `model_dump(mode="json", exclude_none=True)`: `subject` / `idem` may be absent, and `null` values
inside `data` survive (the payload schemas accept both).

| Method & path | Purpose |
|---|---|
| GET `/version` | `{name, version, api_version: 4, min_client_version}` (no auth). `api_version` is the same number in `orange_server`, `orange_cli.sdk` and `web/sdk/src/client.ts`; raise it when a release's commands need something the server of the release before does not have, since the program is replaced while that server may still run (the CLI then says how to stop it) |
| POST `/auth/code` | bearer only: mint a one-time code (120 s, single use) for `orange web` |
| POST / DELETE `/auth/session` | exchange one-time code for cookie / sign out |
| GET/PATCH `/config` | app settings (`~/.orange/config.toml`, `AppConfig`) as JSON, never secrets; PATCH is a deep merge (`null` resets), saved with `save_app_config`, then the server refreshes its state and provider resolver. Refuses `key_ref`, secret-looking keys and keys that are not `AppConfig` settings (`config.unknown_key`). Includes `[notifications] os` (desktop notifications when a question is waiting; off by default). Used by `orange config set --app` and web Settings |
| GET/POST `/workspaces` | list / open-or-init `{path, init: bool, name?, locale?}`; `path` must be absolute or start with `~` (else 422 `workspace.path_not_absolute`); a copy of a listed project → 409 `workspace.duplicate_id` |
| GET `/workspaces/{ws}` | summary: counts by status, open questions, budget, running jobs, `last_seq` |
| GET/PATCH `/workspaces/{ws}/config`, POST `…/config/reload` | project config (orange.toml); target venues are `venues.targets: [{id, priority}]` patched here (`orange venue target …`, web Settings); a new target id that names no profile → 422 `venues.not_found`. A PATCH or reload that changes a verification input (`venues.targets` ids, `venues.save_threshold`, `venues.systems`, `budget.per_point_verify`, `mve.*`) flags the dependent points `stale` (`points/staleness.py`); reload answers `{changed, config, stale_points}`. Hand edits are taken in without a reload: `get_workspace` compares the file signature (inode, mtime, size) on every request and reloads under a lock (`OpenWorkspace.check_config_file`; a broken file keeps the last valid config and is logged once) |
| GET/PUT `/workspaces/{ws}/direction` | direction view; PUT `{text, revision}` (stale → 409) starts an `analyze` job when the text changed and returns the updated view (the checklist arrives with SSE `direction.analyzed`) |
| POST `/workspaces/{ws}/direction/subdirections` | `{selected: [ids], revision}` |
| POST `/workspaces/{ws}/direction/scan` | start a `scan` job (route lives with the job routes) |
| GET/POST `/workspaces/{ws}/points` | list (filters `status`, `origin`, `archived`) / add `{idea, title?, hypothesis?, method?, dataset?, datasets?, papers?, pdfs?: [{name, content_base64} \| {path} \| {name?, stored: {path, sha256}}], venue?, draft?}`: PDFs are checked (`%PDF-`, ≤ 5, ≤ 10 MiB uploaded / 50 MiB by path; a `stored` one must be a file directly in `references/pdf/` of this workspace with that SHA-256; 422 `points.pdf_rejected` with `details.reason`) and stored as `references/pdf/<sha12>-<name>.pdf` (git-ignored, never exported); an unknown `venue` → 422 `venues.not_found`; `draft: true` creates a `draft` point and answers with `draft_job` (the `draft` job id, `null` when no job host runs) |
| POST `/workspaces/{ws}/points:pdf` | `{name, content_base64}` → 201 `{name, path, sha256, size}`: stores one PDF (≤ 10 MiB) under `references/pdf/` for a point about to be added (`pdfs: [{stored: {path, sha256}}]`). The web uploads each PDF in its own request, so every body stays under the 16 MiB cap of the security middleware; same refusals as `pdfs` |
| GET/PATCH `/workspaces/{ws}/points/{pid}` | detail / edit (`revision` required) |
| POST `/workspaces/{ws}/points/{pid}/confirm` | `{revision?, patch?}`: confirm a card draft (`draft` → `unverified`, `confirm_draft`; open draft questions cancelled; queued at once with `verify_mode = "auto"`); not a draft → 409 `point.invalid_transition`; `patch` with a field that is not editable → 422 |
| POST `/workspaces/{ws}/points/{pid}/{action}` | `verify, select, start_work, advance_stage, complete, archive, restore, purge, pin, unpin, pause, resume`; `verify` only queues (`enqueue` / `request_verify` / `retry`, or `recheck` of a verified / below_bar / rejected point flagged `stale`; else `details.reason = not_stale`); `start_work {stage?}` selected → in_progress; `advance_stage {stage, reason?}` (back needs a reason: `stage_backward_needs_reason`; `stage_missing`, `stage_unchanged`); `select {revision, direction_confirmed, primary_venue}` answers the point plus `fine_assessment: {target, planned, reason}` (what the `AutoAssessor` does next: `planned`, else `disabled`, `no_primary_venue`, `venue_not_found`, `tier_target`, `legacy_scores`, `not_scored`, `up_to_date`, `already_running`, `unavailable`); `archive {reason?, negative_memory?}` (`negative_memory: true`: explorations do not suggest the idea again; on an archived point the two change its reason / add the block without a restore, `reason: ""` removes a typed reason, nothing to change → 409 with `details.reason = already_archived`; the point detail says with `archived_by_user` and `archive_reason_typed` whose block and whose words they are); `purge {confirm: true}` archived only (no confirm → 422 `point.purge_not_confirmed`), 204; `resume` of a point paused by its own budget while that budget is used up → 409 `budget.point_exhausted` |
| POST `/workspaces/{ws}/points/{pid}/evidence` | `{revision?, plan_seq?, metric, split?, better, method, baseline, ablation?, rigor?, rigor_notes?, dry_run?}`: experiment evidence from imported runs (`docs/dev/EVIDENCE.md`); `point.evidence_recorded`; `dry_run` writes nothing and answers with the `revision` and the `plan_seq` it was computed from (send them when recording; another one by now → 409 `conflict`; a run imported since is no conflict, the evidence then names it as not used); with a locked experiment plan `evidence.plan` says what it knows about two rigor items; refusals 422 `point.evidence_runs_refused` / `point.evidence_split_ambiguous` / `point.evidence_metric_unknown`, 409 `point.evidence_refused` |
| GET `/workspaces/{ws}/points/{pid}/plan`, PUT `…/plan`, POST `…/plan/lock`, `…/plan/match`, `…/plan/verdict`, GET `…/plan/export` | the experiment plan (`orange_core.plans`; Orange runs nothing of it): draft `{plan \| null, draft_seq}`; lock `{plan?, reason?, count_earlier_runs?, draft_seq, plan_seq}` as the next version; say what runs and values are `{runs?, values?, plan_seq}`; the user's verdict `{verdict \| null, note?}`; the sheet as a Markdown attachment (`?version=&draft=`). All but the export answer with the same view: draft, versions, `current` and `comparison` (the plan beside the results), `target`; another `draft_seq` / `plan_seq` by now → 409 `conflict`; refusals in `routes/plans.py` |
| POST `/workspaces/{ws}/points/{pid}/scores/{dimension}/review` | `{revision?, value?, note}`: settle a score flagged `needs_human_review` (keep the mean or set 0–5); `point.score_reviewed`; refusals 409 `point.score_review_refused` (`not_scored`, `not_flagged`, `legacy_scores`) |
| POST `/workspaces/{ws}/points/{pid}/sync` | import edits of the generated `point.md` |
| GET `/workspaces/{ws}/judgement`, POST `…/judgement:withhold`, POST `…/judgement:claim` | what the explorers of an exploration started now are told about the user's opinions, word for word, and what is held back / hold back or pass on again `{ids, withheld}` / whose the opinions in an imported project are `{mine}`. All three answer `{enabled, passed_on: {lines: [{text, ids, source}], count, left_out}, withheld, imported, ratings, table}` (`routes/judgement.py`) |
| GET `/workspaces/{ws}/ratings/next`, POST `…/ratings:seen`, POST `…/ratings:skip` | the blind card to rate next `{job_id, done, size, pid, digest, ticket, card, score_seen, seen_on}` (nothing of Orange's judgement; `score_seen`: `yes`, `no` or `unknown`, whether the web page has shown its score on this computer) / `{ids}` are on the screen with their score (204; kept in the Orange home, also for a read-only project) / do not offer `{pid}` again, or `{rest: true, job_id?}` the rest of the set |
| POST `/workspaces/{ws}/points/{pid}/rating` | `{answer, reason?, known_work?, digest, ticket?, seen_before}` → `{rating, orange, point: {id, title, revision, status, note_withheld}}`; `point.rated`. Registered before `…/{action}`. 409 `point.rating_changed` (another text by now), `point.rating_refused` (a draft); the same answer again writes nothing |
| POST `/workspaces/{ws}/points:verify` | batch verify `{ids, depth?}` → `verify` job (route lives with the job routes) |
| POST `/workspaces/{ws}/points:import` | `{name?, content_base64? \| path? \| text?, venue?, max_points? (1–30, default 10), models?}`: notes (`.md`, `.markdown`, `.txt`, ≤ 2 MiB) or a PDF (≤ 10 MiB uploaded, 50 MiB by path) stored in the workspace cache (`imports/`) → 202 `draft` job; refusals 422 `points.import_rejected` (`details.reason`: `no_source`, `two_sources`, `unsupported_type`, `too_large`, `empty`, `not_utf8`, `not_pdf`, …); the job fails with `points.import_source_missing` (409) when the stored file is gone and `points.import_failed` (502) when the extraction call fails (route lives with the job routes) |
| POST `/workspaces/{ws}/points:rescore` | `{ids?, dry_run?, budget?}`: `dry_run` → 200 `{point_ids, skipped, estimate}` (estimate `{points, judges, amount, per_point, currency, basis}`: median of the ledger's earlier calls per role, else catalog prices); otherwise 202 `rescore` job; nothing to re-score → 422 `points.nothing_to_rescore` |
| POST `/workspaces/{ws}/points:assess` | `{ids, targets?, budget?, models?, dry_run?}` (`targets`: profile ids or short names, at most 20; omitted: each point's primary venue, its own venue, then the configured targets): `dry_run` → 200 `{point_ids, skipped, targets}` (`targets`: point → profile ids); otherwise 202 `assess` job; an unknown target → 404 `venues.not_found` (`details.unknown`); nothing assessable → 422 `points.nothing_to_assess` (`details.skipped`: `not_found`, `archived`, `rejected`, `verifying`, `not_verified`, `not_scored`, `legacy_scores`) |
| GET `/workspaces/{ws}/questions`, GET `…/questions/{qid}` | inbox (`status=open` default). With `[notifications] os = true` the server shows a desktop notification when a question is created (`jobs/question_notify.py`, throttled to one per workspace per 60 s, fresh events only) and at the 12-hour reminders (`jobs/reminders.py`); it shows only the question id and its first line, in the workspace UI locale, and stays on this computer |
| POST `/workspaces/{ws}/questions/{qid}/answer` | `{answer, option_index?}`; an option plus a note is stored as `"<option> — <note>"`. A direction answer is applied at once (scope → sub-directions selected, or the scope question asked again; clarification → `clarifications.md`); a point question whose job ended starts a `verify` job for the point when no exploration is active |
| GET/POST `/workspaces/{ws}/jobs` | list / start `{kind: explore|verify|scan|analyze|rescore|draft|assess, params}`; explore / scan without a direction text → 422 `direction.empty`; `params.models` (task-level routing, also on `/points:verify`, `/direction/scan`, `/papers/{id}/write|review|cite-support`) → 422 `jobs.invalid_params` / a routing error before the job is created |
| GET `/workspaces/{ws}/jobs/{jid}` / POST `.../{pause,resume,cancel}` | status / control (`resume` also continues an `orphaned` job; a job paused for budget while that budget is still used up → 409 `jobs.budget_exhausted`). A cancelled exploration gets a report (outcome `cancelled`) and a final `job.progress` (phase `done`) |
| GET `/workspaces/{ws}/jobs/{jid}/report` | markdown report |
| (job JSON) | every job carries `contract` (acceptance criteria), `receipt` (verification receipt once it ended), `created_by`, `delegation` (`via`) and `queued` (waits for a `[jobs] max_running` slot); `GET …/jobs?via=user|chat|auto_verify|auto_assess|answer|api` filters (§6 "Job contracts") |
| GET `/jobs/orphaned`, POST `/jobs/orphaned/{ws_id}/{jid}/{resume|abandon}` | jobs whose workspace was unreachable at recovery |
| GET `/workspaces/{ws}/venues` | available profiles (with `stale_fields`, `low_confidence_only`, `verified`, `imported_ranks`) + configured targets, the evaluation basis `systems` (canonical ids) and `available_systems` (a basis id without a registered system or list: `missing: true`; `docs/dev/VENUES.md`) |
| GET/PUT/DELETE `/venues/profiles/{kind}/{slug}`, GET `…/export`, POST `/venues/profiles/{draft,check,import}`, GET/PUT/DELETE `/venues/profile-files/{layer}/{name}` | own venue profiles (`docs/dev/VENUES.md` §1; request and answer shapes in `routes/venue_profiles.py`). A change appends `venue.profile_changed`; `OpenWorkspace.check_venue_files` (run on every workspace request) reloads changed profile files and appends `point.verdicts_outdated` for the verdicts made with another content |
| GET/POST `/venues/imports`, DELETE `/venues/imports/{key}` | ranking lists in `~/.orange/venues/imports`: list (`{items: [{…, attributions, attribution_texts}], downloads: {ccf, doaj}, official_pages: {ccf}}`, the hosts each download contacts and the page to open in a browser when the site refuses automatic downloads) / import a CSV `{path \| content_base64, filename?, system?, edition?, tier?, source?, license?, venue_type?, workspace?}` (no edition column and no `edition` → 422 `venues.import_failed`, `details.hint = edition`; a CSSCI / CSCD list without tiers and no `tier` → `details.hint_tier = tier`; a `path` not ending in .csv / .tsv / .txt → `details.reason = suffix`; errors never echo file content) / remove (unknown key → 404 `venues.import_not_found`); the imports folder locked by another writer for 30 s → 409 `venues.imports_busy` |
| POST `/venues/imports/ccf` | the official CCF list from a PDF the user saved from the CCF site `{content_base64, workspace?}` (no path, no file name; at most 10 MiB of PDF): same parser, reconciliation and stored result as the CCF download, www.ccf.org.cn never contacted; allowed in demo mode and with `external_search = off` (then without new ISSNs); a file that is not the list → 422 `venues.ccf_file_rejected` (`details.reason`); an official list replaces everything stored for that edition, a failed download never overwrites it (`docs/dev/VENUES.md` §4) |
| GET `/venues/ranks?q=&systems=` | offline lookup in the imported lists by ISSN, name or short name, with attribution lines |
| POST `/venues/downloads/{ccf,doaj}` | explicit download of an open list `{workspace?}` (official CCF PDF + OpenAlex when enabled + ccf-deadlines / DOAJ CSV), parsed off the event loop; demo mode or `external_search = off` → 409 `venues.offline`; a redirect to a host outside the download's list → 502 `venues.host_refused`; the CCF site refusing the automatic download with no open data either → 502 `venues.ccf_site_refused`; network or format failure → 502 `venues.download_failed`; imports folder busy → 409 `venues.imports_busy` |
| GET `/venues/facts?q=&workspace=` | OpenAlex facts of a venue (only the name / ISSN is sent; cache only when the project's literature access is off), its imported ranks and DOAJ entry |
| GET `/workspaces/{ws}/budget`, POST `…/budget/raise` | budget + ledger summary / add budget (project, one job or one point; a point raise resumes the point if its budget had paused it: `resumed_points`); a scope without a limit → 409 `budget.no_limit`, a finished job → 409 `budget.job_finished` |
| GET `/workspaces/{ws}/budget/report?job=&since=` | cost baseline (M0 P1-4): P50 / P90 of tokens, cost and literature requests (per service) per point, per point all in, per verification and per stage; median verification cost vs `[budget] verify_cost_target` (`docs/dev/COST-BASELINE.md`) |
| GET `/workspaces/{ws}/events` | SSE; `id:` = event seq; resume with `Last-Event-ID` or `?since=` |
| POST `/workspaces/{ws}/chat` | AG-UI run (foreground orchestrator agent; approvals as interrupts); the instructions carry the project briefing and the names of the conversation's attached files, and its knowledge tools also search those files (`threadId`). History is server-held; tool results streamed to the client are redacted (`orange_core.secrets.redact`), the model still sees the full result |
| GET `/workspaces/{ws}/conversations?limit=`, GET/PATCH/DELETE `…/conversations/{cid}` | the server-held chat history (`orange_runtime.chat_history`, scope `local`): list newest-first summaries `{items}` (`limit` ≤ 200) / reopen one as AG-UI messages plus `pending_tool_call_ids` and approval `interrupts` (404 `chat.conversation_not_found`) / rename `{title}` (409 `chat.conversation_conflict`, 422 `chat.title_invalid`) / delete (204, also drops the conversation's attachments; 409 `chat.conversation_active` while a run of that thread is in progress, and a new chat run of a thread being deleted is refused with 409 `chat.conversation_deleting`). Rename and delete are allowed in read-only workspaces (the store is the local cache); a `cid` over 200 characters is 404 |
| GET/POST/DELETE `/workspaces/{ws}/chat/{thread}/attachments`, DELETE `…/attachments/{name}` | files attached to one conversation (the `session` knowledge layer): list with `limits` / add `{name, content_base64}` or `{path}` (`overwrite?`; 422 `kb.session_attachment_rejected` with `details.reason` `unsupported`, `too_large`, `too_many`, `exists`, …) / remove one / drop them all (the web does this when the conversation is deleted, or for a draft that never got a message; idle attachments also expire after a day); `thread` must match `[A-Za-z0-9][A-Za-z0-9_-]{0,127}` |
| GET `/models`, GET/PUT `/models/routing` | catalog (each model with its catalog `type`; plus Orange's own `local:` models, with `installed`, `component` and `dimensions`); routing per scope `app|project` (`roles` with their `kind`: `chat`, `embedding`, `reranking`, `none`; effective `fallbacks` with `fallback_source`, the scope's own `fallbacks_at: {app, project}`, `panel: {app, project}` for panel roles, `from_panel`, and per-role `warnings` — pinning notes `models.pin.*`, dropped fallbacks, an ignored single model `models.warning.panel_role_model_ignored`, invalid panels `errors.models.*`). PUT writes `roles`, `fallbacks` and `panels` at one scope (`null`/`[]` clears). Panel roles (judge) take only a panel: a non-empty single model or fallback list → 422 `models.panel_role`; a panel is validated for size / families (422 `models.panel_too_small` / `models.panel_single_family`) and stored as given (stripped, de-duplicated; pinning happens at run time). A `panels` entry for an unknown role → 422 `models.role_unknown`, for a known non-panel role → 422 `models.not_panel` (clearing stays allowed for any name). A catalog or `local:` model of the wrong kind for a role → 422 `models.kind_mismatch`, a `local:` name Orange does not have → 404 `components.unknown_model` (other models the catalog does not know are accepted); in demo mode `demo: true` and the demo-routed roles show `source: demo` |
| GET `/components`, GET `/components/{id}`, POST `…/install`, POST `…/cancel`, DELETE `/components/{id}`, POST `…/check` | optional components: list / detail (state, progress, error, log tail, record) / install `{accept_license?}` → 202, runs in the background (licence needing review → 422 `components.license_not_accepted`; one at a time → 409 `components.install_running`; no uv / Docker → 424; disk → 507) / cancel / remove → 204 (idempotent; 409 `components.install_running` while this or another Orange process installs it: remove holds the component's install lock) / self-test (`docs/dev/COMPONENTS.md`) |
| GET/POST `/providers`, PATCH/DELETE `/providers/{id}`, PUT `…/key`, PUT `…/enabled`, POST `…/test` | Provider setup, pricing and diagnostics. Keys stay in the secret store. |
| GET `/providers/{id}/models?refresh=`, GET `…/usage?workspace=` | [Discovered models, effective prices and role references](api-notes/relay-core.md) |
| GET/POST `/apis`, POST `/apis/{id}/test` | non-model APIs (plan §5.9): every known literature service with role, `enabled`, `ready`, `opt_in`, `terms`, today's requests, OpenAlex `credits` and the `rate_limit` status; save `{id, kind?, api_key?, mailto?, enabled?}` (keys never echoed); the test makes one light request and counts it (`docs/dev/LITERATURE.md` §4) |
| PUT `/providers/{id}/zero_data_retention` | `{zero_data_retention}`: the user's statement that their account has a zero-data-retention agreement (Orange cannot verify it); `[privacy] zdr_only` then accepts the provider (`zdr` in the provider JSON; local providers count too). The provider JSON also carries the preset's `data_policy` (training use, retention, source, checked date) |
| GET `/privacy/dataflow?workspace=` | data-flow report (`orange_core.privacy.dataflow`, `docs/dev/PRIVACY.md`): every feature that can contact something outside this computer — hosts, what is sent, when, status `active` / `off` / `refused` (by a project privacy mode) / `local` (kept on this computer: enabled crash reports) with a reason; models per role with locality, data policy and `refused_by` |
| GET/DELETE `/crash-reports`, GET `/crash-reports/{id}` | the scrubbed local crash reports (`[telemetry] crash_reports`, off by default); never sent anywhere |
| GET `/permissions?workspace=` | the chat agent's permission settings (`[permissions]`): app and project levels, the effective policy, the app-only `project_may_relax` flag, `ignored_project_settings` (kind and requested value or rule), `problems` (rules naming unknown tools), `reviewer_routed` and every tool's decision per mode. Edits go through PATCH `/config` / PATCH `…/config` (`permissions`); a rule naming an unknown tool or group → 422 `permissions.unknown_tool` |
| PUT `/providers/{id}/self_hosted` | `{self_hosted}`: "I run this model server myself", recorded for the current host (`self_hosted_host`); only then does `[privacy] local_models_only` accept a non-loopback `base_url` (`locality`: `this_machine` / `own_server` / `remote`; `self_hosted_issue` when a flag does not count) |
| GET `/compute/backends`, PUT/DELETE `/compute/backends/{id}`, POST `…/test` | compute servers (`[compute.backends.<id>]`, never a password or key); the test is an SSH connection check (`docs/dev/COMPUTE.md`) |
| PUT `/workspaces/{ws}/compute/default` | `{backend}` → `[executors] default` |
| GET `/workspaces/{ws}/experiments`, GET `…/runs`, GET `…/runs/{rid}` | experiments, run summaries (`?experiment=&point=&mark=`; each carries `cost` when the import recorded one), run detail with `run.json`, ledger entries and `data_manifest` `{recorded, current, status: match\|differs\|not_recorded\|no_manifest}` |
| GET `/workspaces/{ws}/runs/{rid}/curves` | metric curves of the run's own `metrics.jsonl` (read-only, no event / no file): `{run, source: {file, sha256}\|null, metrics, series: [{name, split, seed, unit, x: step\|index, points, count, downsampled}], truncated, skipped, lines}`; `?metric=` optional, repeatable (≤ 50, each ≤ 200 chars); a missing / linked / special file → `series: []`, `source: null`; void runs can be viewed (`docs/dev/COMPUTE.md` §10) |
| GET `/workspaces/{ws}/ledger` | the evidence ledger oldest first: `{items: [entry + citable, mark, experiment_id, point_id], total}`; `?experiment=&point=&run=&metric=&citable=&limit=&offset=` (`limit` default 200, max 2 000; `metric` exact; ids normalised / refused like `list_runs`) |
| POST `/workspaces/{ws}/runs:import`, POST `…/runs/{rid}/mark` | import a results folder (absolute local path, validated; the same files twice → 409 `run.already_imported` unless `allow_duplicate`; warning `data_manifest_differs` when the run recorded another data manifest; `plan`: what the run is in the experiment plan of its point and what is still to run, null without one; `point` alone adds the run to the experiment of the plan) / mark `for_paper` / `void` (final) / `none` (stale `revision` → 409 `conflict`) |
| GET/POST `/workspaces/{ws}/references`, POST `…/references:from-points`, POST `…/references:import-preview`, POST `…/references:import`, POST `…/references:verify`, POST `…/references:check-retractions`, GET/DELETE `…/references/{citekey}`, POST `…/references/{citekey}/confirm`, POST/GET `…/references/{citekey}/fulltext` | the reference library (`?status=all\|citable\|unverified\|retracted` → `{items, counts}`) / add a known work with verification `{text \| identifier \| title, authors?, year?, citekey?, allow_unverified?}` (201; not verified → 422 `references.not_verified` with `issues`, `issue_details`, `candidates`) / the works points name `{points, keys?}` → `{items: [{key, outcome, citekey?}]}` / preview `{content_base64}` and import `{content_base64, sha256, entries?}` exported reference lists (RIS, EndNote, NoteExpress, RefWorks, BibTeX) as unverified without touching literature services (422 `references.import_unreadable` / `import_too_large` / `import_too_many`, 409 `references.import_changed`; allowed in demo mode, preview also read-only) / batch-verify unverified entries `{citekeys (1..100)}` → `{items, offline}` / re-check retraction status `{citekeys?, paper?, force?}` → the report / one entry, remove (`?revision=`) / confirm by hand `{note, revision?}` / download the open-access full text `{prefer?: auto\|source\|pdf, refresh?}` (409 `references.offline` in demo mode or with literature access off) and read its parsed text (`docs/dev/REFERENCES.md`) |
| GET/POST `/workspaces/{ws}/datasets`, POST `…/datasets:import`, GET/PATCH/DELETE `…/datasets/{did}`, POST `…/datasets/{did}/rehash`, GET/POST `…/data/manifest`, POST `…/data/manifest:check` | dataset registry (`docs/dev/COMPUTE.md` §11): list with status `ok\|changed\|missing`, the manifest status and `runs_data_differs` / register files already under `data/raw\|processed/` `{path, name, source?, license?, version?, description?, citation?}` / import a local file or folder `{path (absolute or ~), name, kind?, …}` (links leaving it → 422 `data.import_symlink_escape`; limits → 413 `data.import_too_large`; disk → 507 `data.storage_failed`; a path already registered → 409 `data.already_registered`) / detail, metadata edit `{revision?, …}` (stale → 409 `conflict`), unregister (files kept) → 204 / rehash `{dataset, changed}` / manifest status, regenerate `MANIFEST.sha256` + `DATASHEET.md` / `:check` reads and hashes every data file (files never hashed on this computer, status `unchecked`, become `ok` or `changed`) |
| GET `/workspaces/{ws}/figures`, GET `…/figures/{name}`, GET `…/figures/{name}/preview`, POST `…/figures/{name}/provenance`, POST `…/charts`, POST `…/figures/{name}/redraw`, GET/POST `…/tables`, GET `…/tables/{name}` | figures of `results/figures/` with provenance status (`ok\|missing\|invalid\|mismatch\|generated`), runs and marks / detail with chart data / preview (an Orange chart's SVG or a PNG/JPEG; PDF → 404 `results.no_preview`; `nosniff`, sandbox CSP, `no-store`) / register the provenance of a figure made elsewhere `{generator: code\|author, script?, runs?, entries?, note?, overwrite?}` / draw a chart from the ledger `{name, kind?, metrics, runs?, split?, x?, title?, y_label?, width_mm?, overwrite?}` → 201 (ambiguous split → 422 `results.ambiguous_values` with `details.splits`; a user's file is never overwritten → 409 `results.figure_exists`) / draw an Orange chart again from the entries it shows `{width_mm?}` (409 `results.chart_not_redrawn`) / tables from the ledger `{name, metrics, runs?, split?, paper?, overwrite?}` → 201 (`\ov` cells; `paper` also writes `papers/<ID>/tables/`) (`docs/dev/WRITING.md` §7) |
| POST `/workspaces/{ws}/repro`, GET `…/repro/{name}` | export a reproduction package `{paper?, runs?, out?, zip?, include_code?, include_plan?}` → 201 (nothing selected → 422 `repro.nothing_to_export`; never overwrites → 409 `repro.destination_exists`; default `results/repro/`) / download a zip of `results/repro/` (`docs/dev/COMPUTE.md` §12) |
| POST `/workspaces/{ws}/papers:pack`, GET `…/papers/packs/{name}` | export a writing package `{points, venue?, out?, zip?}` (unknown point → 404 `point.not_found`; never overwrites → 409 `papers.destination_exists`; default `papers/packs/`) / download a zip of `papers/packs/` (`docs/dev/WRITING-PACK.md`) |
| GET/POST `/workspaces/{ws}/papers`, GET `…/papers:templates`, GET `…/papers/{pid}` | paper projects: list (`?all=`) / create `{title, type?, paper_language?, venue?, template?, points?, experiments?, runs?, authors?, keywords?, prefix?}` (an AI author → 422 `papers.ai_author_forbidden`) / templates / detail (`docs/dev/WRITING.md`) |
| POST `…/papers/{pid}/{values,lint-numbers,cite-check,build}`, GET `…/papers/{pid}/{values,gates,pdf}`, POST `…/papers/{pid}/mark` | regenerate `orange-values.tex`; the read-only values view (GET `values`: the same shape plus `keys_used`, `unknown_keys`, and `keys_error` when the body cannot be read — nothing written, no event); number check; citation gate (+ `library.bib`; first re-checks the retraction status of the cited works unless `{recheck_retractions: false}`: `retractions` / `retractions_error`); synchronous safe build `{engine?, timeout_s?}` (a failing build is `ok: false`, no TeX → 424 `papers.tex_not_found`); failing submittable gates; the PDF (`?inline=true` serves the same bytes for the browser's own viewer in a same-origin iframe: `inline` disposition, `X-Frame-Options: SAMEORIGIN`, `frame-ancestors 'self'`, `nosniff`, `no-store` — no `sandbox` / `object-src`; other query params ignored); status actions `{action, reason?, revision?}`. The paper carries `history` (its timeline) and `last_build.issues` (first errors / warnings with file and line) |
| POST/GET `…/papers/{pid}/word`, GET `…/papers/{pid}/word/file` | one-way Word export with the build's gates through the user's pandoc `{csl?, reference_doc?, timeout_s?}` (a failing export is `ok: false`; no usable pandoc → 424 `papers.pandoc_not_found`, bad option → 422 `papers.word_option_invalid`, parallel → 409 `papers.word_running`) / last report / the DOCX whose hash was recorded; event `paper.word_exported` (`docs/dev/WRITING.md` §11) |
| GET `…/papers/{pid}/build/log`, GET `…/papers/{pid}/sections`, GET `…/papers/{pid}/sections/{name}`, GET `…/papers/{pid}/ai-use` | read-only views for the web paper page: the end of `build/main.log` of the last build (`log: null` when TeX did not run); the section files; one section's LaTeX source (not a section of the paper, or a link → 422 `papers.section_invalid`); the AI-use ledger with the statement the next build typesets (`docs/dev/WRITING.md` §9) |
| POST `…/papers/{pid}/write`, GET/POST/PUT `…/papers/{pid}/outline`, GET `…/papers/{pid}/references`, POST `…/papers/{pid}/references/{rid}/{accept,dismiss}` | start the `write` job `{sections?, engine?, timeout_s?, budget?}` (202; refusals: 404, `papers.invalid_transition`, `papers.ai_text_prohibited`, `papers.writing_running`); the outline `{markdown, outline, status, question_id, sha256}` / confirm or revise it `{action, note?}` (answers the job's blocking question) / the user's own edit `{markdown, sha256}` before it is confirmed (stale `sha256` → 409 `conflict`, confirmed → 409 `papers.outline_not_pending`); proposed references (verified candidates) / accept one into the library `{candidate}` or dismiss it (`docs/dev/WRITING.md` part 2) |
| POST `…/papers/{pid}/review`, GET `…/papers/{pid}/reviews`, GET `…/papers/{pid}/reviews/{round\|latest}`, POST `…/papers/{pid}/review/accept`, GET/POST `…/papers:review-external` | start the `review` job `{rounds?, revise?, engine?, timeout_s?, budget?}` (202; refusals: 404, `papers.invalid_transition`, `papers.review_running`); the pre-submission self-check rounds / one round with its Markdown and response; accept the latest round's open blockers (all, or the ticked `items`) or waive the self-check `{reason, items?}`; the external-review preflight (GET: `{models, needs_confirmation, remote_fallbacks, warning, default_dir}`) and review someone else's manuscript (POST `{path \| name + content_base64, out?, confirm_remote?}`, exactly one source; an upload ≤ 10 MiB is validated, kept in a private temp folder outside every workspace and deleted after the review; 409 `papers.external_review_remote` unless every reviewer is local or the run is confirmed; results only under `~/.orange/reviews/external/` or `out`; the response carries `items`) (`docs/dev/WRITING.md` part 3) |
| GET/POST `…/papers/{pid}/cite-support` | citation support check (`docs/dev/WRITING.md` part 5): read-only report, Markdown, fresh item ids and call estimate (`?refresh=`; no writes, no model/embedding calls; 422 `papers.source_unreadable` when a section cannot be read) / start the `cite_support` job `{budget?, models?, refresh?}` (202; refusals: 404, `papers.invalid_transition`, `papers.file_link`, `papers.source_unreadable`, 409 `papers.cite_support_running`; runs independently of `write` and `review`) |
| GET/POST `/kb`, GET/POST `/skills` | knowledge packs and skills by layer; POST `/kb` `{path, scope, workspace?, kind: auto\|pack\|files, subdir?, overwrite?, replace?}` adds a pack or Markdown / text / PDF files and folders, indexed in the background when a workspace is given (`indexing: true`) |
| GET `/skills/overrides?workspace=`, POST `/skills/{name}/override`, GET `/skills/{name}/diff`, POST `/skills/{name}/keep`, GET `/skills/{name}/scripts`, POST/DELETE `/skills/{name}/confirm` | builtin-skill override lifecycle (plan §5.8, §5.17 item 9; `orange_core.skills.manage`): list the copies whose builtin changed or was removed `{items}` / copy a builtin into a writable layer `{scope, workspace?, overwrite?}` (201; 409 `skills.exists`) / the copy→builtin and builtin-as-copied→builtin diffs (untrusted text) / keep my copy (re-points its source at the builtin now; 409 `skills.builtin_removed`) / the script files + strict hash for informed consent / record consent `{scope, workspace?, expected_sha256?}` (409 `skills.changed` when the files changed since) or withdraw it `{revoked}`. Without `scope`, the nearest writable layer with the skill is used (project when a workspace has one, else user; 404 `skills.not_found`). Scripts are never run automatically |
| GET `/kb/status?workspace=&locale=` | index health per layer (files, passages, failures, hidden text, rebuild reasons), the embedder / reranker wiring (`state`: `unset`, `ready`, `pending`, `unusable` with a `reason`; embedder `reason_message` is localized), `watch`, the running / last background refresh. Pending probes refused for `price_unknown` / `budget_exceeded` keep that reason without a five-minute cooldown |
| POST `/kb/refresh` | `{workspace?, rebuild?, wait?, locale?}`: index changed files now (`rebuild`: from scratch); a workspace with a pending vector size first retries its probe strictly and returns a localized price / budget refusal; `wait` returns the report, else 202 while indexing runs in the background (behind a refresh already running) |
| GET `/workspaces/{ws}/cache`, POST `…/cache/move` | cache location `{location, path, other_chats, size_bytes, storage_warnings}` / move it `{to: home|workspace}` (maintenance, below) |
| GET `/workspaces/{ws}/history?limit=&skip=`, GET `…/history/{version}`, POST `…/history/{version}/rollback` | saved versions `{status: ok|no_repo|unavailable, items: [{commit, short, at, subject, author_name, by_orange, reasons}], has_more, hide_git, auto_commit}` / rollback preview (`changed_files`, `blockers`, `can_rollback`; changes nothing) / roll back `{confirm: true}` (maintenance, below) |
| GET `/doctor` | health checks (with `?workspace=`: also `schema` and `cache`); `tex` reports the engine a paper build would use (`orange_core.papers.engine.engine_report`, reused for 60 s): `info` when TeX Live or the TeX Live Docker image builds, `warn` with a hint when nothing does; `pandoc` reports whether the optional Word export can run (`info` when usable or missing, `warn` when too old or without Lua); `tex_biber` / `tex_tectonic` when biber does not start / Tectonic is installed (its builds are refused); `skill_overrides` warns when a copied builtin changed or was removed in this Orange version (user layer machine-wide, project layer per workspace) |
| GET `/updates`, POST `/updates/check` | installed version, `[updates]` settings (`channel`, `auto_check`, `remind`), `feed_host`, the cached last check (`checked_at`, `latest {version, tag, prerelease, published_at, url}`, `update_available`, `error {code, message, at}`), `can_check`, `update_command` (no network) / read the release list now and answer the same (demo mode → 409 `updates.offline` unless the list is a local file, the same rule as `orange self check|update`; feed errors → 502 `updates.feed_not_found` \| `feed_unavailable` \| `feed_invalid`; bad `feed_url` → 422 `updates.feed_location_invalid`). The server never installs (`packaging/README.md` §8) |

Maintenance (`WorkspaceManager.maintenance`, used by the cache move and the rollback): requests for the
workspace get 503 `workspace.busy` meanwhile. It is refused with 409 `workspace.jobs_active`
(`details.jobs`) while a job is active or being started. The `Workspace` object is closed under its write
lock (stale writers get `workspace.closed`, SSE streams end and clients reconnect with `?since=`), the
operation runs, and the workspace is reopened, also after a failure. `WorkspaceRef` (open / init / summary)
carries `storage_warnings`, `cache_location`, `schema_version` and `read_only`.

Route ownership: `routes/jobs.py` serves every endpoint that starts or controls a job, including
`POST …/direction/scan`, `POST …/points:verify`, `POST …/points:rescore`, `POST …/points:assess` and the orphan routes. `routes/direction.py` serves
GET/PUT direction and the sub-direction selection, and asks the job host for the `analyze` job.

Wire shapes that differ from the engine:
* Direction: the engine's `kind` is `coarse | detailed`; the API reports `rough | detailed | null`
  (`coarse` → `rough`) and `compute_need` → `compute` for sub-directions.
* `job.progress` data: `{progress: {round, max_rounds, phase, agents: [{role, activity,
  activity_key, args}], points_added, points_dropped, rounds_completed, idle_rounds, verdict,
  spent, budget, currency, open_questions}, state?}`.
  `phase` is a stable key rendered as `explore.phase.<phase>`, and `activity_key` + `args` render
  `explore.activity.<activity_key>`. The free-text `activity` is only a fallback.
* Question `options` are plain strings without numbering; clients number them.

SSE frame: `id: <seq>\nevent: <type>\ndata: <event JSON>\n\n`; a `: ping` comment every 15 s.

## 8. i18n (plan §5.13)

Catalogs: `content/locales/<locale>/<namespace>.json` with flat dotted keys
(`points.status.verified`) and ICU MessageFormat values (subset: `{x}`, `{n, plural, …}` with `#`,
`{x, select, …}`, `{n, number}`). Locales: `en` (source), `zh-CN`. Each area owns its namespace
files. Python: `orange_core.i18n.t(key, locale=None, **args)`; web: react-intl reading the same
files. Three settings: `ui_locale`, `agent_language`, `paper_language`.

The i18n CI checks (plan §5.13 "CI 检查") are now complete:

* **key parity, placeholders, ICU syntax** — `uv run python -m orange_core.i18n.check`
  (`orange_core.i18n.check`), also `--error-codes` (every `OrangeError` has `errors.<code>`).
* **untranslated keys** — the same check reports a `zh-CN` message identical to its `en` source that
  still contains a Latin word (≥3 letters, placeholders removed), unless the key is in
  `UNTRANSLATED_ALLOWED` (names that read the same in Chinese: literature sources, providers,
  protocols, venue systems, tools, formats, the product; command / config / path examples; language
  endonyms).
* **hard-coded strings, Python** — `uv run python scripts/check_ui_strings.py` scans the CLI / server
  / core report output sinks for literal user-facing text (allow-list: non-letters, code-like tokens,
  product/standard names; `# i18n: allow — <reason>` pragma for justified cases, also on a `def` line
  for English prompt-input builders). `docs/dev/CI.md` §1.
* **hard-coded strings, web** — the local ESLint rule `orange/no-hardcoded-ui-text`
  (`web/eslint-rules/`) fails on literal UI text in TSX (JSX text, literal children, user-visible
  props); same token allow-list, `<code>`/`<pre>`/… and `aria-hidden` exempt. `pnpm --dir web lint`.
* **pseudo-locale screenshots** — `pnpm --dir web screens` (Playwright, `web/app/e2e/`) screenshots
  every page in `en-XA` (a run-time pseudo-localization of `en`, `web/app/src/i18n/pseudo.ts`, only
  with `VITE_ORANGE_PSEUDO=1`) and `zh-CN` at two viewports, failing on horizontal overflow, clipped
  UI text or raw message keys. CI job `web-screens`. `docs/dev/CI.md` §2.

**Retrieval language** (plan §5.13 "检索语言：不单独设置，由上面几项推导"): not a setting.
`orange_core.literature.language` derives it from the language settings and the enabled literature
sources: `"en"` whenever an international source is enabled (every built-in source is), `"zh-CN"`
added only when a Chinese-searched source is enabled *and* the workspace works in Chinese. With the
built-in sources it is always `("en",)`. `ExploreServices.retrieval_language` exposes it; durable
pipelines record it in their settings step and read it from there (replay-stable). It drives the
query-writing calls (`literature_scout.search_terms` writes its queries in it; explorer cards get an
exception instruction for `search_queries`/`queries` fields when it differs from the output language)
and `build_queries(language="en")`, which leaves CJK terms out of the queries sent to the
international databases. An English workspace's prompt instructions stay byte-identical.
`docs/dev/LITERATURE.md`, `docs/dev/EXPLORE-PIPELINE.md`.

## 9. Security baseline (plan §5.17)

127.0.0.1 only (refuse other hosts unless `--host X --insecure-remote`); Host header allow-list;
Origin must equal the server origin for browser requests; `X-Orange-Client` on mutations; token
0600; one-time code → cookie; real-path containment for file endpoints; subprocesses get a clean
env; keys only in keyring (or passphrase-encrypted file on headless Linux; `ORANGE_SECRET_<ID>`
env override for CI); zero telemetry (DBOS conductor/OTLP, HF, LanceDB, Logfire all off).
Optional components download only on an explicit install (hash-locked packages, every Qwen model file
SHA-256-pinned, digest-pinned GROBID image; install logs are redacted, URL credentials included) and
run offline: a clean env without keys or proxy, telemetry switches, and a no-network sandbox where the
OS has one (macOS `sandbox-exec`, Linux `unshare -rn`); GROBID listens on 127.0.0.1 only with
consolidation off, though Docker leaves its container network access (`docs/dev/COMPONENTS.md` §3, §8).
Updates (plan §5.16): the release list is read only on request (`orange self check|update`, the web "Check
now" button) or, with `[updates] auto_check = true` (off by default), about once a day by the running
server; in demo mode only from a local file (`ensure_feed_allowed`, CLI and server alike). The request is one GET (https or a local file; plain http and redirects to http
refused) with a generic User-Agent and nothing else about the user. Nothing installs itself: `orange self
update` asks, backs up, checks the release's `install.sh` against its `SHA256SUMS` and runs it; the server
and the web UI only remind.
Privacy and permissions — the data-flow registry and the CI egress gate, project privacy modes
(`local_models_only`, `zdr_only`), local crash reports, the chat agent's permission modes and the
approval reviewer — are described in `docs/dev/PRIVACY.md`.
