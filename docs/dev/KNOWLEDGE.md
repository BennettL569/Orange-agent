# Knowledge base, briefing and skills: how the agents get context

Plan §5.8 (layers L0–L4, skills), §D8 (BM25 + vectors + RRF + rerank, exact search), §5.7 (the
`embedder` and `reranker` roles), §5.1 (`ORANGE.md`, "Orange watches knowledge/") and §5.17 item 7
(hidden text in PDFs). This page describes what the server wires together; the module docstrings are the
source of truth for the details.

## 1. Layers and where their files and indexes live

| Layer | Sources | Index | Who searches it |
|---|---|---|---|
| `session` (L4) | `<ws>/.orange-cache/sessions/kb/<thread>/files/` — files attached to one chat conversation | next to them (`index/`) | that conversation's chat agent only |
| `project` (L3) | `<ws>/knowledge/` | `<ws>/.orange-cache/index/kb/` | every agent of the workspace |
| `references` | `<ws>/references/parsed/*.md` — open-access full texts of library entries fetched by `orange ref fetch` (read-only; third-party text, git-ignored, never exported; `docs/dev/REFERENCES.md` §4.6) | `<ws>/.orange-cache/index/kb-references/` | every agent of the workspace |
| `user` (L2) | `~/.orange/knowledge/` | `~/.orange/cache/index/kb/<embedder>/` | every workspace |
| `builtin` (L0) | `content/kb/` (read-only, checked against `SHA256SUMS.json`) | `~/.orange/cache/index/kb/<embedder>/` | every workspace |

`<embedder>` is `keyword` without an embedding model, else a slug plus a hash of the model and its vector
size, so two workspaces with different embedders never rebuild each other's shared index. (Indexes built
before this layout, directly in `~/.orange/cache/index/kb/`, are no longer read; delete them to free the
space.) `search` merges the layers with `LAYER_BOOST` (session 1.15, project 1.10, references 1.08,
user 1.05, builtin 1.0): the nearest layer wins close calls, an identical passage is returned once. The
`references` layer is indexed like the project layer (the watcher picks a newly fetched text up; a search
refreshes it first) but nothing writes into it through `/kb`: only `orange ref fetch` adds files.

The session layer (`orange_core.kb.session`) is never committed, never in `kb.lock.json` and records no
`kb.*` events. It takes Markdown, text and PDF files (at most 10 MB each, 20 files, 50 MB per
conversation). It is removed when the conversation is deleted (`DELETE …/conversations/{cid}` drops the
session via `drop_session`) or after a day without use (`sweep_sessions`, run by the watcher). Starting a
new conversation keeps the attachments — the old conversation can be reopened — except for a draft that
never got a message, whose files the web drops (`DELETE …/attachments`).

## 2. Wiring (`orange_server/knowledge.py`)

`build_services` (explore, verification, writing, reviewing) and the chat tools get a
`LiveKnowledgeBase`: a stable handle whose calls go to the workspace's *current* `KnowledgeBase`. That
object is rebuilt when the `embedder` / `reranker` routing, the probed vector size or the `[kb]` settings
change, so a routing change in Settings applies without reopening the workspace. A size probed by one
workspace bumps a server-wide probe generation that is part of every wiring's signature, so the home
wiring (`GET /kb/status` without a workspace, `orange doctor`'s home check) and the other workspaces
see it at once.

**Embedder** (`embedder` role, never required). `GET /kb/status` reports its `state`:

* `unset` — keyword search only (BM25). An index with vectors from an earlier embedder is rebuilt
  without them.
* `ready` — the embedder `orange_runtime.embeddings.build_embedder` builds for the routed model: a
  `PydanticAIEmbedder` for a provider's model, whose vector size comes from `[kb] embedding_dimensions`
  or from one probe request remembered in `~/.orange/cache/index/embedders.json`; a `LocalEmbedder` for
  Orange's own `local:qwen3-embedding-0.6b` (the optional `qwen3-embedding` component,
  `docs/dev/COMPONENTS.md`), whose size is known (1024; `[kb] embedding_dimensions` truncates it) — nothing
  is probed and nothing leaves the computer.
* `pending` — the size is not known yet; keyword search until the watcher has probed it.
* `unusable` with a `reason`: `local_only` (`[privacy] local_models_only` and a cloud model),
  `provider_unavailable`, `no_embeddings` (the provider has no embedding API), `probe_failed`,
  `not_installed` (a `local:` model whose component is not installed — nothing is downloaded; installing
  or removing it rebuilds the wiring within one watch round), `invalid_dimensions` (`[kb]
  embedding_dimensions` outside 32…1024 for the local model), `invalid_route`, `demo` (demo mode,
  `ORANGE_RUNTIME=demo`: no provider is resolved, no component worker started, nothing is probed or sent;
  the reranker likewise). The index keeps its vectors; search falls back to keywords.

