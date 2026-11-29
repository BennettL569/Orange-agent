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
- [14. Compute servers and experiment results](#14-compute-servers-and-experiment-results)
- [15. Writing package](#15-writing-package)
- [16. Maintenance](#16-maintenance)
- [17. FAQ](#17-faq)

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

**Time and disk space.** On a macOS arm64 machine on 2026-11-28, going from starting the installer to a
finished `orange init` took under a minute: 25–39 s with direct downloads (four runs), 53–58 s
through the mainland-China mirrors (three runs). A slow network takes longer. The installation then uses about 530 MB: about 465 MB for Orange
and its Python packages, and about 67 MB for the Python interpreter. While installing, uv also keeps a
download cache of about 440 MB. You can remove it with `~/.orange/runtime/bin/uv cache clean`; the
installed Orange keeps working. Chinese characters and spaces in your user name or folder names are fine.

### 1.1 Mirrors (mainland China)

In mainland China, one option makes the installer use mainland mirrors:

```sh
sh packaging/install.sh --mirror cn --source <dist folder or release URL>
```

`--mirror cn` switches three kinds of downloads. Each mirror was checked on 2026-11-28:

| Download | Mirror |
|---|---|
| Python packages (PyPI) | Tsinghua University TUNA: `https://pypi.tuna.tsinghua.edu.cn/simple` |
| Python interpreter | npmmirror: `https://registry.npmmirror.com/-/binary/python-build-standalone` |
| uv itself | the uv wheel from that PyPI mirror |

You can change just one of them. For example, to use Alibaba Cloud's PyPI mirror:

```sh
sh packaging/install.sh --mirror cn --pypi-mirror https://mirrors.aliyun.com/pypi/simple/
```

| Option | Variable | Effect |
|---|---|---|
| `--mirror cn` | `ORANGE_MIRROR=cn` | the mainland mirrors above |
| `--mirror none` | `ORANGE_MIRROR=none` | no mirrors, and stop using the remembered ones |
| `--pypi-mirror URL` | `ORANGE_PYPI_MIRROR` (uv's own `UV_DEFAULT_INDEX` or `UV_INDEX_URL` work too) | a PyPI mirror (its "simple" URL) |
| `--python-mirror URL` | `ORANGE_PYTHON_MIRROR` (or `UV_PYTHON_INSTALL_MIRROR`) | a mirror of the Python interpreter builds |
| `--uv-mirror URL` or `--uv-mirror pypi` | `ORANGE_UV_DOWNLOAD_URL` | where uv comes from: a mirror of its GitHub release downloads, or `pypi` (the PyPI mirror) |

Good to know:

- **The settings are remembered.** After a successful installation the installer saves the mirror
  settings in `~/.orange/runtime/install.toml`. When you run it again without any mirror option (for
  example to upgrade), it uses them again, and the upgrade command that `orange self update` prints
  includes them. `--mirror none` stops this.
- **Nothing is checked less.** The installer contains the SHA-256 of uv, and a download from any mirror
  must match it. uv checks the Python interpreter against the hashes built into it, and Orange's own files
  are checked against `SHA256SUMS`. Third-party Python packages are checked by version only
  (`constraints.txt`), not by hash: `uv tool install` ignores hashes in constraints files (tested with uv
  0.13.9 on 2026-11-28). So you trust the mirror you choose just as you trust PyPI.
- **Orange's own release files** (about 1.4 MB) still come from `--source`, which is GitHub by default. If
  GitHub is hard to reach, download the release files into a folder and install with `--source <folder>`.
- A mirror URL with a user name or password is used for this installation only. It is never written to
  a file, and the installer prints it as `***`.
- A mirror only sees which public packages you download. It gets no personal data and nothing about your
  research. Orange has no telemetry.

**Mirrors for optional components.** The optional components (local embedding models, MinerU, GROBID;
not released yet) download models from Hugging Face or ModelScope. They read `[mirrors]` in the app
settings:

```sh
orange config set --app mirrors.hf_endpoint https://hf-mirror.com
orange config set --app mirrors.model_source modelscope       # auto / huggingface / modelscope
orange config show --app mirrors
orange doctor                                                 # the "Download mirrors" row shows what is in effect and where it comes from
```

| Key | Effect |
|---|---|
| `mirrors.preset` | `cn`: start from the mainland mirrors; `none`: no preset, even if you installed with `--mirror cn` |
| `mirrors.pypi_index` | PyPI mirror for installing optional components |
| `mirrors.python_downloads` | Python interpreter mirror for optional components |
| `mirrors.hf_endpoint` | Hugging Face endpoint, e.g. the community mirror `https://hf-mirror.com` |
| `mirrors.modelscope_endpoint` | ModelScope endpoint (default `https://modelscope.cn`) |
| `mirrors.model_source` | where models come from: `auto`, `huggingface` or `modelscope` |

Keys you leave unset follow the installer's remembered settings. After `--mirror cn`, Hugging Face goes
through hf-mirror.com and models come from ModelScope first. Mirror URLs cannot contain a user name or
password, because the settings file is plain text. These settings do not change Orange's model or
literature requests.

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
| `literature_scout` | literature helpers, e.g. search keywords for the points you add (see §8) | cheap long-context model |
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

### 4.4 Your own model server (lab or cloud machine)

A model server you run yourself — vLLM, Ollama, LM Studio or SGLang on a GPU server in the lab or on
a cloud machine you rent — is added like any other provider, with its address and the flag
`--self-hosted`:

```sh
orange provider add lab --kind local --base-url http://gpu-box:8000/v1 --self-hosted
# vLLM started with --api-key? Paste that key when asked (it goes to the keyring), or later:
orange provider key lab --key-stdin
orange provider test lab
orange model set explorer lab:Qwen/Qwen3-32B          # the model name the server reports
```

- The flag says "I run this server myself". Only flagged servers count as local for a project with
  `privacy.local_models_only = true`; `orange provider list` and the web settings then show
  "Your server gpu-box" in the column that says where prompts go.
- A server on the network that you did **not** flag (for example a shared endpoint of your
  university) is not treated as local: it is somebody else's machine. Set or clear the flag later
  with `orange provider self-hosted lab` / `orange provider self-hosted lab --off` (or the button in
  Settings → Model providers; it is also offered for providers you added from the vLLM, Ollama or
  LM Studio presets with a lab address). Cloud vendor addresses cannot be flagged.
- The flag belongs to the address you flagged. If you later change the provider's `base_url`, it
  counts as a server on the network again until you mark it once more; `orange provider list` and
  the settings page say so. If a project that allows only local models refuses a model on your
  server, the message names the command that fixes it.
- Plain `http://` to a public internet address cannot be flagged: your prompts would travel
  unencrypted. Use `https`, the server's address on your VPN or lab network, or the SSH tunnel
  below. (`http://gpu-box:8000` or `http://10.x.x.x` on the lab network is fine.)
- **Recommended when the server is not exposed:** an SSH tunnel. In a terminal that stays open:

  ```sh
  ssh -N -L 8000:localhost:8000 alice@gpu-box      # add -J alice@bastion if you need a jump host
  orange provider add lab --kind local --base-url http://127.0.0.1:8000/v1
  ```

  The address is then on this computer, so it counts as local without the flag. Orange cannot see
  where a tunnel leads: only tunnel to servers you run.
- Editing `~/.orange/config.toml` by hand: write both `self_hosted = true` and
  `self_hosted_host = "gpu-box"` (the host of `base_url`); the flag alone does not count.
- Keys never travel over plain `http` to a public address; on the internet use `https` (or the
  tunnel).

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
- **How Orange looks for earlier work on a point.** It sends short keyword queries (never your sentences)
  to OpenAlex, Crossref and arXiv: several queries of 4 key terms of the title, problem, method and
  claimed delta, plus one query that accepts papers matching *any* of the 10 strongest of those
  keywords. It then follows OpenAlex's citation links of the best hits (only the papers' public ids are
  sent) and finally ranks everything on your computer against the whole card. A paper whose record
  carries no abstract cannot be compared that way: if its title contains every keyword of one of the
  queries it keeps its place, otherwise it comes after the papers with an abstract, so the novelty check
  can miss it. Agent points also use
  the explorer's own queries. For a point you added, the `literature_scout` model first suggests 2–4
  keyword queries in the field's usual vocabulary (one cheap model call; the model sees the card like
  every model Orange uses, the literature services only get the keywords); they are kept as the point's
  search queries (provenance in `evidence.md`) and reused next time. Switch this off with
  `orange config set literature.query_expansion false`; it is skipped when no model is set for
  `literature_scout`.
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

If Orange is killed in the middle of a model call (`kill -9`, a crash of the process), the provider
usually still bills that request. When the job recovers it makes the call again, and both are
recorded: the one whose answer was lost is marked as estimated, with the cost of the repeated call.
The ledger then matches the provider's bill. The extra cost comes from the crash, not from double
counting.

### 10.1 Cost report: what does one research point cost?

```sh
orange budget report                      # the whole project
orange budget report --job J0005          # one exploration or verification job
orange budget report --since 2026-11-01   # only calls on or after this date (UTC)
orange budget report --json               # every number, for scripts
```

For each research point, each verification and each stage the report shows the median (P50) and the
90th percentile (P90) of the cost, the tokens (input + output) and the literature requests, also per
service (OpenAlex, Crossref, arXiv …):

- **Point**: what was spent on the point itself: completing the card, re-checking novelty, the judges,
  reasoning verification, venue fit.
- **Point, all in**: the same plus an equal share of the exploration that produced the point (ideas
  and the cheap screening are made before a point exists).
- **Verification**: one verification of one point.
- **By stage**: one row per stage of the ledger and kind of unit, then the literature requests of
  each stage per service. The "One unit is" column says what was counted: a point in one job, a card
  of an exploration round before it became a point (the cheap screening and the judges' first scores
  happen then), or a whole job (idea generation, the domain scan). Scoring therefore has a row per
  card and, when a verification scores a point again, a separate row per point.

The first line compares the median cost of a verification with `budget.verify_cost_target` (default
5, in `budget.currency`). It is a target, not a limit: nothing stops when it is missed. Change it
with `orange config set budget.verify_cost_target 3` or in the web settings (Budget), which show the
same numbers in a compact table.

Literature requests are counted for every job and every point: each request sent to a service,
retries included. Answers from Orange's own cache cost nothing and are counted separately. Lookups
outside a job (in the chat, or `orange api test`) are not part of the report. Workspaces that ran
explorations before this version have no literature counts for those runs (the report says so).

## 11. The web board

```sh
orange web            # opens your browser with a single-use login link
orange web --no-open  # only prints the link
```

The web UI and the CLI share the same data, and SSE keeps the page up to date. Pages:

- overview and point board;
- point detail, with the **Export writing package** button (15);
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
| `budget.verify_cost_target` | target for the median cost of verifying one point, checked by `orange budget report` (10.1) |
| `venues.save_threshold` | `borderline` or `meets` |
| `literature.external_search` | `off` / `keywords_only` / `full`: what may be sent to external literature services. With `full` the novelty check also sends OpenAlex the card's title, problem and method for a semantic search |
| `literature.query_expansion` | `true` (default) / `false`: let `literature_scout` suggest search keywords for the points you add |
| `privacy.local_models_only` | `true` allows only local models in this project: this computer, or a model server you marked as your own (4.4) |
| `executors.default` | compute server for this project's experiments (`local` or a server id, see 14) |
| `models.panels.judge` | the judge panel (JSON list) |

You can also edit `orange.toml` directly; it is the authoritative project configuration. Download
mirrors (`mirrors.*`) are app settings; see [1.1 Mirrors](#11-mirrors-mainland-china).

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

## 14. Compute servers and experiment results

Orange does not run experiments by itself yet (that is planned). What it already does: it knows the
servers you compute on, checks that it can reach them, and imports the results you computed there
into the project, with their provenance, into the evidence ledger (`results/ledger.jsonl`) that
papers will cite from.

### 14.1 Connecting a compute server

```sh
orange compute add gpu-box --host gpu-box.lab.example.edu --user alice \
    --identity-file ~/.ssh/id_ed25519 --label "Lab A100"
# through a bastion:        --jump alice@bastion.example.edu
# another port:             --port 2222
# an alias from ~/.ssh/config works as --host too
orange compute test gpu-box       # connects with ssh and shows OS, Python, CPUs, memory, GPUs
orange compute list
orange compute default gpu-box    # this project's experiments use gpu-box ([executors] default)
orange compute remove gpu-box
```

- Orange never stores a password or a private key. It uses your SSH agent, your `~/.ssh/config`,
  or the key file whose **path** you give. If `ssh alice@gpu-box` asks for a password in a
  terminal, load the key into your agent first (`ssh-add ~/.ssh/id_ed25519`).
- Orange does not accept unknown host keys for you. The first time, connect once by hand
  (`ssh alice@gpu-box.lab.example.edu`), check the fingerprint, answer `yes`, then run
  `orange compute test` again. The test message shows the exact command to type.
- Common test results: "not in your list of known SSH hosts" (connect once by hand), "refused the
  login" (key or agent), "did not answer in time" (VPN, port, jump host), "could not be found"
  (spelling, VPN). If the host key *changed*, ask the server's administrator before you touch
  `~/.ssh/known_hosts`.
- With a jump host (`--jump`), the bastion is checked the same way: no prompts, the same connect
  timeout. Keys for the bastion come from your agent or `~/.ssh/config`. Connect once by hand with
  `ssh -J alice@bastion alice@gpu-box` so both host keys are known. The test then takes at most the
  connect timeout (default 10 s) per machine plus 20 s.
- The web settings page has the same list under **Compute servers** (add, test, remove).
- Servers are machine-wide (`~/.orange/config.toml`, `[compute.backends.<id>]`); the project only
  names the one it uses.

### 14.2 Importing results

Run the experiment on the server as you usually do, copy the run's folder back (`scp -r`,
`rsync -a`), then:

```sh
orange run import ~/Downloads/run-42 --title "LoRA rank sweep" --point P0007 --backend gpu-box
orange run import ~/Downloads/run-43 --experiment E0001 --label rank=16   # add to the same experiment
orange run list
orange run show R0001
orange run mark R0001 for_paper
orange run mark R0002 void --reason "test split leaked into training"
```

What the folder may contain:

| File | Content |
|---|---|
| `run.json` | provenance: `git_commit`, `git_dirty` (+ `git_dirty_sha256`), `contract_sha256`, `config_sha256`, `env_lock` (`{path, sha256}`), `data_manifest_sha256`, `seeds` (or `seed`), `hardware`, `started_at`, `ended_at`, `exit_code`, `cost`, `argv`, `labels`; other keys are kept as they are |
| `metrics.jsonl` | one JSON object per line: `{"name": "bleu", "value": 31.5, "split": "test", "seed": 7, "step": 200}` or `{"step": 200, "loss": 0.31, "acc": 0.92}` |
| `metrics.json` | final values: `{"acc": 0.93}` or `{"acc": {"value": 0.93, "split": "test"}}` |
| `stdout.log`, `stderr.log`, `cmd.sh` | logs and the command line |
| `artifacts/…` and anything else | stored under `artifacts/` |

A small helper for the end of a training script (`seed` and `started` are your own variables;
times may be ISO strings or Unix seconds):

```python
import json, platform, subprocess, sys, time

def write_run_json(seed: int, started: float, exit_code: int = 0) -> None:
    git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()
    json.dump({"git_commit": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain")),
               "seed": seed, "argv": sys.argv, "started_at": started, "ended_at": time.time(),
               "exit_code": exit_code,
               "hardware": {"hostname": platform.node(), "os": platform.platform()}},
              open("run.json", "w"))
```

- The folder is copied into `experiments/E0001-<title>/runs/R0001/`; your original is not changed.
  The metric values go to `results/ledger.jsonl`: one entry per metric (and split / seed), the
  final value from `metrics.json`, otherwise the last value logged. The ledger is only ever
  appended to by Orange; do not edit it by hand.
- If provenance fields are missing, the import still works and the run is marked **partial**;
  `orange run show` lists what is missing. Complete provenance is what makes a number reproducible.
- Your `run.json` is kept unchanged next to Orange's own record, as `run.source.json`. Two files that
  would get the same name (`x.txt` and `artifacts/x.txt`) are both kept: the second goes to
  `artifacts/_renamed/`, and the import says so.
- A value in `metrics.jsonl` / `metrics.json` without its own `seed` gets the run's seed when
  `run.json` has exactly one (`"seed": 3`).
- The same files are imported only once. If you import a folder again (for example because the
  command was interrupted while copying a large folder, or you copied the folder twice), Orange
  says which run already holds them; `--allow-duplicate` imports a second copy anyway. The files of
  a void run may be imported again.
- Import a run only after it has finished: if a file changes while Orange copies it (a log that is
  still being written), nothing is imported and Orange asks you to try again later.
- `for_paper` marks the runs a paper should use. `void` needs a reason and cannot be undone: a void
  run can never be cited. If it was valid after all, import it again as a new run.
- Safety: Orange refuses a folder with a link that points outside it, skips `.git` folders, and
  limits size (10 000 files, 4 GB). Unreadable files stop the import with their name; a full disk
  stops it cleanly. Artifacts (checkpoints and other large files) are kept out of the project's git
  history; `run.json` records the size and SHA-256 of every file.
- The web shows the runs of a research point on its page (read-only).

## 15. Writing package

Orange does not write papers yet (that is planned). When a research point is ready to be written up,
export a **writing package**: a folder, or one zip, with everything a paper needs from Orange and
nothing it must not contain. You, a co-author or a writing tool start from it; the writing step that
comes later will read the same package.

```sh
orange paper pack P0007                              # → papers/packs/writing-pack-P0007-<time>/
orange paper pack P0007 P0012 --venue venue/iclr     # several points, and a target of your choice
orange paper pack P0007 --zip --out ~/Desktop        # one zip, into an existing folder
```

Without `--venue` the package uses the primary target the points share, else the project's primary
target. Inside:

| File | Content |
|---|---|
| `README.md` | what is inside and how to use it, and honest notes: which claims are verified, which are inconclusive or not verified, the open questions and the warnings. Written in the agent language (`locale.agent_language`) |
| `manifest.json` | format version, Orange version, creation time, the points and the revisions they were taken at, what was left out and why, the SHA-256 of every file |
| `outline.md` | an outline for the paper type (empirical, or theoretical when nothing is experimental), following the built-in paper-drafting skill; open items stay as visible TODOs |
| `points/P0007/card.md`, `card.json` | the card: problem, hypothesis, method, datasets, claimed contribution, scores with the judges' reasons, conclusion, venue verdicts and gaps, critique, verification reviews, open questions |
| `references/references.bib`, `references.json` | only verified entries of the project library that are not known to be retracted, each with its verification record. Entries whose retraction status nobody could tell (for example preprints without a DOI) or that carry an expression of concern are included but listed in the README's warnings, in `manifest.json` and on the cards: check them before citing |
| `references/excluded.json` | works that must not be cited: retracted, not verified, or not in the library yet |
| `evidence/` | the runs linked to the points (14.2): their `run.json` and their entries of the evidence ledger. Void runs are left out |
| `venue/requirements.md`, `profile.json` | the target's scope, length or page limit, review criteria, evidence bar and AI-use policy |

- A point that does not exist is refused. A point that has not passed verification is still packed,
  with a warning; the README tells the writer to present its claims as open hypotheses.
- Third-party PDFs and extracted full texts are never part of a package, and neither are run
  artifacts or logs. Local file paths you gave with a point (for example a PDF in your Downloads
  folder) are left out of `card.json`; DOIs and arXiv ids stay. A run's `run.json` is copied only when
  it is a real file inside the workspace and a valid run record, never through a link; otherwise it is
  left out with a warning and the run's ledger entries are still included.
- Orange never overwrites anything: an existing destination is refused. `papers/packs/` stays out of
  the project's git history, because a package can always be exported again. Exporting twice from
  the same state gives identical files; only `created_at` in `manifest.json` changes. One exception:
  once part of the target's profile passes its expiry date, a later export says so in `README.md`
  and `venue/requirements.md` and lists the fields in `manifest.json` (`venue.outdated`). The folder
  or zip name contains the export time.
- `--out` is an absolute path (`~` works) on the computer where Orange runs; an existing folder
  receives the package inside it. Orange's own folders (`.orange`, `.orange-cache`, `.git`) are refused.
- In the web UI, the point page has an **Export writing package** button (a zip with a download
  link). To pack several points, open **Research points**, switch to **List**, tick the points and
  export them together (at most 20).

## 16. Maintenance

```sh
orange doctor                # health check
orange server stop
orange doctor --rebuild      # rebuild the state cache from the event log (server stopped)
orange migrate --dry-run     # check the workspace format version
orange export -o ~/backup/   # zip without caches, PDFs and experiment code
orange self update           # prints the upgrade command, with the installer's remembered mirrors; Orange never updates itself
```

## 17. FAQ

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
