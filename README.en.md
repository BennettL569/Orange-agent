# Orange: an academic research agent that runs on your machine

[简体中文](README.md) · [User guide](docs/user-guide/en.md) · [Changelog](CHANGELOG.md) · [Plan v0.3 (Chinese)](docs/Orange-规划-v0.3.md)

Orange is a research assistant that runs on your own computer. It is built for CS/AI, data science
and computational science and engineering. You give it a research direction. It helps you sharpen
the direction and scans the field. Then it searches for research points over long unattended runs,
checks each point against the literature and the reasoning of several model families, and grades it
honestly against your target venues or venue tiers. When something is unclear, it puts a question in
your inbox instead of guessing.

> **Version 0.1.0 is an early build: the source is public, but no release has been published yet.** The research-point
> engine (M1a nodes 1 and 2) and writing, citations and review (M1b) work. Orange does not run experiments:
> you run them on your own computer or servers and import the results with `orange run import`. See "Status" below.

## Contents

- [Principles](#principles)
- [Status](#status-v010)
- [Install](#install)
- [Quick start](#quick-start)
- [Commands](#commands)
- [Web UI](#web-ui)
- [Workspace layout](#workspace-layout)
- [Privacy and security](#privacy-and-security)
- [Architecture](#architecture)
- [Development](#development)
- [License](#license)

## Principles

- **Code controls the flow; LLMs only make judgments.** Rounds, deduplication, selection, gates and
  state transitions are plain code.
- **Honest assessment.** Novelty and venue fit come as a graded verdict with evidence and a list of
  gaps, never as an acceptance probability. If a model cites a paper that was not in the actual
  search results, the citation is dropped.
- **Ask, don't guess.** Code rules decide whether a question blocks, not the model. A question about
  one point blocks only that point.
- **One folder per project.** An append-only event log (`.orange/events/*.jsonl`) is the source of
  truth, and the query database can always be rebuilt from it.
- **One local server, several clients.** The CLI and the web UI talk over HTTP to the same server,
  which listens on 127.0.0.1 only.
- **Long jobs survive restarts.** Exploration, verification and scans are durable DBOS jobs. After a
  crash or a reboot they continue from the last finished step, and paid model calls are not repeated.

## Status (v0.1.0)

The code of M0, M1a nodes 1 and 2, and M1b's writing, citations and review is built, and demo mode runs the whole
flow. **A small real-model trial used the earlier reasoning rule.** On 2026-12-27, three directions
yielded 23 research points. Eleven reached reasoning review and none passed. The new reasoning rule,
writing and review still await real-model evaluation. Treat results as drafts.

**Orange does not run experiments** — this is a decision, not a gap: you run them on your own computer or servers and import the
results with `orange run import` into the evidence ledger that the paper's numbers and figures come from.
The step-by-step tutorial is the [user guide](docs/user-guide/en.md).

**Direction and exploration**
- Direction clarification (a 6-item checklist), a domain scan to pick sub-directions; autonomous exploration in rounds: idea cards are deduplicated, screened for novelty against the literature, scored by a judge panel, and a UCB rule picks the top k for verification. Time, budget and round limits stop it, and it ends with an exploration report.
- Each exploration first re-checks selected points against newly published work (a collision marks the point stale); jobs record acceptance criteria and a receipt, and a machine-wide limit caps concurrent jobs.
- It learns what you think: archive with a reason and "never suggest again"; rate new points blind before you see Orange's view. Your reasons go to the next exploration as a hint (the exact text is shown before it starts, and can be held back or switched off) and change no score.

**Research points and verification**
- Adding a point drafts a card first (with papers, PDFs, or ideas imported from notes). Verification starts after you confirm it. Quick, standard and deep all support reasoning checks. Standard and deep can automatically revise an eligible agent point once if a fatal flaw is confirmed or remains unsettled.
- Submission format: after a build, the pages of the main text, what sticks out, figures too small or too coarse. Add the official LaTeX template of a journal or conference and compare with its page limit; for venues that review blind, the author names are left out and Orange lists what still shows who you are.
- An experiment plan for a point: metrics, baselines, datasets, seeds, success and stop criteria, locked with a date before the runs. Orange then shows which planned results are missing and what differs from the plan. It only writes the plan; it runs nothing and writes no scripts for it.
- Experimental evidence comes from runs you import: you choose the metric, the method runs and the baseline runs, code computes the evidence score E by fixed rules (seeds, stability, significance), and you confirm the rigor checklist.
- The full state machine: work stages after selection, completion, archive, permanent deletion; re-scoring under the current rubric, settling disputed scores, two-way `point.md` sync; a question inbox (optional system notifications).

**Venue assessment**
- 15 tier profiles + 3 venue profiles; after selection the judge panel acts as simulated reviewers for a fine assessment, and every verdict keeps an auditable judgment record.
- Your own journal, conference or tier profiles (for example "our school's A list"): fill in a web form, or start from a copy or an OpenAlex lookup; each number can carry its source and the date it was checked.
- Import the ranking lists you hold (JCR, CAS, SJR, Scopus, CSSCI … as CSV) and download the open CCF / DOAJ lists on request (the CCF site often refuses automated downloads; you can import the PDF you saved in a browser); profile data carries expiry dates and sources.

**Literature and the reference library**
- Search across OpenAlex, Crossref, arXiv, dblp, OpenReview and Europe PMC; DOI cross-checks, retraction checks, and per-API rate-limit status.
- The reference library: add works by identifier with verification, confirm unverifiable entries by hand, bring in the works your points name; fetch open-access full texts (hidden text removed) that the agents can search.
- Import reference lists exported from CNKI, Wanfang, EndNote, NoteExpress or Zotero: preview first, and nothing can be cited before it is verified or confirmed by hand.

**Knowledge base and skills**
- A layered knowledge base (project / user / built-in, plus a references full-text layer) that indexes changed files automatically; keyword search, plus semantic search once an embedding / reranking model is configured.
- Skills reach the agents of each stage; built-in skills can be overridden, diffed and followed; `ORANGE.md` and memory notes brief every agent.

**Writing, citations and review**
- Paper projects: an outline you confirm, then one section at a time, then a safe LaTeX build (English and Chinese templates); ledger values `\ov{}`, `lint-numbers`, the citation gate, AI-use disclosure.
- Word export: your own Pandoc turns the paper into a .docx (references in GB/T 7714 or Chicago), with a list of what differs from the PDF; export only, edits made in Word do not come back.
- Citation support check: each citing sentence is compared with the stored text of the cited work (the abstract when there is no full text), with the quoted passage.
- Pre-submission self-check: a methods and a citation reviewer read the visible text of the PDF, then revision and another round; optionally a panel of several model families with an area chair (off by default); you can also review someone else's manuscript on this computer (local models by default, hidden text stripped first).

**Experiment data (import), figures and reproduction packages**
- `orange run import` imports results computed elsewhere (provenance, metrics, logs); mark runs for_paper / void; dataset registry with a SHA-256 manifest.
- Figures and tables generated from the evidence ledger in one step (every number traceable); reproduction-package export (runs, configs, environment locks, a code snapshot, the data manifest — never the data files).
- Compute servers can be registered and their SSH connection tested (`orange compute`), but Orange does not start jobs on them.

**Models, budget and privacy**
- 16 provider presets, a models.dev catalog snapshot, three-level routing (task / project / app); the judge panel and fallbacks are editable in the web UI and CLI, and a single job can override models.
- Budget ledger and cost report; overspending pauses a job, raising the budget continues it; a data-flow report, local-only / zero-data-retention modes, chat-agent permissions and approvals; zero telemetry.
- Demo mode (`ORANGE_RUNTIME=demo`): runs the whole flow offline without any API key.

**Workspace, install and updates**
- One folder per project, the event log is the truth; export / import to move between computers, version history and rollback, the cache can move to this machine, migrations back up first.
- The installer checks every package against the sha256 in `uv.lock`; `orange self check / update / backup` (never automatic); optional components (local embedding / reranking models, MinerU, GROBID, the TeX Live image) downloaded on request, hash-pinned.

**Web UI**
- Complete English and Chinese interfaces, light and dark themes; the pages are listed under "Web UI" below.

**Not yet** (some planned for M2):

- Running experiments (a decision, see above); Docker / SSH experiment executors, Snakemake pipelines, MLflow.
- Elo tournament ranking of ideas; reading edits back from Word (Word is export only); Zotero sync.
- The Electron desktop shell, interactive terminal chat (TUI), native Windows (use WSL2); the plugin API, ACP.
- A published GitHub release: none exists yet (install from a source checkout, git or release files, see "Install").

**Known open items**:

- The new reasoning rule was retested on only 8 real points: all 4 worth doing passed, but of the 4 not worth doing only 1 was stopped (2 passed, 1 was not finished), so "no fatal flaw found" does not mean "worth doing". The cost baseline, the ledger against a provider's bill, and writing and review quality still need evaluation.
- The venue-tier gold set has only its CCF half (18 items); the OpenReview half (24 items) needs a logged-in OpenReview session.
- The fields of the 3 venue profiles have not been checked by a person yet; the evidence bars of the tier profiles are Orange's estimates.
- The OpenAlex source ids of NeurIPS and ICLR await confirmation.

Quality gates: about 12,700 automated Python tests plus the web tests; CI on ubuntu and macOS; offline eval gates on every PR that touches prompts or scoring; hard-coded UI string checks and pseudo-locale layout screenshots; real-model evals are run by hand on the maintainer's computer, not in CI.

## Install

**Requirements**: macOS (arm64 / x86_64) or Linux (x86_64 / aarch64); on Windows use WSL2. You do not
need Python or Node. If no uv is installed, the installer downloads a pinned
[uv](https://docs.astral.sh/uv/), and uv fetches Python 3.12.

| Method | Command | For | Notes |
|---|---|---|---|
| Published release (recommended, once one exists) | `curl -LsSf https://github.com/BennettL569/Orange-agent/releases/latest/download/install.sh \| sh`, or `sh packaging/install.sh` (GitHub release v0.1.0) | everyday use | includes the web UI |
| Release files you built or were given | `scripts/build_release.sh`, then `sh packaging/install.sh --source dist` | your own builds | building the web UI needs pnpm; installing does not |
| Source checkout | `sh packaging/install.sh --source /path/to/Orange-agent` | following local code | built with uv only; includes the web UI only if `scripts/build_web.sh` ran in the checkout |
| git | `sh packaging/install.sh --source git+https://github.com/BennettL569/Orange-agent[@REF]` | developers | cloned with git (the repository is public, no login needed), then built like a checkout: **no web UI** (build output is not committed) |

Every method installs the same way: Orange gets its own environment in `~/.orange/runtime/env` (with its
Python in `~/.orange/runtime/python`), every third-party package is checked against the sha256 recorded in
`uv.lock`, and `orange` is linked into `~/.local/bin`. Nothing else on the system changes.

**No GitHub release yet.** The default source is the GitHub release v0.1.0, which has not been
published yet. Until then, `sh packaging/install.sh` stops with a message that
names the alternatives: a source checkout or release files (`--source`). Details:
[packaging/README.md, "Installing without a published release"](packaging/README.md#12-installing-without-a-published-release).

**Mirrors** (mainland China): with `--mirror cn`, uv, the Python interpreter and the Python packages
come from mainland mirrors (Tsinghua TUNA PyPI, npmmirror). The checksums are still checked, and the
settings are remembered for the next upgrade. `--pypi-mirror`, `--python-mirror` and `--uv-mirror` set
one mirror at a time. Details: [user guide §1.1](docs/user-guide/en.md#11-mirrors-mainland-china).

```sh
sh packaging/install.sh --mirror cn --source <dist folder or checkout>
```

**Updates**: Orange never updates itself. `orange self check` looks for a newer release (stable channel
by default, `--beta` for pre-releases); `orange self update` asks, backs up `~/.orange` and your
workspaces, installs the new version with that release's checksum-verified installer and migrates the
workspaces. A failed update leaves the installed Orange as it was. Automatic checks are off by default
(`orange config set --app updates.auto_check true` lets the local server check about once a day); a
reminder appears when a check found something. Details:
[user guide §16.5](docs/user-guide/en.md#165-updating-orange).

**Uninstall**: remove `~/.orange/runtime/` and the link `~/.local/bin/orange`. Keep the rest of
`~/.orange` if you want: it holds your settings, the workspace registry and backups. An installation made
before 2026-12 (a uv tool) is removed with `uv tool uninstall orange-cli`.

Packaging details (why there are only wheels, how the web build gets into a wheel, how dependencies
are pinned) are in [packaging/README.md](packaging/README.md).

## Quick start

### 1. Demo mode (no API keys)

In demo mode, offline scripts stand in for every model call and the literature search uses built-in
samples. Everything generated is tagged `[DEMO]`.

```sh
mkdir my-research && cd my-research
export ORANGE_RUNTIME=demo           # must be set before the local server starts
orange init --name "My research"
orange direction set "Retrieval-augmented generation for low-resource languages"
orange direction scan                # broad direction: scan the field and propose sub-directions
orange direction show                # checklist and sub-directions
orange direction select 1,3          # sub-directions to explore
orange explore start --hours 0.2 --max-rounds 2 --budget 5 --follow
orange point list
orange explore report
orange web                           # open the board in your browser
```

The local server starts automatically the first time it is needed. If a server is already running
outside demo mode, run `orange server stop` first.

### 2. Real models

First leave demo mode:

```sh
orange server stop
unset ORANGE_RUNTIME
```

**Add providers.** API keys go only into the system keyring; config files hold only the key id.
`--key-stdin` reads the key from standard input, so it never lands in your shell history.

```sh
orange provider add deepseek  --preset deepseek  --key-stdin    # paste the key, Enter, then Ctrl-D
orange provider add moonshot  --preset moonshot  --key-stdin
orange provider add dashscope --preset dashscope --key-stdin
orange provider test deepseek
orange model list --provider deepseek                            # model ids you can use
```

Presets: `openai`, `anthropic`, `google`, `deepseek`, `moonshot`, `dashscope`, `zai`, `minimax`,
`volcengine`, `siliconflow`, `openrouter`, `xai`, `mistral`, and the local `ollama`, `vllm`, `lmstudio`.

**Route each role to a model.** `--app` sets the default for all projects; without it the setting
applies to the current project only.

```sh
orange model set --app orchestrator        dashscope:deepseek-v4.1-flash
orange model set --app direction_clarifier dashscope:deepseek-v4.1-flash
orange model set --app explorer            deepseek:deepseek-flash
orange model set --app literature_scout    dashscope:qwen-plus
orange model set --app novelty_critic      moonshot:kimi-k3        # preferably another family than the explorer
orange model set --app venue_assessor      dashscope:qwen-max
```

The same model can have different ids at different providers: DeepSeek V4.1 Flash is `deepseek-v4.1-flash` at
DashScope and `deepseek-flash` at DeepSeek's own API. Use the ids that `orange model list --provider <id>` shows.

**The judge panel** needs at least 3 models from at least 2 families:

```sh
orange config set --app models.panels.judge '["dashscope:deepseek-v4.1-flash", "moonshot:kimi-k3", "dashscope:qwen-max"]'
orange model routing                 # shows every role; an invalid panel is reported
```

**Literature APIs and target venues:**

```sh
orange api add openalex --kind openalex --mailto you@example.com   # polite pool of OpenAlex / Crossref
orange venue list --kind tier
orange venue target add tier/ccf-b-ai-ml-conf --priority primary
orange venue target add neurips --priority secondary
```

Then set a direction as in demo mode and explore, e.g. `orange explore start --hours 2 --budget 30 --follow`.
Budgets are in the project currency (CNY by default). When the money runs out the exploration pauses;
`orange budget raise 20` adds more, and the exploration can continue.

The step-by-step tutorial is [docs/user-guide/en.md](docs/user-guide/en.md).

## Commands

Global options: `-w/--workspace PATH|ID`, `--json` (machine-readable output), `--lang en|zh-CN`,
`--version`. Every command has `--help`.

| Command | Purpose |
|---|---|
| `orange init [PATH] [--name] [--locale en\|zh-CN] [--no-git] [--download-ccf]` | create a workspace |
| `orange direction set [TEXT] [-f FILE] [-e]` / `show` / `scan` / `select 1,3` | set the direction, see checklist and sub-directions, domain scan, choose sub-directions |
| `orange explore start [--hours] [--budget] [--max-rounds] [--depth quick\|standard\|deep] [--follow]` | start an exploration window |
| `orange explore status [--job] [--follow]` / `pause` / `resume` / `cancel` / `report [JOB]` / `orphaned` | progress, control, report, handle orphaned jobs |
| `orange point add "one-sentence idea" [--title --hypothesis --method --dataset --paper DOI\|arXiv\|title\|PDF-path --venue] [--yes] [--no-wait] [--no-draft]` | add a research point: Orange drafts the card, it is verified once you confirm it |
| `orange point confirm P0011,P0012` / `edit P0007 [--hypothesis …]` | confirm card drafts, change card fields |
| `orange point import notes.md\|paper.pdf\|- [--venue] [--max N]` | import the research ideas of notes or a PDF as drafts (duplicates left out) |
| `orange point list [--status] [--origin agent\|user] [--all] [--sort]` / `show P0007` | list and show points |
| `orange point verify P0007 …` / `select P0007 --venue …` / `archive` / `restore` / `pin` / `unpin` | verify, select, archive, restore, pin |
| `orange point fix P0007 D3 [--undo]` | tick off a defect listed by the reasoning check (changes only the count, never the verdict) |
| `orange point rate [P0007]` / `orange point archive P0007 --reason "…" [--never-again]` / `orange point judgement` | rate points (blind without an ID), archive with a reason, see what the explorers are told |
| `orange exp plan P0007` / `edit` / `lock` / `check` / `assign R0001 …` / `metric P0007 accuracy --is acc` / `verdict` / `export` | experiment plan: write, lock, compare with the imported results, say what a run or a value is, your conclusion, save as a sheet |
| `orange point start P0007` / `stage` / `complete` / `pause` / `resume` / `purge` | work stages after selection, completion, pause, permanently delete an archived point |
| `orange point rescore [P0007 …] [--budget] [--yes]` / `review-score P0007 C --note …` / `assess P0007 --venue …` | re-score under the current rubric, settle a disputed score, fine venue assessment |
| `orange point sync P0007` | import your edits of `points/P0007-*/point.md` |
| `orange inbox [--all]` / `orange answer Q0003 [TEXT] [--option N]` | see and answer questions |
| `orange venue list [--kind tier\|venue] [--search]` / `show ID` | venue and tier profiles |
| `orange venue profile new` / `edit` / `check` / `copy` / `delete` / `export` / `import` | your own venue profiles |
| `orange venue import LIST.csv --system … --edition …` / `rank QUERY` / `download ccf\|doaj` / `facts QUERY` / `data` | import ranking lists (kept on this computer), offline rank lookup, open lists on request, OpenAlex facts |
| `orange venue target add ID [--priority primary\|secondary\|fallback]` / `remove ID` / `list` | the project's target venues |
| `orange ref list` / `show` / `add` / `import FILE` / `verify` / `from-point` / `confirm` / `remove` / `check-retractions` / `fetch` / `text` | the reference library: add with verification, import reference lists, confirm by hand, retraction re-checks, open-access full texts |
| `orange kb add PATH [--scope project\|user]` / `list` / `status` / `refresh` | knowledge packs and files, index status, index changed files now |
| `orange skill add PATH [--scope project\|user]` / `list` / `override` / `diff` / `keep` / `check` / `confirm` | skills: install, override built-ins, diff, confirm scripts |
| `orange paper new` / `list` / `show` / `values` / `lint-numbers` / `cite-check` / `build` / `mark` | paper projects: ledger values, number check, citation gate, safe build, status |
| `orange paper write` / `outline` / `refs` / `accept-ref` / `dismiss-ref` / `progress` / `report` | the writing job: outline confirmation, sections, proposed references, progress and report |
| `orange template add FILE.zip` / `list`; `orange paper format W1` | add an official template; set venue, template, page limit and author names of a paper |
| `orange paper export-word W1 [--reference-doc template.docx] [--csl style.csl]` | export to Word (.docx) through your own Pandoc (3.1 or newer), with a list of what differs from the PDF |
| `orange paper cite-support W1 [--estimate \| --show]` | citation support check: see the number of model calls first, then start |
| `orange paper review [--panel]` / `reviews` / `accept-review` / `review-external` / `pack` | pre-submission self-check, review someone else's manuscript, export a writing package |
| `orange lint-numbers W1` | same as `orange paper lint-numbers`: numbers not from the evidence ledger |
| `orange run import RESULTS-FOLDER` / `list` / `show` / `mark` | import results computed elsewhere, show them, mark for_paper / void |
| `orange data import` / `register` / `list` / `show` / `edit` / `rehash` / `remove` / `manifest` | dataset registry (source, licence, version) and the SHA-256 manifest |
| `orange figure chart` / `redraw` / `register` / `list` / `show`; `orange table generate` / `list` / `show` | figures and tables from the evidence ledger; provenance of figures made elsewhere |
| `orange repro export (--paper W1 \| --run R1 …) [--out] [--zip] [--no-code]` | export a reproduction package |
| `orange compute list` / `add` / `remove` / `test` / `default` | register compute servers, test the SSH connection (no jobs are started on them) |
| `orange budget [--by role\|stage\|point\|model\|day]` / `budget report` / `budget raise AMOUNT [--job]` | spending, cost report, add budget |
| `orange provider list [--policy]` / `add` / `key` / `test` / `self-hosted` / `zdr` | model providers and API keys; self-hosted and zero-data-retention marks |
| `orange model list [--provider]` / `set ROLE PROVIDER:MODEL [--app]` / `panel` / `fallbacks` / `routing` | model catalog, role routing, judge panel and fallbacks |
| `orange api list` / `add` / `enable` / `disable` / `test` | literature and other non-model APIs (OpenAlex, Crossref, Unpaywall, Semantic Scholar …) |
| `orange config show [KEY] [--app]` / `set KEY VALUE [--app]` / `reload` | project / app settings; take in a hand edit of `orange.toml` |
| `orange chat list` / `show` / `rename` / `delete` | chat sessions shared with the web chat |
| `orange privacy dataflow [--all]` / `crash-reports`; `orange permissions show` / `mode` / `reviewer` / `rule add\|remove` | data-flow report, local crash reports; chat-agent permissions |
| `orange component list` / `status` / `install` / `cancel` / `remove` | optional components: local embedding / reranking models, MinerU, GROBID, the TeX Live image |
| `orange history [-n N]` / `orange rollback VERSION [--yes]` | version history and rollback (the current state is saved first) |
| `orange export [-o PATH] [--include-git]` / `orange import ARCHIVE [FOLDER] [--new-id] [--no-git]` | export the workspace as a zip (no caches, PDFs or experiment code) / restore it from the archive |
| `orange cache show` / `move [--back]` | show / move the workspace cache (keep it on this machine for sync or external drives) |
| `orange workspace list` / `remove REF [--yes]` | the project list; take a project off it (no project file is deleted or changed) |
| `orange workspace new-id [FOLDER] [--yes]` | give a copied project folder an ID of its own, so that it becomes a separate project |
| `orange web [--no-open]` | open the web board (single-use login link) |
| `orange server start` / `stop [--force]` / `status` | the local server |
| `orange doctor [--rebuild]` | check installation, workspace and server; `--rebuild` rebuilds state from the event log |
| `orange migrate [--dry-run] [--all]` | check and migrate the workspace format version (backed up first) |
| `orange self check` / `update [--beta] [--version V] [--dry-run]` / `backup` | look for a new version / back up, install it and migrate the workspaces (asks first) / back up `~/.orange` and the workspaces |

## Web UI

`orange web` starts the local server if needed and opens your browser with a single-use login code.
The code is exchanged for an HttpOnly cookie and then expires, so the token never appears in a URL
or a log. `orange web --no-open` only prints the link.

Pages: workspaces, overview, research points (board and detail), papers (list and a page per paper),
references, data & figures, experiments (run list and run detail), inbox, the exploration panel,
direction, chat, version history and settings. The UI switches between English and Chinese and between
light and dark themes, and SSE keeps it up to date.

## Workspace layout

```
my-research/
├─ orange.toml        project settings: languages, target venues, verification policy, exploration
│                     and budget limits, project-level model routing
├─ ORANGE.md          notes for the agents (AGENTS.md is an alias)
├─ .orange/events/    the authoritative event log (monthly JSONL files, kept in git)
├─ .orange/skills/    project skills
├─ .orange-cache/     state.db and other caches (git-ignored, safe to delete, rebuilt automatically)
├─ direction/         direction.md (yours), clarifications.md, scan.md, reports/<job>.md
├─ points/            generated point views: P0007-<slug>/point.md … (edit, then orange point sync)
├─ references/        pdf/, parsed/ (not in git by default), notes/
├─ knowledge/         project knowledge base
├─ data/              raw/ (read-only), processed/
├─ experiments/       imported experiment runs
├─ results/           figures/, tables/
└─ papers/            paper projects and writing packs
```

The app folder `~/.orange` (override with `ORANGE_HOME`) holds `config.toml` (app settings, no keys),
`durable.sqlite` (DBOS job state), `server.json` (mode 0600: port, token), `workspaces.json` (workspace
registry), `skills/`, `knowledge/` and `runtime/` (the uv and wheels downloaded by the installer).

## Privacy and security

- **Zero telemetry.** Orange reports nothing. At startup it switches off the telemetry built into its
  dependencies (DBOS Conductor, OpenTelemetry/Logfire, HF Hub, LanceDB …); `orange doctor` checks this.
- **127.0.0.1 only.** The server checks the Host and Origin headers and requires an
  `X-Orange-Client` header on every request that changes state. The CLI authenticates with the token
  in `~/.orange/server.json` (0600); the web UI uses a cookie obtained with a single-use code.
- **API keys live only in the system keyring.** Headless Linux without a keyring falls back to a
  passphrase-encrypted `~/.orange/secrets.enc`; in CI, `ORANGE_SECRET_<ID>` variables can supply
  keys. Subprocesses start with a clean environment that holds no keys.
- **What leaves your machine.** By default the literature search sends keywords only
  (`literature.external_search = "keywords_only"`; also `off` or `full`). For unpublished ideas, set
  `privacy.local_models_only = true` to allow only local models. Direction and point texts go only
  to the model providers you configured. Orange reads the list of releases only when you ask
  (`orange self check|update`, "Check now" in the web UI) or turn on `updates.auto_check`, and the request
  carries nothing about you.
- **File access.** File endpoints resolve real paths and refuse anything outside the workspace.

## Architecture

```
 ┌─────────────┐  HTTP + SSE (127.0.0.1, token / cookie)  ┌──────────────────────────────────────────┐
 │ orange CLI  │ ───────────────────────────────────────▶ │ orange-server (FastAPI)                  │
 │ Typer+Rich  │                                          │  REST /api · SSE event stream · AG-UI chat│
 └─────────────┘                                          │  security baseline · web UI (static/)    │
 ┌─────────────┐                                          │  DBOS durable jobs: explore / verify /   │
 │ web board   │ ───────────────────────────────────────▶ │  scan / analyze (one model call = 1 step)│
 │ React+Vite  │                                          └──────┬───────────────────────┬───────────┘
 └─────────────┘                                                 │                       │
                                                                 ▼                       ▼
          ┌──────────────────────────────────────┐   ┌──────────────────────────────────────────┐
          │ orange-core (domain, framework-free)  │   │ orange-runtime (only importer of          │
          │ workspace · event log + projection   │◀──│ pydantic_ai): AgentRuntime, model adapters,│
          │ explore pipelines · points · questions│   │ chat                                       │
          │ venues · literature · budget · models │   └──────────────────────────────────────────┘
          │ kb · skills · i18n                    │   ┌──────────────────────────────────────────┐
          └──────────────────────────────────────┘◀──│ orange-capabilities (framework-agnostic   │
                       │                              │ tool definitions)                          │
                       ▼                              └──────────────────────────────────────────┘
   workspace folder (.orange/events/*.jsonl is the truth) · ~/.orange (settings, DBOS database, key refs)
```

import-linter enforces the package boundaries. The engineering contract is
[docs/dev/ARCHITECTURE.md](docs/dev/ARCHITECTURE.md); the exploration pipeline design is
[docs/dev/EXPLORE-PIPELINE.md](docs/dev/EXPLORE-PIPELINE.md).

## Development

```sh
uv sync --all-packages                         # all Python packages and dev tools
uv run orange --help                           # run from the source tree
uv run pytest -q -m "not slow and not live"    # tests (no network, no LLM calls)
uv run ruff check packages && uv run lint-imports
uv run python -m orange_core.i18n.check        # English / Chinese catalogs in sync
scripts/check_all.sh                           # every CI check (see docs/dev/CI.md)

pnpm --dir web install && pnpm --dir web dev:mock   # web development against an in-browser mock backend
scripts/build_web.sh                           # build the web UI into orange_server/static/
scripts/build_release.sh --smoke               # the five wheels + a sandboxed install smoke test
```

Use a temporary `ORANGE_HOME` for tests and manual runs; never touch your real `~/.orange`.

## License

Orange is licensed under [Apache-2.0](LICENSE). Every dependency is chosen to
be compatible with Apache-2.0, and `scripts/check_licenses.py` enforces this in CI (policy in
[docs/dev/CI.md](docs/dev/CI.md)). Material ported from other projects keeps its own license and is recorded in
`third_party/` and [docs/porting/](docs/porting/). Model catalog data comes from
[models.dev](https://models.dev) (MIT).