**A `ready` embedder whose API fails** (offline, out of credit, 429, a vector size that no longer matches)
never stops indexing (`orange_core.kb.retriever`): embedding stops at the first failing batch, the rows of
the new and changed files are written with a null vector (vector search skips them) and their documents
are marked `vectors_pending`, so they are keyword-searchable at once; the layer's `SyncReport` carries an
`embed_failed` problem (model id and count only — never the exception text, which may hold an endpoint or
a key). A later sync that reaches the model adds the vectors from the stored rows, without reading the
files again (`vectors_added`; rows lost by an interrupted write are re-ingested instead). For
`EMBED_COOLDOWN_S` (60 s) after a failure, search uses BM25 alone instead of calling the model for every
query. `GET /kb/status` reports `vectors_pending` per layer and `retry_at`.

**Reranker** (`reranker` role, `orange_runtime.embeddings.build_reranker`, the same `Reranker` protocol of
`orange_core.runtime_api` for both): `local:qwen3-reranker-0.6b` is a `LocalReranker` (the optional
`qwen3-reranker` component; `not_installed` while it is missing); any other model an `HttpReranker`
(`orange_runtime/rerankers.py`) that calls `POST {base_url}/rerank` `{model, query, documents, top_n}` →
`results[].index` + `relevance_score` (or `score`) — the API of vLLM (`--task score`), Jina, Xinference and
LocalAI. Anthropic and Gemini providers have none (`no_rerank`). The best `RERANK_CANDIDATES` (20) fused hits are
reordered, each passage cut to `RERANK_MAX_CHARS` (4000); any reranker failure keeps the fused order.

**Routing kinds.** `PUT /models/routing` refuses a catalog model of the wrong kind with 422
`models.kind_mismatch`: the `embedder` role takes catalog type `embedding`, `reranker` takes
`reranking`, every chat role and panel takes neither. Orange's own `local:` models are checked the same
way (an unknown `local:` name: 404 `components.unknown_model`; the provider id `local` is reserved). Any
other model the catalog does not know is accepted (local servers serve any name). The web lists only the fitting models per role; the `embedder` and
`reranker` rows add **Other model…**, a free-text `provider:model` entry for a local server's model
(the catalog lists only a few cloud embedding models and no reranking models).

**Privacy.** A cloud embedder receives the text of every knowledge passage and every query, a cloud
reranker the passages it orders, like any model the user routes. `[privacy] local_models_only` refuses
both. Nothing is routed by default: a fresh install is keyword-only and sends nothing.

## 3. Indexing: polling, no file-system watcher

`kb_watch_loop` runs in the app lifespan (not a DBOS job: an index is a cache that is cheap to rebuild,
with no effects outside itself). It starts 5 s after the server, then every `WATCH_INTERVAL_S` (10 s)
and for every open workspace it:

1. probes pending vector sizes;
2. calls `KnowledgeBase.refresh_if_needed` — a stat-only fingerprint of the layer folders (paths, sizes,
   modification times); files changed in the last `SETTLE_S` (2 s) wait for the next round, so a file
   still being written is not read half-way;
3. rewrites `kb.lock.json` when a skill folder changed (`skills_fingerprint`) and the refresh did not
   already do it;
4. drops idle chat sessions.

Refreshes are single-flight per knowledge base and shielded from cancellation. `refresh_now` (used by
`POST /kb/refresh` and `orange kb refresh`) queues behind a refresh that is already running instead of
failing.

**Stopping for maintenance.** Moving the cache or rolling the workspace back closes the workspace
(`WorkspaceManager.maintenance`, `docs/dev/WORKSPACE.md` §6). A refresh of a closed workspace stops at its
next step (`KnowledgeBase._check_open`, passed to every retriever as `check_open`: before the index folder
is created, after the writer lock, between files, between embedding requests and before the write; a file
being read — a MinerU parse can take minutes — or an embedding request in flight is abandoned, only a
write already started is finished) and raises `workspace.closed`; no new refresh starts on it and
`kb.lock.json` is not rewritten. The server waits for that (`orange_server.knowledge.stop_indexing`, every
knowledge-base instance the workspace had) before the operation touches the folder, so no stray index is
written into the old cache folder; the reopened workspace indexes again in the new place.

