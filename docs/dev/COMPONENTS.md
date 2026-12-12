# Optional components (plan §5.16, D8, D10)

Orange's base installation stays small (about 530 MB, §1 of the user guide). The heavy parts that only
some users need are **optional components**. Nothing about them is downloaded until the user asks:

| id | provides | what it is | how it runs | licence |
|---|---|---|---|---|
| `qwen3-embedding` | `embedder` | Qwen3-Embedding-0.6B through sentence-transformers 6.3.0 / torch 2.15.0 | its own uv environment, a long-lived worker process | Apache-2.0 (code and weights) |
| `qwen3-reranker` | `reranker` | Qwen3-Reranker-0.6B (a causal LM scored by its "yes" / "no" logits) through sentence-transformers' `CrossEncoder` | as above | Apache-2.0 |
| `mineru` | `pdf_parser` | MinerU 4.2.3, the tier-1 PDF parser (pipeline backend, models of the `basic` tier) | its own uv environment, a worker process | `LicenseRef-MinerU-Open-Source-License`: needs explicit acceptance |
| `grobid` | `pdf_metadata` | GROBID 0.9.1 (CRF image, amd64 + arm64): titles of knowledge-base PDFs (the client also parses authors, DOI and references; nothing uses them yet) | a Docker container on the loopback interface | Apache-2.0 |
| `texlive` | `tex` | the TeX Live image the safe paper build uses when no TeX is installed (`docs/dev/WRITING.md`) | the existing Docker engine of `orange_core.papers.engine` | TeX Live's free licences |

The code is in `orange_core.components` (framework-free, part of orange-core); the REST routes in
`orange_server.routes.components`; the CLI in `orange_cli.commands.components`; the embedder and
reranker factories in `orange_runtime.embeddings`.

## 1. Definitions and pins

`orange_core/components/definitions.py` defines the five components. Everything is pinned:

