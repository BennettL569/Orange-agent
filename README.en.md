# Orange: an academic research agent that runs on your machine

[简体中文](README.md) · [User guide](docs/user-guide/en.md) · [Changelog](CHANGELOG.md) · [Plan v0.3 (Chinese)](docs/Orange-规划-v0.3.md)

Orange is a research assistant that runs on your own computer. It is built for CS/AI, data science
and computational science and engineering. You give it a research direction. It helps you sharpen
the direction and scans the field. Then it searches for research points over long unattended runs,
checks each point against the literature and the reasoning of several model families, and grades it
honestly against your target venues or venue tiers. When something is unclear, it puts a question in
your inbox instead of guessing.

> **Version 0.1.0 is an early release for personal use.** The research-point engine works
> (plan milestone M1a, node 1). Experiments, writing and review are not built yet; see "Status" below.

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

Built:

- **M0 technical validations** (automated tests): DBOS crash recovery (P0-2), runtime contract tests
  (P0-3), web skeleton (P1-6), local-server security self-test (P1-8).
- **M1a node 1, the complete CLI flow**
  - Research direction: a 6-item checklist (domain, problem, method, data, metric, compute). A broad
    direction gets a domain scan and you choose sub-directions; a detailed one gets one question per
    missing item.
  - Autonomous exploration in rounds. Explorers write idea cards from three perspectives. The cards
    are deduplicated, screened for novelty against the literature and scored by a judge panel; a
    UCB rule picks the top k for verification. Exploration stops at the time window, the budget, the
    round limit or after idle rounds, and ends with a report.
  - Quick verification: a wider literature search, a novelty re-check, and reasoning verification by
    at least two model families.
  - Venue assessment: 15 built-in tier profiles (CCF A/B/C, SCI Q1/Q2 …) and 3 venue profiles; a
    save rule decides whether a point is kept.
  - Research-point management: the full state machine, plus add, verify, select, archive, pin and
    two-way sync of `point.md`.
  - Question inbox, budget and cost ledger.
  - Model registry: 16 provider presets, a models.dev catalog snapshot, three-level routing (task /
    project / app) and diversity rules for the judge panel.
  - Demo mode (`ORANGE_RUNTIME=demo`): runs the whole flow offline without any API key.
- **Parts of node 2**: the web UI (point board, point detail, inbox, exploration panel, direction
  page, settings, chat), complete English and Chinese interfaces, tier profiles, exploration reports.
- Packaging: the built web UI is inside the wheel (users need no Node). A one-line installer puts
  Orange into its own environment under `~/.orange/runtime`, every package checked against the sha256
  in `uv.lock`. `orange self check` / `update` / `backup`: update reminders (never automatic), stable and
  beta channels, a backup before each update and the workspace migration after it.
- Optional components (`orange component install`): local embedding and reranking models (Qwen3 0.6B),
  MinerU PDF parsing, GROBID (PDF titles), the TeX Live image; downloaded on request, version- and
  hash-pinned. The local models and MinerU run offline once installed; GROBID runs in Docker on this
  computer with its online lookups off.

**Not built yet** (planned for M1b / M2):

- Experiments: the minimal-verification-experiment (MVE) runner is only a local-subprocess
  `RunSpec` skeleton. Standard and deep verification fall back to reasoning verification and record why.
- Paper writing and LaTeX, the Word channel, the citation-checking pipeline.
- Review (methods review, citation review, multi-model review panel).
- Docker and SSH remote-GPU executors.
- Elo tournament ranking of ideas, Zotero integration.
- Knowledge-base search with the local embedding and reranking models (the `embedder` / `reranker`
  roles can be routed; the knowledge base still searches by keywords).
- Desktop shell, interactive terminal chat (TUI), native Windows (use WSL2).
- A published release: none exists yet (install from a checkout or from release files, below).

## Install