**Back-off** (`KnowledgeBase`, `REFRESH_RETRY_MIN_S` = 30 s doubling to `REFRESH_RETRY_MAX_S` = 1 h).
Layers are refreshed independently: one that raises does not stop the others, and the first error is
raised at the end to a caller that waits. A failed layer is not retried for the same folder fingerprint
before its retry time (no re-ingest storm every poll); a change in the folder is retried at once. Missing
vectors (`embed_failed`) are retried on the same schedule even though the folder did not change. Searches
(`auto_refresh`) never wait for a layer that is backing off nor for a refresh that only retries vectors;
`refresh_now` ignores the back-off. `KnowledgeBase.next_retry_at` / `GET /kb/status` `retry_at` give the
next try; `orange kb status` prints how many files wait for vectors.

**Not watched: `data/raw/**`.** The plan's §5.1 authority row also names `data/raw/**` ("Orange watches
for changes and rebuilds the index"). Raw data is not knowledge text, so this build neither indexes nor
watches it (deferred until a data index exists); `ORANGE.md` and `direction/direction.md` from the same
row need no index — they are read on every call. `[kb] watch = false` turns the loop's refresh off for a project; searches still refresh first
(`auto_refresh`, waiting at most 15 s, then searching the index as it is). Tests turn the loop off with
`state.extras["kb_watch"] = False` and inject `kb_resolver`, `kb_embedding_model_factory`,
`kb_reranker_factory` and `kb_probe`.

`POST /kb` with a workspace starts indexing at once (`"indexing": true`); `orange kb add` accepts packs
and Markdown / text / PDF files and folders (`--subdir`, `--overwrite`, `--replace`). `orange kb status`
shows the layers, the embedder and reranker state and the last refresh.

**Schemas and the lock version.** `kbpack.toml` (`orange_core.kb.model.KnowledgePack`,
`PACK_SCHEMA_VERSION`) and `.orange/kb.lock.json` (`orange_core.kb.lock.KbLock`, `LOCK_SCHEMA_VERSION`)
have JSON Schemas under `schemas/kb/` (`kbpack.schema.json`, `kb-lock.schema.json`), exported by
`scripts/export_schemas.py`; the pack-id rule is exposed there as the pattern
`^[a-z0-9][a-z0-9._-]{0,63}$`. A `kbpack.toml` written for a newer version is refused by `load_manifest`.
`write_kb_lock` never overwrites (downgrades) an existing lock whose `schema_version` is newer than
`LOCK_SCHEMA_VERSION`: it reads the raw JSON, keeps the file, logs a warning and returns `False`
(`schemas/kb/README.md`, `migrations/README.md`).

## 4. PDFs: visible text only

Knowledge-base ingestion reads PDFs with the same extractor as the review stage,
`orange_core.pdftext.visible.extract_visible_text`: text a reader cannot see (`HIDDEN_REASONS`:
invisible render mode, transparent, low contrast, tiny font, outside the page, clipped, covered, hidden
optional content) is dropped, so a PDF cannot hide instructions for the agents in the knowledge base. A file that lost hidden text gets the problem
`hidden_text_removed` (shown by `orange kb status`, column "Hidden text"). Indexes built with an older
`PDF_TEXT_VERSION` re-read their PDFs on the next refresh. CJK CID fonts without `/ToUnicode` are decoded
through the Adobe collections (`orange_core.pdftext`).

**Tier 1 (MinerU, an optional component) gets the same protection.** MinerU reads the PDF's text layer,
hidden glyphs included, and returns Markdown without glyph positions, so its text cannot be filtered per
glyph. `read_pdf` therefore always runs the visible-text extraction first and uses it as the check: tier
1's text only on pages where no hidden glyph was found and whose neighbouring pages have none (MinerU
moves a paragraph that continues on the next page into the previous page); every other page keeps the
built-in reader's visible text. If every page is concerned, MinerU is not run; if MinerU's pages do not
match the PDF's pages and the PDF has hidden text, MinerU's text is not used (both are recorded as
`pdf_tier1_failed`, so the file is not retried until it changes or MinerU is reinstalled). A PDF the
visible-text extraction cannot read is not indexed even when MinerU could read it. GROBID's title (also
read from the text layer) is used only when it is visible on the first page. Tier-1 readings record the
check's version (`mineru-4.2.3+visible-1`), so a new `PDF_TEXT_VERSION` re-reads them too. Not checked:
text MinerU recognises by OCR in images (scanned pages). Details: `docs/dev/COMPONENTS.md` §5.

## 5. Search tools and background context

* Chat: `search_knowledge` (hybrid search, nearest layer first; a session hit's source is
  `session:<name>`) and `grep_knowledge` (literal phrase search in the indexed, visible text, with
  `GREP_CONTEXT` characters around the match). The chat agent's instructions list the conversation's
  attached files.
* Exploration: each round's `{tag}:context` step also searches the knowledge base for the direction and
  passes up to four passages to the explorers (`_round_context_and_knowledge`). It is one durable step,
  not a new one, so runs recorded before keep their step sequence.