* **Python packages:** `content/components/locks/<id>.txt` is a hash lock (`uv pip compile --universal
  --generate-hashes --exclude-newer <cutoff>` over the component's requirements). It is installed with
  `uv pip sync --require-hashes`, so a mirror cannot substitute a package. The cutoff is the workspace's
  `[tool.uv] exclude-newer` (`EXCLUDE_NEWER`; a test keeps it ≤ the root one), and installs also set
  `UV_EXCLUDE_NEWER`. `scripts/lock_components.py` writes the locks. Each starts with a header that
  records the component id, the top-level pins, the Python version, the cutoff and the SHA-256 of the
  rest of the file (`locks.render_lock`). `--check` (CI-safe, no network) verifies that the header
  matches the definition (id, pins, Python, cutoff), that the body still has the recorded SHA-256 (a
  hand edit, such as a deleted transitive entry, fails), that every entry carries a `--hash`, and that
  every top-level pin is locked at its version. It cannot re-resolve the dependency tree offline: after
  changing a definition, run the script without `--check` (network). `--rehead` rewrites only the
  headers (it refuses a lock resolved for other top-level pins). Locks resolve for `darwin-arm64` and
  `linux-x86_64`, the two platforms the uv components support.
* **Model files:** a Hugging Face revision and a ModelScope revision per Qwen model, and the SHA-256 of
  **every** file of the snapshot the loaders read (weights, `config.json`, `modules.json`,
  `config_sentence_transformers.json` with the prompts, `1_Pooling/config.json` / `1_LogitScore/config.json`,
  `sentence_bert_config.json`, the tokenizer files, `chat_template.jinja`, `generation_config.json`).
  Checked on 2026-12-04: the Hugging Face blobs at the pinned revision (their git blob ids match) and
  ModelScope's file list at its revision have the same bytes; only `README.md`, `.gitattributes` and
  ModelScope's own `configuration.json` differ, and they are neither downloaded nor loaded. The runner's
  `download` mode fetches only the pinned files (`allow_patterns`); Orange then checks that the model
  folder holds exactly those files with their SHA-256 (hidden download bookkeeping such as
  huggingface_hub's `.cache/` or ModelScope's `.msc` / `.mdl` / `.mv` aside). A changed, missing or
  extra file fails the install (`components.model_hash_mismatch`, `got` = the hash, `missing` or
  `unexpected`) before anything is used, so a mirror cannot change a pooling setting, a prompt or a chat
  template either. Unpinned files an earlier download left are removed before the next download. MinerU
  downloads its own models (`mineru-kit models download --tier basic`); Orange records their sizes and
  SHA-256 in `component.json` but cannot pin them in advance (see §8).
* **Docker images:** both by digest: GROBID (`grobid/grobid:0.9.1-crf@sha256:…`) and TeX Live
  (`texlive/texlive:TL2025-historic@sha256:3d914d7a…`, pinned 2026-12-11), overridable with `ORANGE_TEX_DOCKER_IMAGE` exactly as the paper
  build does (a test keeps the two equal). The historic tag alone pins only the TeX Live **year**:
  Docker Hub rebuilds the `TL<year>-historic` tags now and then (checked 2026-12-04: rebuilt 2026-12-01,
  digest `sha256:3d914d7a71f700f1f77a6f4a4b357f05254218befd0e2c3fed14e872475f63c5`, about monthly
  before), which is why the default carries that digest. Every paper build records the digest it ran in
  (`image_digest` of the build), `orange doctor` shows the installed image's digest, and
  `ORANGE_TEX_DOCKER_IMAGE=…` overrides the reference; a reference with a digest is used unchanged by the
  build, `doctor` and the install (tested).
* **Fingerprint:** `locks.fingerprint(spec)` hashes the definition (requirements and lock hash, model
  revisions and hashes, image and digest, runner protocol). An installed component whose record has
  another fingerprint is shown as `outdated` (it still works); reinstalling updates it.

## 2. Layout and states

`<ORANGE_HOME>/runtime/components/<id>/` holds everything of a component:

```
env/                     the component's uv environment (Python 3.12, uv-managed interpreter)
models/<name>/           Qwen model files (revision-pinned, hash-checked)
home/ hf/ modelscope/    MinerU's home and the hub caches
cache/                   uv's package cache for this component, torch / matplotlib / XDG caches
logs/install.log         every install step's output, redacted (secrets, URL credentials), progress
                         bars collapsed to their last state
logs/worker.log          stderr of the worker (started afresh when it grows past 5 MB)
install-state.json       while installing, and after a failed / cancelled / interrupted attempt
component.json           the InstallRecord (schemas/components/component-record.schema.json),
                         written atomically and LAST: a component is installed exactly when it exists
```

States (`ComponentView.state`): `not_installed`, `installing` (also when another Orange process holds
the component's install lock), `installed`, `outdated`, `failed` (with the error, the step and the
log tail; an install stopped because Orange exited is `components.install_interrupted`), and
`unavailable` (no build for this platform, or Docker missing / not running for a Docker component).

Install steps run in one background thread, one installation at a time (`components.install_running`
otherwise), each step an argv list (no shell):

* uv: `prepare` (disk space check: download size × 1.5, free space reported in MB) → `python`
  (`uv venv --managed-python --python 3.12`) → `packages` (`uv pip sync --require-hashes`) → `models` →
  `verify` (the runner's `selftest`: loads the model offline, in the network sandbox, and checks real
  output: unit-norm embeddings, a relevant document ranked above an irrelevant one, a parsed one-page
  PDF) → `done`;
* docker: `prepare` → `pull` (`docker pull image@digest`) → `verify` (`docker image inspect`) → `done`.

Cancel (`POST …/cancel`, Ctrl-C in `orange component install`) kills the running step's process group.
Model files that a failed or repeated install finds intact are kept, so a retry does not download them
again. `remove` deletes the folder (Docker: `docker image rm`). It refuses (`components.install_running`,
409) while the component is being installed by this or another Orange process on the same home: it takes
the component's install lock (`runtime/components/.<id>.lock`, the one `install` holds) and keeps it for
the whole removal, so no installation can start meanwhile either.

## 3. Privacy and isolation

* **Downloads only on request.** The only code path that downloads is `ComponentManager.install`, reached
  from `POST /components/{id}/install` (CLI `orange component install`). Tests never download: the
  `FakeRunner` (`orange_core.components.testing`) records argv and plays the steps, and the runner's
  `--backend fake` stands in for the models.
* **Clean environments** (`orange_core.components.env`): component processes start from `PATH`, `HOME`,
  user, locale and temp dir only. No `ORANGE_*`, no `ORANGE_SECRET_*`, no API keys. Telemetry switches
  are always set (`HF_HUB_DISABLE_TELEMETRY`, `HF_HUB_DISABLE_IMPLICIT_TOKEN`, `DO_NOT_TRACK`,
  `DISABLE_TELEMETRY`, `MINERU_TELEMETRY_DISABLED`, `ANONYMIZED_TELEMETRY=False`,
  `SCARF_NO_ANALYTICS`), and every cache points inside the component folder.
* **Install** environments add the effective `[mirrors]` (`orange_core.mirrors.component_env`:
  `UV_DEFAULT_INDEX`, `UV_PYTHON_INSTALL_MIRROR`, `HF_ENDPOINT`, `MODELSCOPE_ENDPOINT`,
  `MINERU_MODEL_SOURCE`), the user's proxy and CA settings, `UV_EXCLUDE_NEWER` and `UV_NO_CONFIG=1`.
  Qwen models come from Hugging Face (`mirrors.hf_endpoint`), and with `mirrors.model_source = auto`
  from ModelScope when that fails; `modelscope` or `huggingface` uses only that hub. MinerU gets the
  same choice through `MINERU_MODEL_SOURCE`. A component never sees a Hugging Face token
  (`HF_HUB_DISABLE_IMPLICIT_TOKEN`).
* **Run time** is offline: `HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE`, `MINERU_MODEL_SOURCE=local`,
  `NO_PROXY=*`, and the worker runs in a network sandbox where the OS has one: macOS `sandbox-exec` with
  `(deny network-outbound (remote ip))`, Linux `unshare -rn` (probed once; some distributions restrict
  unprivileged user namespaces, and then only the environment switches apply; `orange component status`
  shows which isolation is in effect).
* **GROBID** runs with `--pull never` (only `install` pulls), `-p 127.0.0.1::8070` (loopback, random host
  port), `--cap-drop ALL`, `--security-opt no-new-privileges`, `--memory 4g`, and with **consolidation
  off**, so it never sends a paper's metadata to Crossref. Orange talks to it with `httpx`
  (`trust_env=False`, no proxy) and parses the TEI with ElementTree (a DOCTYPE is refused). The
  container starts on first use, stops after `[components] worker_idle_s` and when Orange exits; a
  container a previous Orange left behind (same home label) is removed first. After a start failure,
  GROBID is not retried for 10 minutes (the KB simply indexes without it).
* **Workers** (`orange_core.components.worker`) speak JSON lines on stdin / stdout. The runner points file
  descriptor 1 at stderr before importing any library and writes the protocol to a duplicate, so a
  library's prints cannot corrupt it. A timeout, crash or malformed answer kills the process group;
  the next request starts a fresh worker. Idle workers stop after `worker_idle_s` (default 300 s); all
  stop at server shutdown and at exit, and a worker exits when its stdin closes (no orphans).

## 4. The `local` provider (D8: embeddings and reranking on this machine)

`local` is a reserved provider id (`models.reserved_provider_id`: no configured provider may use it).
Its models are listed by `GET /models` (and `orange model list`) with `installed` and `component`:

| model | type | dimensions |
|---|---|---|
| `local:qwen3-embedding-0.6b` | embedding | 1024; `dimensions=n` truncates (Matryoshka, n ≥ 32, re-normalised) and the embedder's `model_id` becomes `local:qwen3-embedding-0.6b@<n>` |
| `local:qwen3-reranker-0.6b` | reranking | P("yes"): the sigmoid of the log-odds of "yes" against "no" |

Qwen3-Reranker-0.6B is published as a causal LM that answers "yes" or "no" to an instruction template.
Its pinned revision carries sentence-transformers' own configuration for that: `modules.json` with a
`LogitScore` module (`true_token_id` "yes", `false_token_id` "no": the score is the log-odds), the
default "query" instruction in `config_sentence_transformers.json`, and `chat_template.jinja`.
sentence-transformers 6.3.0 (`sentence_transformers.cross_encoder.modules.logit_score`, checked in its
wheel) loads it natively with `CrossEncoder`, so no head is initialised at random; the runner applies a
sigmoid, which gives P("yes") of the model card's two-way softmax. The install self-test still checks that
a relevant document is ranked above an irrelevant one.

`provider_locality("local")` is `this_machine`, so `[privacy] local_models_only` accepts them.

**Migration.** Before this version `local` was an ordinary provider id. A settings file that still has
`[providers.local]` loads, but that provider's catalog models are no longer listed and `local:…` routes
mean Orange's own models. `orange doctor` shows a `reserved_provider` warning
(`doctor.reserved_provider_local`, with the provider's kind and base URL) and the server logs it at start:
add the provider again under another id, move the routes, remove `[providers.local]`. The role
wiring (another work package; today the server's `KnowledgeBase` is still built without an embedder)
calls the factories in `orange_runtime.embeddings`:

```python
from orange_runtime.embeddings import build_embedder, build_reranker

embedder = build_embedder(app_config.models.roles["embedder"], resolver, dimensions=None)
reranker = build_reranker(app_config.models.roles["reranker"], resolver)
```

The knowledge-base wiring (`orange_server.knowledge`, `docs/dev/KNOWLEDGE.md`) builds both roles through
these two factories, passing the server's component manager: a `local:` embedder is `ready` at once (its
size is known, nothing is probed; `[kb] embedding_dimensions` truncates it), `unusable` with reason
`not_installed` while its component is missing, `invalid_dimensions` when the configured size is outside
32…1024; installing or removing the component rebuilds the wiring within one watch round (10 s). Demo
mode uses neither (`demo`). `PUT /models/routing` checks `local:` refs like catalog models (an embedding
model for `embedder`, a reranking model for `reranker`: `models.kind_mismatch`; an unknown `local:` name:
`components.unknown_model`).

* `build_embedder(ref, resolver=None, *, dimensions=None)`: a `local:` ref gives a `LocalEmbedder`
  (`orange_core.components.local_models`) after checking the component is installed
  (`components.not_installed` otherwise, with the install command in the message); `dimensions` picks a
  Matryoshka size (the routing ref itself carries no size). Any other provider gives the existing `PydanticAIEmbedder`, which needs a resolver and
  the dimensions (`ModelUnavailable` with `reason` `no_resolver` / `dimensions_unknown`).
* `build_reranker(ref, resolver=None)`: a `local:` ref gives a `LocalReranker` (the `Reranker` protocol of
  `orange_core.runtime_api`: `rerank(query, documents) -> list[float]`, higher is more relevant). Any other
  provider gives an `orange_runtime.rerankers.HttpReranker` over its `/rerank` endpoint (vLLM, Jina,
  Xinference, LocalAI); a provider without one (Anthropic, Gemini, no `base_url`), or no resolver, raises
  `ModelUnavailable` with `reason: no_rerank` / `no_resolver`.
* `probe_dimensions(ref, resolver)` answers a `local:` ref from the model table (1024 for
  `qwen3-embedding-0.6b`) without a request.

`embed` and `rerank` are `async` and run the blocking worker call in a thread. Query embeddings use the model's query
prompt (`kind="query"`), documents none (the Qwen3-Embedding recipe). Changing the embedding model (or
its dimensions) changes the index's `embedder_model_id`, which makes the KB index `needs_rebuild`
(plan D8).

## 5. Tier-1 PDF parsing and GROBID in the knowledge base (D8)

`orange_core.components.pdf`:

* `tier1_pdf_parser(config, manager)` returns a `MinerUParser` when `[components] pdf_parser = "auto"`
  and `mineru` is installed; while `mineru` is being installed (by this or another Orange process:
  `ComponentManager.is_installing`) an always-unavailable stand-in, so an update does not send every
  PDF back to the built-in reader and then through MinerU again; else `None`. `pdf_parser = "pypdf"`
  keeps the built-in reader.
* `orange_core.components.grobid.pdf_metadata_source(config, manager)` returns the GROBID service when
  `[components] pdf_metadata = "auto"`, `grobid` is installed and Docker runs.
* `orange_core.kb.ingest.read_pdf(path, tier1=, metadata=)` always reads the PDF with the built-in
  visible-text reader first (`orange_core.pdftext.visible`: it is the hidden-text check, plan §5.17 item
  7), then with tier 1, and falls back to the built-in reader's text when tier 1 fails (logged, never
  raised). **Hidden text and tier 1.** MinerU reads the text layer (hidden glyphs included) and returns
  Markdown without glyph positions, so its text cannot be filtered glyph by glyph. The visible-text check
  is applied per page instead: tier 1's text is used only on pages where it found no hidden glyph and
  whose neighbours have none (MinerU joins a paragraph that continues on the next page to the previous
  page); the other pages get the built-in reader's visible text (`PdfText.builtin_pages`). When that
  concerns every page, tier 1 is not run; when tier 1 does not return one page per PDF page and the file
  has hidden text, its text is not used. Both record `pdf_tier1_failed` (the file is not retried until it
  changes or MinerU is installed again). A PDF the built-in reader cannot read (encrypted, malformed, too
  large, too many pages) is not indexed even when MinerU could read it: its text cannot be checked.
  Invisible characters are removed from tier 1's Markdown as from any text. Text MinerU recognises by
  OCR in an image is not checked (it is what the image shows). The recorded reader is
  `mineru-4.2.3+visible-1` (`kb.ingest.tier1_reader`): a new hidden-text check version reads tier-1 PDFs
  again too, and a tier-1 text recorded without it (`mineru-4.2.3`) is always read again. Title
  precedence: the PDF's own metadata title when it is visible on the first page (a reader never sees
  `/Title`), else — when that is missing or a placeholder a program wrote (`usable_pdf_title`: such as
  `Microsoft Word - draft.docx`, a file name like `main.tex` or `untitled`) — GROBID's title if it is
  visible on the first page too (GROBID is only asked then; it reads hidden text as well), else the
  tier-1 parser's title (visible on the first page) or the first Markdown heading of the tier-1 text,
  then the built-in heuristics (first line, file name). `read_pdf_best(path)`
  resolves both itself; it is the entry point for other callers (for example parsing reference PDFs;
  no such pipeline calls it yet).
