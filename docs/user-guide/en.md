# Orange user guide (v0.1)

[简体中文](zh-CN.md) · [Back to the README](../../README.en.md)

This guide starts at installation. First you run the whole flow in demo mode, then you connect real
models and explore a real direction. Every command can be copied as is, and any command accepts
`--help` for all its options.

- [1. Install and check](#1-install-and-check)
- [2. Demo mode: the whole flow in ten minutes](#2-demo-mode-the-whole-flow-in-ten-minutes)
- [3. A real project](#3-a-real-project)
- [4. Models](#4-models)
- [5. Literature APIs and target venues](#5-literature-apis-and-target-venues)
- [6. The research direction](#6-the-research-direction)
- [7. Autonomous exploration](#7-autonomous-exploration)
- [8. Managing research points](#8-managing-research-points)
- [9. The inbox](#9-the-inbox)
- [10. Budget and costs](#10-budget-and-costs)
- [11. The web board](#11-the-web-board)
- [12. Settings](#12-settings)
- [13. Knowledge packs and skills](#13-knowledge-packs-and-skills)
- [14. Maintenance](#14-maintenance)
- [15. FAQ](#15-faq)

## 1. Install and check

Installation options are in the [README](../../README.en.md#install). The usual ones are:

```sh
sh packaging/install.sh                       # the release (with the web UI)
sh packaging/install.sh --source dist         # or the wheels you built with scripts/build_release.sh
```

Then check the installation:

```sh
orange --version          # orange 0.1.0
orange doctor             # installation, workspace and local server
```

`orange doctor` marks each check with ✓ / ! / ✗. It covers the Orange home, app settings, the
server connection, the keyring, the web UI files, telemetry being off, the search index and
interrupted jobs. The first time, it also starts the local server ("Starting the Orange server…").

The interface language follows the project. To change it for one command, use
`orange --lang zh-CN doctor`; for a whole session, set `ORANGE_LOCALE=zh-CN`.

## 2. Demo mode: the whole flow in ten minutes

Demo mode needs no API key and calls no model. Offline scripts make every "judgment" (the text is
tagged `[DEMO]`), and the literature search uses built-in samples. It is the easiest way to learn
the flow and the UI.

> Demo mode takes effect **when the local server starts**. If a server is already running, run
> `orange server stop` first.

```sh
mkdir demo-research && cd demo-research
export ORANGE_RUNTIME=demo
orange init --name "Demo project"
```

**Set a direction.** Orange checks it against the clarification checklist in the background:

```sh
orange direction set "Retrieval-augmented generation for low-resource languages"
orange direction show
```

```
╭─ Research direction (revision 1) · rough ─────────────────╮
│ Retrieval-augmented generation for low-resource languages │
╰───────────────────────────────────────────────────────────╯
Checklist
Item        Understood as
Domain   ✓  Retrieval-augmented generation for low-resource languages
Problem  ✗  —
Method   ✗  —
...
The direction is still rough (Problem, Method, Data, Metric, Compute missing): scan the field with
"orange direction scan" to get sub-directions to choose from.
```

**Scan the field and choose sub-directions:**

```sh
orange direction scan                       # starts a scan job, e.g. J0002
orange explore status --job J0002 --follow  # wait until it is done
orange direction show                       # 3–8 sub-directions: heat, competition, compute need, venue match
orange direction select 2                   # several at once: "1,3"
```

The scan also puts a "research scope" question in the inbox (`orange inbox`).
`orange direction select` sets the sub-directions directly, which has the same effect as answering it.

**Set target venues** (venue assessment measures points against them):

```sh
orange venue target add tier/ccf-b-ai-ml-conf
orange venue target add neurips --priority secondary
orange venue target list
```

**Explore:**

```sh
orange explore start --hours 0.2 --max-rounds 3 --budget 5 --follow
```

`--follow` shows each round live: the phase (exploring, deduplicating, screening, scoring,
selecting, verifying, assessing venue fit …), points added and dropped, and money spent. Ctrl-C
only stops watching; the exploration continues in the background.

**Look at the results:**

```sh
orange point list                 # status, conclusion, composite score, best target reached, cost, flags
orange point show P0005           # problem, hypothesis, method, the seven score dimensions, venue fit and gaps
orange explore report             # the report of the run (also in direction/reports/<job>.md)
orange web                        # the same data in your browser
```

**Add an idea of your own:**

```sh
orange point add "Cross-lingual retrieval distillation improves RAG recall for low-resource languages"
orange point verify P0001
orange inbox                      # if information is missing, Orange asks about this point
orange answer Q0002 --option 1    # choose option 1, or answer in your own words
orange point verify P0001         # verify again after answering
orange point show P0001
```

That is the demo. To leave demo mode, `unset ORANGE_RUNTIME` and run `orange server stop`.

## 3. A real project

```sh
mkdir -p ~/research/rag-lowres && cd ~/research/rag-lowres
orange init --name "Low-resource RAG"
```

`orange init` creates the workspace layout (see the [README](../../README.en.md#workspace-layout))
and a git repository for automatic snapshots (`--no-git` skips it): while the server has the
workspace open, Orange commits a snapshot after every job, direction change and edit of a research
point (`[git] auto_commit = false` turns this off). `--locale zh-CN` makes the interface and agent
languages Chinese for this project; the paper language stays English (`paper_language = "en"`;
change it with `orange config set locale.paper_language zh-CN`).

Open `ORANGE.md` and write down what the agents cannot infer: available compute, data you may or
may not use, deadlines, preferred methods and terms. Orange reads this file at the start of every task.

Commands run inside this folder (or any subfolder) apply to this project. From elsewhere, pass the
project with `-w PATH`.

## 4. Models

### 4.1 Providers

```sh
orange provider list                                             # every preset and its key status
orange provider add deepseek --preset deepseek --key-stdin       # paste the key, Enter, Ctrl-D
orange provider add moonshot --preset moonshot --key-stdin
orange provider add dashscope --preset dashscope --key-stdin
orange provider test deepseek
```

- Keys live only in the system keyring (macOS Keychain, Linux Secret Service). `~/.orange/config.toml`
  holds only the key id.
- To replace a key, run `orange provider key deepseek --key-stdin`.
- Presets know their API address. `--region cn|intl` switches between the mainland-China and
  international endpoints, and `--base-url` points to your own gateway. For a service without a
  preset, use `--kind openai-compatible --base-url …`.
- Local models: `orange provider add ollama --preset ollama` (no key).

### 4.2 Route roles to models

```sh
orange model list --provider deepseek     # model ids (models.dev catalog snapshot)
orange model set --app orchestrator        deepseek:deepseek-v4-pro
orange model set --app direction_clarifier deepseek:deepseek-v4-pro
orange model set --app explorer            deepseek:deepseek-flash
orange model set --app literature_scout    dashscope:qwen-plus
orange model set --app novelty_critic      moonshot:kimi-k3
orange model set --app venue_assessor      dashscope:qwen-max
```

| Role | What it does | Suggestion |
|---|---|---|
| `orchestrator` | the main agent of the web chat page | strong reasoning model |
| `direction_clarifier` | the checklist and the domain-scan synthesis | strong reasoning model |
| `explorer` | writes idea cards (three perspectives in parallel) | mid-range, cheap model |
| `literature_scout` | literature-related helper judgments | cheap long-context model |
| `novelty_critic` | judges novelty against the retrieved works | preferably another family than the explorer |
| `judge` | panel scoring and reasoning verification | **at least 3 models from at least 2 families** (below) |
| `venue_assessor` | assesses points against target venue profiles | strong reasoning model |

Routing has three levels: task > project (`orange model set` without `--app`, written to
`orange.toml`) > app (`--app`, written to `~/.orange/config.toml`).

### 4.3 The judge panel

The panel scores idea cards and verifies reasoning. It needs at least 3 members from at least 2
model families, so that no vendor's models grade their own output:

```sh
orange config set --app models.panels.judge '["deepseek:deepseek-v4-pro", "moonshot:kimi-k3", "dashscope:qwen-max"]'
orange model routing
```

`orange model routing` lists the model each role actually uses and where the setting comes from.
The judge row shows the first member, with the others in the "Fallbacks" column. An invalid setup
(too few members or families, a wrong model id) is reported here.

## 5. Literature APIs and target venues

```sh
orange api list
orange api add openalex --kind openalex --mailto you@example.com
orange api add crossref --kind crossref --mailto you@example.com
orange api add semantic_scholar --kind semantic_scholar --key-stdin    # if you have a key
orange api test openalex
```

With `--mailto`, OpenAlex and Crossref serve your requests from their polite pool, which is more
reliable.

The target venues decide which standards venue assessment applies:

```sh
orange venue list --kind tier                     # 15 tier profiles (CCF A/B/C, SCI Q1/Q2, EI, PKU core …)
orange venue list --search learning
orange venue show tier/ccf-b-ai-ml-conf           # rank, scope, review criteria, evidence bar
orange venue target add tier/ccf-b-ai-ml-conf --priority primary
orange venue target add tier/sci-q2-ml-datasci-journal --priority fallback
orange venue target remove tier/sci-q2-ml-datasci-journal
```

Save rule: a point is kept when it reaches `venues.save_threshold` on **any** target (default
`borderline`). Otherwise its status is "below the bar", with a list of gaps for every target.

## 6. The research direction

```sh
orange direction set "… a paragraph describing your direction …"
orange direction set -f my-direction.md       # from a file ("-" reads standard input)
orange direction set -e                       # in $EDITOR
orange direction show
```

`direction/direction.md` is your file and the source of truth; you may also edit it directly.

Orange checks the direction against six items: domain, problem, method, data, metric, compute. Code
counts the missing items, not the model:

- **3 or more missing: a rough direction.** Run `orange direction scan`. It retrieves the most cited
  and the newest works of the last three years and synthesizes 3–8 sub-directions. Each gets a heat,
  competition, compute need and venue match rating, plus key works, which must come from the real
  search results. The result is written to `direction/scan.md`. Then choose with
  `orange direction select 1,3`. Exploration waits until you have chosen.
- **2 or fewer missing: a detailed direction.** Each missing item becomes a blocking question in the
  inbox. The answers go to `direction/clarifications.md`, which every agent reads.

When the direction changes, Orange re-checks the checklist and flags existing points as
"needs re-checking" (`~` in the list).

## 7. Autonomous exploration

```sh
orange explore start --hours 2 --budget 30 --max-rounds 10 --depth quick --follow
```

| Option | Meaning | Default (`orange.toml`) |
|---|---|---|
| `--hours` | time window in hours | `explore.max_hours` = 8 |
| `--budget` | money limit of the window (project currency) | `budget.explore_window` = 50 |
| `--max-rounds` | maximum rounds (≤ 50) | `explore.max_rounds` = 10 |
| `--depth` | verification depth `quick` / `standard` / `deep` | `points.verify_depth` = standard |
| `--gpu-hours` | GPU-hour limit for verification experiments | — |
| `--prevent-sleep` | keep the computer awake during the window | off |
| `--follow` | watch the progress after starting | off |

Each round goes like this:

1. Read the context: direction, existing points, negative memory, lessons learned.
2. Three explorers write idea cards in parallel: literature gaps, method transfer, new data or benchmarks.
3. Deduplicate the cards.
4. Screen each card: a literature search and a novelty check.
5. The judge panel scores N/S/F/V/C.
6. A UCB rule picks the top k for verification.
7. Verify, then assess venue fit.
8. Record the lessons.

The run stops when the time, the budget or the rounds are used up, or after 3 rounds without a new
point, and then writes a report.

Verification depth:

- `quick`: a wider literature search and a novelty re-check, then reasoning verification by two
  model families. If all families pass, the point is "verified (reasoning)"; if they disagree, it is
  "inconclusive". Venue assessment goes through the targets by priority and stops as soon as one
  target satisfies the save rule.
- `standard`: quick plus a minimal verification experiment (MVE). v0.1 has no experiment runner yet,
  so it falls back to reasoning verification and records the reason `mve_fallback_reasoning`.
- `deep`: reasoning verification by three families; venue assessment for **every** target, with
  extra judge models.

Control:

```sh
orange explore status            # the latest exploration
orange explore status --follow
orange explore pause             # pauses at the next checkpoint (between rounds or points)
orange explore resume
orange explore cancel
orange explore report            # the latest one, or a given job: orange explore report J0005
```

A project runs at most one exploration at a time, and a paused one counts. Explorations are durable
jobs: after a shutdown or a server restart they continue from the last finished step, and paid model
calls are not repeated. If the workspace folder cannot be found when a job is recovered (for example,
an external disk is not mounted), the job becomes "orphaned". Once the folder is back, resume it with
`orange explore resume` or cancel it. While the folder is still missing, `orange explore orphaned`
lists such jobs (it needs no workspace) and `orange explore orphaned --abandon JOB` gives one up; the
web Workspaces page shows them too.

## 8. Managing research points

```sh
orange point list                          # archived points are hidden by default
orange point list --status verified,selected --sort score
orange point list --origin user --all      # only yours, including archived
orange point show P0007
```

Statuses:

| Status | Meaning |
|---|---|
| candidate | made by the agents and screened |
| unverified | added by you |
| queued, verifying | waiting for or under verification |
| verified | passed verification |
| inconclusive | no clear result |
| below the bar | passed the gates but reached no target |
| rejected | failed a hard gate |
| selected | chosen by you to work on |
| archived | soft-deleted |

Flags in the last column: ★ pinned · ? needs your input · ‖ paused · ! failed · ~ needs re-checking ·
± judges disagree.

```sh
orange point add "one-sentence idea" --hypothesis "a falsifiable hypothesis" --dataset MIRACL --paper 2401.01234
orange point verify P0007 P0008            # several at once
orange point verify P0007 --depth deep     # deep: a third model family re-checks it, every target is assessed
orange point pin P0007                     # pinned points are verified first
orange point select P0007 --venue tier/ccf-b-ai-ml-conf --yes   # choose a point; confirms direction and primary target
orange point archive P0009 --reason "duplicates another project of the group"
orange point restore P0009
```

- Your points go straight to the verification queue when `points.verify_mode = "auto"` (the
  default). With `manual`, they wait for `point verify`. If the hypothesis or the method is empty,
  Orange first completes the card. If key information is missing, it asks about this point only;
  other points carry on. Once you answer, Orange starts a verification of the point by itself when
  no exploration is running.
- A point with a conclusion (verified, below the bar, rejected) that is flagged "~ needs re-checking"
  (the direction changed, or you edited point.md and ran `point sync`) can be verified again with
  `orange point verify`; a conclusion nothing has invalidated is not re-verified.
- Agent points that fail a gate are archived as negative memory with the reason, so they are never
  proposed again.

**Editing `point.md`.** The files `point.md`, `evidence.md`, `critique.md` and `venue-fit.md` in
`points/P0007-<slug>/` (just `points/P0013/` for titles in Chinese or other non-Latin scripts) are
views generated from the event log. In `point.md`, edit only the text
between the `orange:begin` and `orange:end` markers (title, problem, hypothesis, motivation,
method), then run:

```sh
orange point sync P0007
```

Orange imports the changed fields and warns about conflicts if the point changed elsewhere in the meantime.

## 9. The inbox

```sh
orange inbox               # open questions; "blocking" means something waits for the answer
orange inbox --all         # also answered and cancelled questions
orange answer Q0003 --option 2
orange answer Q0003 "MIRACL, five low-resource language subsets; metric Recall@20"
orange answer Q0003 --option 1 "a note…"          # an option plus a note
```

A code rule decides whether a question blocks; the setting `points.ask_policy` is `balanced` or
`strict`. Direction-level questions (such as the research scope) block the exploration. A point-level
question blocks only that point.

## 10. Budget and costs

```sh
orange budget                       # total spending, by role by default
orange budget --by stage            # or by point / model / day
orange budget raise 20              # more budget for the project
orange budget raise 5 --job J0005   # more budget for one paused job
orange explore resume
```

Every model call is recorded in the cost ledger. `budget.currency` is CNY by default; USD prices are
converted with `budget.usd_to_cny`. A model without a known price is recorded as unknown, never as 0.
When the money runs out the job pauses (reason: budget); add budget and resume it.

## 11. The web board

```sh
orange web            # opens your browser with a single-use login link
orange web --no-open  # only prints the link
```

The web UI and the CLI share the same data, and SSE keeps the page up to date. Pages:

- overview and point board;
- point detail;
- inbox and direction page;
- exploration panel: start, pause, resume, cancel, report;
- settings: model routing, providers and keys, literature APIs, budget, target venues;
- chat, driven by the `orchestrator` role. It can use Orange's tools and asks for your approval
  before actions with side effects.

The login link works once and expires soon. After that, an HttpOnly cookie keeps you signed in.
Run `orange web` again for a new link.

## 12. Settings

```sh
orange config show                          # project settings (orange.toml)
orange config show explore.max_rounds
orange config set explore.max_rounds 20
orange config set points.verify_mode manual
orange config show --app                    # app settings (~/.orange/config.toml, no keys)
orange config set --app locale.ui_locale zh-CN
```

A value can be a number, `true`/`false`, `null` (back to the default), a JSON list or text. Useful keys:

| Key | Meaning |
|---|---|
| `locale.ui_locale` / `agent_language` / `paper_language` | interface / agent writing / paper language |
| `points.verify_mode` | `auto` or `manual` |
| `points.verify_depth` | `quick` / `standard` / `deep` |
| `points.ask_policy` | `balanced` or `strict` |
| `explore.max_rounds`, `explore.top_k`, `explore.idle_rounds_stop`, `explore.max_hours` | exploration limits |
| `budget.currency`, `budget.usd_to_cny`, `budget.project_limit`, `budget.explore_window` | budget |
| `venues.save_threshold` | `borderline` or `meets` |
| `literature.external_search` | `off` / `keywords_only` / `full`: what may be sent to external literature services |
| `privacy.local_models_only` | `true` allows only local models in this project |
| `models.panels.judge` | the judge panel (JSON list) |

You can also edit `orange.toml` directly; it is the authoritative project configuration.

## 13. Knowledge packs and skills

```sh
orange kb add ./my-kbpack               # a folder with kbpack.toml; --scope user for all projects
orange kb list
orange skill add ./my-skill             # a folder with SKILL.md
orange skill list                       # by layer: built-in, user, project
```

### 13.1 Compare PDF parsers on your own papers

The knowledge base reads PDFs with a fast built-in parser (tier 0). To see how well it does on the
papers of your field, or whether a heavier parser such as MinerU or Docling is worth installing, run
the comparison script from an Orange source checkout (installed copies do not include it):

```sh
# a folder with your PDFs; --out receives the extracted full text: keep it on this machine, never commit or share it
uv run --with pypdfium2 --with pdfminer.six python scripts/bench_pdf_parsers.py bench \
    --input ~/papers --out ~/orange-bench/out-mine
# open ~/orange-bench/out-mine/html/index.html in a browser: one row per page, one column per parser
```

Without a reference the script reports speed (s/page), memory, the share of garbage characters and of
page headers / footers, and builds the side-by-side page for you to judge by eye. If you have the LaTeX
source of a paper, lay it out as `~/papers/<name>/paper.pdf` plus `~/papers/<name>/src/*.tex`: the
source then serves as the reference, and you also get text recall and precision, reading order, and
how well equations and tables survive.

MinerU and Docling are large (about 2–3.5 GB each with their models). The script installs them in their own
environments outside the repository and leaves Orange's dependencies alone:

```sh
uv run python scripts/bench_pdf_parsers.py setup --root ~/orange-bench/env mineru docling
uv run --with pypdfium2 --with pdfminer.six python scripts/bench_pdf_parsers.py bench \
    --input ~/papers --out ~/orange-bench/out-mine --tier1-root ~/orange-bench/env --offline --no-network
```

This runs MinerU's basic tier and Docling's default pipeline. The slower variants run only when you
name them, for example `--parsers mineru-standard` (MinerU with its vision-language model, about 4 s
per page) or `--parsers docling-formula --timeout 3600` (Docling with its formula model, over a minute
per page on a laptop).

`--no-network` runs the parsers in an operating-system sandbox without network access (connections to
this computer are blocked too), which shows that they send neither your papers nor usage data
anywhere. A parser on another machine (a GPU server, for example) can be plugged in with
`--command NAME='program {pdf} {out}'`; the PDF then leaves your computer, so use it only on purpose,
and without `--no-network`. Method and our results on 10 arXiv papers: `docs/dev/PDF-PARSER-BENCH.md`.

## 14. Maintenance

```sh
orange doctor                # health check
orange server stop
orange doctor --rebuild      # rebuild the state cache from the event log (server stopped)
orange migrate --dry-run     # check the workspace format version
orange export -o ~/backup/   # zip without caches, PDFs and experiment code
orange self update           # shows how to upgrade; Orange never updates itself
```

## 15. FAQ

**`ORANGE_RUNTIME=demo` is set but demo mode is off.** The mode is decided when the server starts.
Run `orange server stop`, then run the command again in the same terminal. In `orange doctor`, the
"Server" line shows `runtime: demo`.

**No keyring on a Linux server.** Orange falls back to a passphrase-encrypted `~/.orange/secrets.enc`.
You can also set `ORANGE_SECRETS_BACKEND=file`, or pass keys as `ORANGE_SECRET_<ID>` variables
(e.g. `ORANGE_SECRET_DEEPSEEK`).

**"An exploration is already running".** A project runs one exploration at a time, and paused and
orphaned ones count. Check `orange explore status`, then `resume` or `cancel` it.

**The exploration paused.** The status panel (`orange explore status`) shows the reason. If the
budget ran out, run `orange budget raise AMOUNT --job JOB` (without `--job` when the project budget
ran out), then `orange explore resume`; a `resume` before the raise is refused. If you paused it,
just `resume`.

**Keep Orange's data elsewhere.** Set `ORANGE_HOME`. Workspaces can live in any folder, but avoid
synced folders (iCloud, Dropbox …); `orange doctor` warns about them.

**The web page says the UI is not built.** The install source had no web build (for example, a
git install). Install the release wheels, or run `scripts/build_web.sh` in your checkout and then
`sh packaging/install.sh --source . --force`.