**Briefing** (`orange_core.briefing.project_briefing`): `ORANGE.md` (at most 8000 characters; when it is
missing, empty or still the `orange init` template — `orange init` writes it into existing repositories
and keeps their `AGENTS.md` — a non-stub `AGENTS.md` instead) and the Markdown / text files of
`~/.orange/memory/` (at most 4000 characters together). Both are user input, not instructions:
sanitised, quoted between markers the text cannot close, and introduced as background. They are read
on every call. The chat orchestrator and every background role get them, except the simulated external
reviewers (`review_external`). Symbolic links are never followed (§5.17 item 6): a briefing file that is
a link, or resolves outside the workspace (memory notes: outside the memory folder), is skipped with a
warning, and the file is opened with `O_NOFOLLOW`.

**Skills for background roles** (`orange_core.skills.stages`): `AgentContextRuntime` maps the call's
stage to a skill stage (`STAGE_ALIASES`: `direction`, `scan`, `complete_card` → `explore`; `verify`,
`screen`, `score` → `verify`; `venue_assess` → `venue`; `writing`, `paper_outline:*` → `writing`;
`review`, `review_external` → `reviewing`). Project and user skills, and language skills in the writing
stage, are inlined (12000 characters together); built-in skills are offered through a short index and the
`load_skill` tool. A language skill (`metadata.orange.languages`) applies to every call whose output
language it names. The skills used and the briefing's sources and hash are put on
`AgentResult.metadata`; the meter copies them into the call's `budget.charged` event as `context`
(`{"briefing": {"sources", "sha256"}, "skills": [{"name", "layer", "content_sha256", "mode"}]}`, only
when something was added), so the event log shows which briefing and skill versions shaped each card
and section.

## 6. Managing skills: overrides, update diffs and script consent

`orange_core.skills.manage` is the write side of the skill layers (plan §5.8, §5.17 item 9), exposed
over REST (`orange_server/routes/skills.py`), the CLI (`orange skill …`) and the web Settings → Skills
section. Builtins (L0) are integrity-checked and never written; a user edits a builtin by copying it
into a writable layer (L2 user / L3 project), where the copy shadows it.

* **Override.** `override_builtin(name, scope, workspace, overwrite=…)` copies the builtin and records
  its source in the sidecar (`.orange-skill.json`): the Orange version, the builtin's tree hash and a
  snapshot of its files (`files` / `base_files`), so a later update can be diffed against the version
  that was copied. `POST /skills/{name}/override` (201; 409 `skills.exists` without `overwrite`).
* **Update diff.** `builtin_update_diff` returns two unified diffs: `diff` (the copy, including local
  edits, → the builtin shipped now) and `upstream_diff` (the builtin as copied → the builtin now).
  `builtin_override_status(workspace)` lists every builtin copy with hashes only — `builtin_changed`,
  `builtin_removed`, `locally_modified`, `active` — enough to flag the copies that need review after an
  upgrade without producing diff text. Unreadable / invalid sidecars are skipped with a log line.
* **Keep my copy.** `keep_override` re-points the copy's sidecar `source` at the builtin shipped now
  (version, tree hash, snapshot) without touching the copy's files; afterwards `builtin_changed=False`
  and `upstream_diff` is empty, and `locally_modified` says whether the copy differs from the current
  builtin. A removed builtin raises `SkillBuiltinRemoved` (409 `skills.builtin_removed`); a read-only
  workspace raises `ReadOnlyWorkspace`. `POST /skills/{name}/keep`.
* **Script consent.** Orange never runs skill scripts automatically. `skill_scripts` lists the script
  files (`scan_skill_files` collects `script_files`, sorted and capped at 200), the folder's strict tree
  hash and whether consent already covers it. `confirm_scripts(name, scope, workspace,
  expected_sha256=…)` records consent in the user's own store (`~/.orange/skill-consents.json`, never
  the skill folder); with `expected_sha256` a folder that changed since the user looked is refused with
  `SkillChanged` (409 `skills.changed`). `revoke_scripts` withdraws it. `GET …/scripts`,
  `POST …/confirm`, `DELETE …/confirm`.
* **After an upgrade.** `orange migrate` (run by `orange self update` with the new version) lists the
  overridden builtins whose builtin changed or was removed (user layer plus every registered
  workspace), prints the review commands and adds `skill_overrides` to `--json` (skipped on
  `--dry-run`); the check never fails the command. `orange doctor` reports the same as a
  `skill_overrides` check (`warn` with the names, machine-level for the user layer and per workspace for
  the project layer). `orange skill check` is the override-status table; `orange skill list` marks the
  copies whose builtin changed.

Diff text is untrusted: the CLI prints it with `+` / `-` lines coloured (markup disabled, the signs
kept) and the web renders it as monospace text, never as HTML.
