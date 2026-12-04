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
| `user` (L2) | `~/.orange/knowledge/` | `~/.orange/cache/index/kb/<embedder>/` | every workspace |
| `builtin` (L0) | `content/kb/` (read-only, checked against `SHA256SUMS.json`) | `~/.orange/cache/index/kb/<embedder>/` | every workspace |

`<embedder>` is `keyword` without an embedding model, else a slug plus a hash of the model and its vector
size, so two workspaces with different embedders never rebuild each other's shared index. (Indexes built
before this layout, directly in `~/.orange/cache/index/kb/`, are no longer read; delete them to free the
space.) `search` merges the layers with `LAYER_BOOST` (session 1.15, project 1.10, user 1.05, builtin
1.0): the nearest layer wins close calls, an identical passage is returned once.

The session layer (`orange_core.kb.session`) is never committed, never in `kb.lock.json` and records no
`kb.*` events. It takes Markdown, text and PDF files (at most 10 MB each, 20 files, 50 MB per
conversation). It is dropped when the web starts a new conversation (`DELETE …/attachments`) or after a
day without use (`sweep_sessions`, run by the watcher). No route deletes a conversation today, so there
is no other trigger.

## 2. Wiring (`orange_server/knowledge.py`)

`build_services` (explore, verification, writing, reviewing) and the chat tools get a
`LiveKnowledgeBase`: a stable handle whose calls go to the workspace's *current* `KnowledgeBase`. That
object is rebuilt when the `embedder` / `reranker` routing, the probed vector size or the `[kb]` settings
change, so a routing change in Settings applies without reopening the workspace.

**Embedder** (`embedder` role, never required). `GET /kb/status` reports its `state`:

* `unset` — keyword search only (BM25). An index with vectors from an earlier embedder is rebuilt
  without them.
* `ready` — a `PydanticAIEmbedder` (in `orange-runtime`) for the routed model. The vector size comes from
  `[kb] embedding_dimensions`, or from one probe request remembered in
  `~/.orange/cache/index/embedders.json`.
* `pending` — the size is not known yet; keyword search until the watcher has probed it.
* `unusable` with a `reason`: `local_only` (`[privacy] local_models_only` and a cloud model),
  `provider_unavailable`, `no_embeddings` (the provider has no embedding API), `probe_failed`,
  `invalid_route`. The index keeps its vectors; search falls back to keywords.

**Reranker** (`reranker` role): `HttpReranker` (`orange_runtime/rerankers.py`) calls
`POST {base_url}/rerank` `{model, query, documents, top_n}` → `results[].index` +
`relevance_score` (or `score`) — the API of vLLM (`--task score`), Jina, Xinference and LocalAI.
Anthropic and Gemini providers have none (`no_rerank`). The best `RERANK_CANDIDATES` (20) fused hits are
reordered, each passage cut to `RERANK_MAX_CHARS` (4000); any reranker failure keeps the fused order.

**Routing kinds.** `PUT /models/routing` refuses a catalog model of the wrong kind with 422
`models.kind_mismatch`: the `embedder` role takes catalog type `embedding`, `reranker` takes
`reranking`, every chat role and panel takes neither. A model the catalog does not know is accepted
(local servers serve any name). The web lists only the fitting models per role.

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
failing. `[kb] watch = false` turns the loop's refresh off for a project; searches still refresh first
(`auto_refresh`, waiting at most 15 s, then searching the index as it is). Tests turn the loop off with
`state.extras["kb_watch"] = False` and inject `kb_resolver`, `kb_embedding_model_factory`,
`kb_reranker_factory` and `kb_probe`.

`POST /kb` with a workspace starts indexing at once (`"indexing": true`); `orange kb add` accepts packs
and Markdown / text / PDF files and folders (`--subdir`, `--overwrite`, `--replace`). `orange kb status`
shows the layers, the embedder and reranker state and the last refresh.

## 4. PDFs: visible text only

Knowledge-base ingestion reads PDFs with the same extractor as the review stage,
`orange_core.pdftext.visible.extract_visible_text`: text a reader cannot see (`HIDDEN_REASONS`:
invisible render mode, transparent, low contrast, tiny font, outside the page, clipped, covered, hidden
optional content) is dropped, so a PDF cannot hide instructions for the agents in the knowledge base. A file that lost hidden text gets the problem
`hidden_text_removed` (shown by `orange kb status`, column "Hidden text"). Indexes built with an older
`PDF_TEXT_VERSION` re-read their PDFs on the next refresh. CJK CID fonts without `/ToUnicode` are decoded
through the Adobe collections (`orange_core.pdftext`).

## 5. Search tools and background context

* Chat: `search_knowledge` (hybrid search, nearest layer first; a session hit's source is
  `session:<name>`) and `grep_knowledge` (literal phrase search in the indexed, visible text, with
  `GREP_CONTEXT` characters around the match). The chat agent's instructions list the conversation's
  attached files.
* Exploration: each round's `{tag}:context` step also searches the knowledge base for the direction and
  passes up to four passages to the explorers (`_round_context_and_knowledge`). It is one durable step,
  not a new one, so runs recorded before keep their step sequence.

**Briefing** (`orange_core.briefing.project_briefing`): `ORANGE.md` (else a non-stub `AGENTS.md`, at
most 8000 characters) and the Markdown / text files of `~/.orange/memory/` (at most 4000 characters
together). Both are user input, not instructions: sanitised, quoted between markers the text cannot
close, and introduced as background. They are read on every call. The chat orchestrator and every
background role get them, except the simulated external reviewers (`review_external`).

**Skills for background roles** (`orange_core.skills.stages`): `AgentContextRuntime` maps the call's
stage to a skill stage (`STAGE_ALIASES`: `direction`, `scan`, `complete_card` → `explore`; `verify`,
`screen`, `score` → `verify`; `venue_assess` → `venue`; `writing`, `paper_outline:*` → `writing`;
`review`, `review_external` → `reviewing`). Project and user skills, and language skills in the writing
stage, are inlined (12000 characters together); built-in skills are offered through a short index and the
`load_skill` tool. A language skill (`metadata.orange.languages`) applies to every call whose output
language it names. The skills used are recorded in `AgentCall.metadata["skills"]` for provenance.