* **A file tier 1 cannot read vs. tier 1 itself failing** (`orange_core.components.pdf`). An `ok: false`
  answer about the file, a crash or a timeout while parsing it, or no text is the file's failure: the
  index records `pdf_tier1_failed` = the parser's `attempt_id` (`mineru-4.2.3@<installed_at>`), and the
  file is not retried until it changes or MinerU is installed again. Everything else is MinerU's own
  failure (`Tier1Unavailable`): the worker cannot start, exits or times out while loading its models
  (worker errors carry `details.phase = "start"`), the component is not installed (removed or being
  reinstalled during the sync), a protocol error, an unexpected exception, or crashes / timeouts on
  `CRASH_LIMIT` (3) files in a row. Then nothing is recorded against the file, it is read with the
  built-in reader, and a circuit breaker keeps tier 1 off in this process for `RETRY_AFTER_S` (600 s;
  `parse` fails at once and no worker is started), keyed by the Orange home and the installation, so a
  reinstall closes it. A worker that cannot start is therefore started once per sync at most, not once
  per PDF.
* `LanceRetriever(…, pdf_tier1="auto", pdf_metadata="auto")` resolves them at every `sync`. The index
  records per PDF which reader produced its text (`pdf_text`: `mineru-4.2.3+visible-1` or the built-in
  version), `pdf_tier1_failed`, `hidden` and `vectors_pending`. An unchanged PDF is read again when (a)
  tier 1 is wanted and its text has not already been refused for it with this installation, (b) the
  built-in reader is wanted (`pdf_parser = "pypdf"`, MinerU not installed) and tier 1 had read it, (c) it
  was read by a built-in version older than `visible-1`, or (d) tier 1 read it without today's
  hidden-text check. The same sync also adds the missing vectors of unchanged files from their stored
  rows (`vectors_pending`, `docs/dev/KNOWLEDGE.md`).
  While tier 1 is wanted but its breaker is open, neither (a) nor (b) applies: PDFs MinerU read keep their
  MinerU text, and new or changed PDFs get the built-in reader's text without a failure mark, so the next
  sync after the breaker closes reads them with MinerU. If the breaker opens during a sync, the PDFs that
  were queued only to be read by tier 1 keep their entry.