**Requirements**: macOS (arm64 / x86_64) or Linux (x86_64 / aarch64); on Windows use WSL2. You do not
need Python or Node. If no uv is installed, the installer downloads a pinned
[uv](https://docs.astral.sh/uv/), and uv fetches Python 3.12.

| Method | Command | For | Notes |
|---|---|---|---|
| Published release (recommended, once one exists) | `curl -LsSf https://github.com/BennettL569/Orange-agent/releases/latest/download/install.sh \| sh`, or `sh packaging/install.sh` (GitHub release v0.1.0) | everyday use | includes the web UI |
| Release files you built or were given | `scripts/build_release.sh`, then `sh packaging/install.sh --source dist` | your own builds | building the web UI needs pnpm; installing does not |
| Source checkout | `sh packaging/install.sh --source /path/to/Orange-agent` | following local code | built with uv only; includes the web UI only if `scripts/build_web.sh` ran in the checkout |
| git | `sh packaging/install.sh --source git+ssh://git@github.com/BennettL569/Orange-agent[@REF]` | developers | cloned with your git login, then built like a checkout: **no web UI** (build output is not committed) |

Every method installs the same way: Orange gets its own environment in `~/.orange/runtime/env` (with its
Python in `~/.orange/runtime/python`), every third-party package is checked against the sha256 recorded in
`uv.lock`, and `orange` is linked into `~/.local/bin`. Nothing else on the system changes.

**No public release yet.** The default source is the GitHub release v0.1.0, which has not been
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
orange model set --app orchestrator        deepseek:deepseek-v4-pro
orange model set --app direction_clarifier deepseek:deepseek-v4-pro
orange model set --app explorer            deepseek:deepseek-flash
orange model set --app literature_scout    dashscope:qwen-plus
orange model set --app novelty_critic      moonshot:kimi-k3        # preferably another family than the explorer
orange model set --app venue_assessor      dashscope:qwen-max
```

**The judge panel** needs at least 3 models from at least 2 families:

```sh
orange config set --app models.panels.judge '["deepseek:deepseek-v4-pro", "moonshot:kimi-k3", "dashscope:qwen-max"]'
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
| `orange init [PATH] [--name] [--locale en\|zh-CN] [--no-git]` | create a workspace |
| `orange direction set [TEXT] [-f FILE] [-e]` / `show` / `scan` / `select 1,3` | set the direction, see checklist and sub-directions, domain scan, choose sub-directions |
| `orange explore start [--hours] [--budget] [--max-rounds] [--depth quick\|standard\|deep] [--follow]` | start an exploration window |
| `orange explore status [--job] [--follow]` / `pause` / `resume` / `cancel` / `report [JOB]` | progress, control, report |
| `orange point add "one-sentence idea" [--title --hypothesis --method --dataset --paper DOI\|arXiv\|title\|PDF-path --venue] [--yes] [--no-wait] [--no-draft]` | add a research point: Orange drafts the card, it is verified once you confirm it |
| `orange point confirm P0011,P0012` / `edit P0007 [--hypothesis …]` | confirm card drafts, change card fields |
| `orange point import notes.md\|paper.pdf\|- [--venue] [--max N]` | import the research ideas of notes or a PDF as drafts (duplicates left out) |
| `orange point list [--status] [--origin agent\|user] [--all] [--sort]` / `show P0007` | list and show points |
| `orange point verify P0007 …` / `select P0007 --venue …` / `archive` / `restore` / `pin` / `unpin` | verify, select, archive, restore, pin |
| `orange point sync P0007` | import your edits of `points/P0007-*/point.md` |
| `orange inbox [--all]` / `orange answer Q0003 [TEXT] [--option N]` | see and answer questions |
| `orange venue list [--kind tier\|venue] [--search]` / `show ID` | venue and tier profiles |
| `orange venue target add ID [--priority primary\|secondary\|fallback]` / `remove ID` / `list` | the project's target venues |
| `orange budget [--by role\|stage\|point\|model\|day]` / `budget raise AMOUNT [--job]` | spending, add budget |
| `orange provider list` / `add` / `key` / `test` | model providers and API keys |
| `orange model list [--provider]` / `set ROLE PROVIDER:MODEL [--app]` / `routing` | model catalog and role routing |
| `orange api list` / `add` / `test` | literature and other non-model APIs (OpenAlex, Crossref, Unpaywall, Semantic Scholar) |
| `orange config show [KEY] [--app]` / `set KEY VALUE [--app]` | project settings (`orange.toml`) or app settings (`~/.orange/config.toml`) |
| `orange kb add PATH [--scope project\|user]` / `list` | knowledge packs |
| `orange skill add PATH [--scope project\|user]` / `list` | skills |
| `orange web [--no-open]` | open the web board (single-use login link) |
| `orange server start` / `stop [--force]` / `status` | the local server |
| `orange doctor [--rebuild]` | check installation, workspace and server; `--rebuild` rebuilds state from the event log |
| `orange migrate [--dry-run]` | check and migrate the workspace format version |
| `orange export [-o PATH] [--include-git]` | export the workspace as a zip (no caches, PDFs or experiment code) |
| `orange self check` / `update [--beta] [--version V] [--dry-run]` / `backup` | look for a new version / back up, install it and migrate the workspaces (asks first) / back up `~/.orange` and the workspaces |

## Web UI

`orange web` starts the local server if needed and opens your browser with a single-use login code.
The code is exchanged for an HttpOnly cookie and then expires, so the token never appears in a URL
or a log. `orange web --no-open` only prints the link.

Pages: workspaces, overview, point board, point detail (conclusion, scores, venue fit, closest work),
inbox, direction (checklist and sub-directions), exploration panel (live progress, pause / resume /
cancel, report), settings (model routing, providers, APIs, budget, target venues) and chat (driven by
the orchestrator role). The UI switches between English and Chinese, and SSE keeps it up to date.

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
├─ experiments/       experiments (M1b)
├─ results/           figures/, tables/
└─ papers/            papers (M1b)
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

Orange is for personal use for now and has no open-source license yet. Every dependency is chosen to
be compatible with Apache-2.0, and `scripts/check_licenses.py` enforces this in CI (policy in
[docs/dev/CI.md](docs/dev/CI.md)). Material ported from other projects is recorded in
`third_party/` and [docs/porting/](docs/porting/). Model catalog data comes from
[models.dev](https://models.dev) (MIT).