The server's KB construction is unchanged: the default `"auto"` picks the components up by itself.

## 6. Configuration, API, CLI

`[components]` in `~/.orange/config.toml` (`orange_core.config.ComponentsSection`):

| key | default | values |
|---|---|---|
| `pdf_parser` | `auto` | `auto` (MinerU when installed) / `pypdf` (always the built-in reader) |
| `pdf_metadata` | `auto` | `auto` (GROBID when installed and Docker runs) / `off` |
| `device` | `auto` | `auto` (CUDA, then Apple MPS, then CPU) / `cpu`: the Qwen models get it from the runner's `--device`; MinerU, which chooses its device itself, gets `MINERU_DEVICE_MODE=cpu`, `MINERU_TABLE_DEVICE=cpu` and `MINERU_LLAMA_CPP_BACKEND=cpu` (`components.env.CPU_ONLY_ENV`; the variables MinerU 4.2.3's `mineru.model.runtime` reads) |
| `worker_idle_s` | `300` | 30 to 86400: idle seconds before a worker or the GROBID container stops |

REST (all under `/api`, bearer or cookie, `X-Orange-Client` on mutations): `GET /components`,
`GET /components/{id}`, `POST /components/{id}/install {accept_license?}` → 202, `POST …/cancel`,
`DELETE /components/{id}` → 204, `POST …/check`. Errors are `components.*`
(`content/locales/*/errors.components.json`). `GET /doctor` has a `components` row (info when none is
installed, warn when one failed or is outdated).

CLI: `orange component list | status <id> [--check] | install <id> [--accept-license] [--no-follow] |
cancel <id> | remove <id>`, all with `--json`. `install` shows the sources, licence and size, asks for
confirmation (`--yes` skips it; a licence needing review is asked separately unless
`--accept-license`), then follows the progress until done; Ctrl-C cancels the install on the server.

## 7. Licences (D1′, D12; `docs/dev/CI.md` §3)

The components are **not** Orange dependencies: their packages are not in `uv.lock` and are never
shipped with Orange. uv downloads them from PyPI (or the user's mirror) into the component's own
environment on the user's machine, and Orange talks to them only through a subprocess pipe (JSON lines)
or HTTP to a container: nothing is imported, vendored or linked. `scripts/check_licenses.py` therefore
does not cover them; this section is their review, done on 2026-12-04 from PyPI's JSON metadata of
every locked version (156 distinct pins across the three locks then) and, where the metadata was
missing, the licence files inside the wheels. Updated 2026-12-10, when the locks were regenerated with the
2026-12-03 cutoff (monthly upgrade): now 159 distinct pins. Every changed or added pin (26 changed and 1
added in `mineru.txt`, 12 changed in each Qwen3 lock) was checked on PyPI for its licence (MIT, BSD,
Apache-2.0, or MPL-2.0 for certifi, as before) and its upload date (before the cutoff). The added pin is
the only new package, `kernels==0.19.1` (Apache-2.0), which `transformers==5.25.1` pulls in on macOS arm64
only. Because the fingerprint includes each lock's sha256 (§1), installations made before the
regeneration show as `outdated` until `orange component install <id>` re-syncs them; they keep working.

* **MinerU 4.2.3**: `LicenseRef-MinerU-Open-Source-License` (Apache-2.0 plus additional terms; releases
  before 2.x were AGPL-3.0). Because of the additional terms the user must accept it explicitly
  (`license_review`; `components.license_not_accepted` otherwise), and the acceptance is recorded in
  `component.json` (`license_accepted: {license, at}`). Orange never imports MinerU.
* **Qwen3-Embedding-0.6B, Qwen3-Reranker-0.6B, GROBID**: Apache-2.0.
* **TeX Live image**: TeX Live's own free-software licences (`https://tug.org/texlive/copying.html`).
* **Locked Python packages** (`mineru.txt` 131 pins, `qwen3-embedding.txt` / `qwen3-reranker.txt` 75 each):
  * permissive, almost all: MIT (about 70), BSD-2/3-Clause (about 40), Apache-2.0 (about 30), PSF-2.0,
    ISC, MIT-0, MIT-CMU, Zlib, CNRI-Python, 0BSD, CC0-1.0 parts;
  * MPL-2.0 (file-level copyleft, fine unmodified): `certifi`, `tqdm` (MPL-2.0 AND MIT), `orjson`
    (MPL-2.0 AND (Apache-2.0 OR MIT));
  * GPL with the GCC runtime library exception (fine: the exception covers exactly this use): the
    `libgfortran` / `libgcc` bundled inside the Linux wheels of `numpy` and `mineru-llama-cpp` (MIT);
  * **NVIDIA proprietary** (CUDA runtime, cuBLAS, cuDNN, NCCL…: 16 `nvidia-*` and `cuda-toolkit` wheels,
    Linux x86_64 only, pulled in by torch 2.15.0). Their wheels carry NVIDIA's EULA, which allows
    installing and using them; users download them from PyPI themselves and Orange redistributes
    nothing. macOS installs do not get them;
  * no metadata: `resvg-py` (its wheel's LICENSE is MIT, read by hand);
  * no GPL, AGPL, LGPL (without exception), SSPL, non-commercial or RAIL licence.

  Re-check when a lock changes (`uv run python scripts/lock_components.py` rewrites the locks; the diff
  shows the new pins).

## 8. Known limitations

* **GROBID: titles only.** Only the header title is used (for PDFs without a usable title of their own).
  `GrobidService.references()` and the parsed authors / DOI have no caller yet, and `read_pdf_best`, the
  entry point for reference PDFs, has no caller either.
* **A file that crashed MinerU stays marked.** A crash or timeout on one file marks that file (it is not
  retried until it changes or MinerU is reinstalled). When MinerU crashes on every file (a GPU / MPS
  problem), the first `CRASH_LIMIT - 1` files of that sync are marked before the breaker blames MinerU;
  reinstalling MinerU or rebuilding the index gives them another chance.
* **First index update after installing MinerU is slow.** The KB syncs lazily (on refresh or search),
  so the first sync after `orange component install mineru` reads every PDF again through MinerU, in the
  request that triggered it (1.6 s per page on an Apple M4 with MPS in `PDF-PARSER-BENCH.md`; slower on
  a CPU). Set `[components] pdf_parser = "pypdf"` to keep the built-in reader.
* **Hidden text and tier 1 work per page** (§5): a PDF with hidden text keeps MinerU's text only on pages
  away from it, and OCR text of scanned pages is not checked against anything.
* **Trimmed figures count as hidden text for tier 1 (deliberately conservative).** A figure included
  with `\includegraphics[trim=…,clip]` (common in LaTeX papers) leaves text outside its clip inside a
  form XObject (`clipped_figure`). The index does not report it (it is not a sign of hiding on purpose,
  `FIGURE_REASONS`), but the per-page guard treats it like any hidden glyph: MinerU reads the text layer
  without the clip, so the trimmed-away text can reach its Markdown; the page and both its neighbours get
  the built-in reader's text. A paper with trimmed figures spread over its pages can therefore end up
  with few or no MinerU pages (all of them guarded: MinerU is not run and `pdf_tier1_failed` is
  recorded; only the log says why). Relaxing this — guarding only the figure's own page, or trusting
  MinerU's image regions — would weaken the hidden-text guarantee (plan §5.17 item 7) and needs the
  per-page reasons the visible-text report does not keep yet. Decided 2026-12-12: the guard stays as strict as
  it is (a trimmed figure protects its page and both neighbours).
* **MinerU's models are hashed at install only.** MinerU chooses its own model files, so Orange records
  their SHA-256 in `component.json` but cannot compare them with a pinned value.
* **torch on Linux is large.** On Linux x86_64 the locks include torch's CUDA wheels, several GB that
  macOS does not download, so the download there can be well above the estimate `orange component list`
  shows (the disk-space check still applies).
* **GROBID container network.** Docker's default bridge network gives the container outbound network
  access (a published port needs it). Consolidation is off, so GROBID itself sends nothing; the
  remaining trust is in the pinned image. `orange component install grobid` says so (its privacy note
  differs from the uv components', which run in a no-network sandbox where the OS has one; the TeX Live
  image runs with `--network none` in paper builds).
* **TeX Live image: pinned by digest; amd64 only.** Plan D10's pinned image is done: on 2026-12-11 the
  default became `texlive/texlive:TL2025-historic@sha256:3d914d7a…` (the 2026-12-01 build, which passed
  `tex-docker.yml` and was then 10 days old under the 7-day rule, CI.md §4). To move to a newer build:
  take the digest a passing `tex-docker.yml` run printed (step "Pull the TeX Live image Orange uses" and the
  job summary, with the image's creation date) once it is at least 7 days old, and set it in both places,
  `TEX_DOCKER_DIGEST` (`components/definitions.py`) and
  `orange_core.papers.engine.DEFAULT_DOCKER_IMAGE` (`tests/components/test_definitions.py` keeps
  `docker_reference` of the component equal to it); the next `tex-docker.yml` run builds in exactly those
  bytes. The image
  is published for linux/amd64 only: Docker Desktop on Apple silicon runs it emulated (slower), and on
  linux/aarch64 hosts it needs binfmt emulation although the component lists the platform.
* **Not executed in tests:** the real backends (sentence-transformers, MinerU, the GROBID image) were
  never run by the test suite (the TeX Live image is, by `.github/workflows/tex-docker.yml`, which pulls
  it and builds both templates' papers in it; `docs/dev/CI.md` §2); tests use the runner's fake backend and a fake command runner. The pins,
  hashes and revisions were checked against the registries on 2026-12-04.
* The uv-managed Python 3.12 interpreter is shared with uv's other environments (uv's own Python folder,
  `UV_PYTHON_INSTALL_DIR` respected); removing a component does not remove it.
