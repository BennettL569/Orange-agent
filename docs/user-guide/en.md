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
- [13. Knowledge base, briefing and skills](#13-knowledge-base-briefing-and-skills)
- [14. Compute servers and experiment results](#14-compute-servers-and-experiment-results)
- [15. Writing package](#15-writing-package)
- [16. Maintenance](#16-maintenance)
- [17. FAQ](#17-faq)

## 1. Install and check

Installation options are in the [README](../../README.en.md#install). The usual ones are:

```sh
sh packaging/install.sh                       # the published release (with the web UI)
sh packaging/install.sh --source dist         # or the release files you built with scripts/build_release.sh
sh packaging/install.sh --source .            # or this source checkout (run it in the checkout)
```

**No release yet.** Until a release is published, the first command stops with "could not be
downloaded" and names the alternatives: install from a source checkout (`--source <checkout>`; the web UI
is included only after `scripts/build_web.sh`) or from release files you were given (`--source <folder>`).
You can also install from git, without a GitHub login
(`--source git+https://github.com/BennettL569/Orange-agent`). Details:
[packaging/README.md §1.2](../../packaging/README.md#12-installing-without-a-published-release).

Where Orange goes: everything is installed below `~/.orange/runtime/`. Orange's own environment is
`~/.orange/runtime/env`, its Python interpreter `~/.orange/runtime/python`, and the `orange` command is a
link in `~/.local/bin` (if that folder is not on your `PATH`, the installer prints the line to add).
Nothing else on your system is changed. An existing installation is left alone unless you add `--force`;
to update, use `orange self update` (16.5).

**Uninstall:** delete `~/.orange/runtime` and `~/.local/bin/orange`. The rest of `~/.orange` holds your
settings, the workspace registry and backups; your workspaces are wherever you created them.

Then check the installation:

```sh
orange --version          # orange 0.1.0
orange doctor             # installation, workspace and local server
```

`orange doctor` marks each check with ✓ / ! / ✗. It covers the Orange home, app settings, the
server connection, the keyring, the web UI files, telemetry being off, the search index,
interrupted jobs and the TeX engine for paper builds (15.1). The first time, it also starts the local server ("Starting the Orange server…").

The interface language follows the project. To change it for one command, use
`orange --lang zh-CN doctor`; for a whole session, set `ORANGE_LOCALE=zh-CN`.

**Time and disk space.** On a macOS arm64 machine on 2026-11-28, going from starting the installer to a
finished `orange init` took under a minute: 25–39 s with direct downloads (four runs), 53–58 s
through the mainland-China mirrors (three runs); with the current installer 26 s (2026-12-04). A slow
network takes longer. The installation then uses about 540 MB: about 470 MB for Orange and its Python
packages, and about 67 MB for the Python interpreter. While installing, uv also keeps a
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
  example to upgrade), it uses them again, and `orange self update` passes them to the new version's
  installer. `--mirror none` stops this.
- **Nothing is checked less.** The installer contains the SHA-256 of uv, and a download from any mirror
  must match it. uv checks the Python interpreter against the hashes built into it, and Orange's own files
  are checked against `SHA256SUMS`. Every third-party Python package is checked against the SHA-256
  recorded in Orange's lock file (`requirements.txt` of the release, installed with `uv pip sync
  --require-hashes`), so a mirror cannot hand you a different file: it only decides where the identical
  files come from.
- **Orange's own release files** (about 3 MB) still come from `--source`, which is GitHub by default. If
  GitHub is hard to reach, download the release files into a folder and install with `--source <folder>`.
- A mirror URL with a user name or password is used for this installation only. It is never written to
  a file, and the installer prints it as `***`.
- A mirror only sees which public packages you download. It gets no personal data and nothing about your
  research. Orange has no telemetry.

**Mirrors for optional components.** The optional components (§1.2: local embedding and reranking
models, MinerU, GROBID, TeX Live) download Python packages from PyPI and models from Hugging Face or
ModelScope. They read `[mirrors]` in the app settings:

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

### 1.2 Optional components

Some parts of Orange are large and only useful to some users, so they are not part of the installation.
You install them when you want them, one by one:

| Component | What it adds | Download (approx.) |
|---|---|---|
| `qwen3-embedding` | a local embedding model (Qwen3-Embedding-0.6B) for the `embedder` role: text vectors computed on this computer | 2.3 GB |
| `qwen3-reranker` | a local reranking model (Qwen3-Reranker-0.6B) for the `reranker` role | 2.3 GB |
| `mineru` | MinerU, a PDF parser with layout analysis (reading order, formulas, tables, scanned pages) for the knowledge base | 2.1 GB |
| `grobid` | GROBID in Docker: titles for knowledge-base PDFs that have none of their own (authors and references: not used yet) | 0.5 GB |
| `texlive` | the TeX Live Docker image, for paper builds when TeX is not installed | 2.6 GB |

```sh
orange component list                           # what is available and what is installed
orange component install qwen3-embedding        # shows the sources, licence, size and path, then asks
orange component install mineru --accept-license
orange component status mineru                  # details, the last error and the end of the install log
orange component status mineru --check          # run its self-test
orange component remove mineru
```

`install` shows its progress until it is done (`--no-follow` returns at once; `orange component status`
shows the progress later). Ctrl-C cancels the installation. A cancelled or failed component counts as
not installed; the next attempt starts over but keeps the model files that were already downloaded and
checked, so it does not download them again.

Good to know:

- **What goes over the network.** Only the installation downloads, from the sources it shows (PyPI or
  your PyPI mirror, Hugging Face / ModelScope or their mirrors from §1.1, Docker Hub). Every package is
  checked against a hash pinned in Orange. For the Qwen models only the pinned files are downloaded, and
  each must match its pinned SHA-256 (a changed or extra file stops the installation), so a mirror cannot
  change them. Afterwards the local models and MinerU run **offline**: their processes get no proxy and no
  API keys, run in a no-network sandbox where the system offers one (macOS, most Linux systems), and have
  their telemetry switched off. GROBID runs in Docker on this computer, reachable from this computer only,
  with its online lookups (Crossref) switched off; Docker does not cut the container itself off the
  network. Paper builds run the TeX Live image without any network access.
- **Where they go.** Each component gets its own folder under `~/.orange/runtime/components/<id>/`, with
  its own Python environment, models, caches and logs (`logs/install.log`). Removing it frees all of it.
  Docker components (`grobid`, `texlive`) are Docker images instead; they need Docker Desktop or the
  Docker engine running.
- **Platforms.** The local models and MinerU are available on macOS (Apple silicon) and Linux (x86_64).
  On Linux the download is larger (torch's CUDA libraries). `[components] device = "cpu"` keeps them all
  (MinerU included) off the GPU, for example when MinerU runs out of GPU memory.
- **MinerU's licence.** MinerU uses the "MinerU Open Source License" (Apache-2.0 with additional terms).
  Read it (`orange component status mineru` shows the link) and accept it with `--accept-license`, or
  answer the question `install` asks.
- **What changes once installed:**
  - `mineru`: the knowledge base reads PDFs with MinerU instead of the built-in reader. Hidden text is
    still left out (§13): MinerU cannot tell visible from hidden text, so the built-in reader checks
    every PDF first, and on pages with hidden text (and the pages next to them) its text is used
    instead of MinerU's. The next index update reads your existing PDFs again, which takes a while for many PDFs (about 1.6 s per page on an
    Apple M4). If MinerU cannot read a file, the built-in reader takes over for that file, and MinerU tries
    it again only when the file changes or MinerU is installed again. If MinerU itself does not work
    (it cannot start, or crashes on several files in a row), Orange uses the built-in reader for the moment
    and tries MinerU again about ten minutes later; PDFs MinerU already read keep their MinerU text (also
    while MinerU is being installed again). To keep the built-in reader:
    `orange config set --app components.pdf_parser pypdf`.
  - `grobid`: PDFs that the knowledge base reads from then on (new or changed files) get GROBID's title
    when the PDF itself has no usable title (none, or a placeholder such as “Microsoft Word -
    draft.docx”). `components.pdf_metadata off` switches it off.
  - `qwen3-embedding` / `qwen3-reranker`: the models `local:qwen3-embedding-0.6b` and
    `local:qwen3-reranker-0.6b` appear in `orange model list` and can be routed to the `embedder` and
    `reranker` roles: the knowledge base then searches by meaning and reranks its results on this
    computer (§4.5).
  - `texlive`: paper builds can use TeX Live in Docker (§15.1).
- `orange doctor` has an **Optional components** row: which are installed, and which need attention (a
  failed installation, or an installed version that Orange would now install differently: install it
  again to update).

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
orange point add "Cross-lingual retrieval distillation improves RAG recall for low-resource languages" \
  --paper arXiv:1706.03762 --dataset MIRACL
# Orange looks up the paper, drafts the card (problem, hypothesis, method, validation plan …),
# shows it and asks "Confirm this draft?"; answer y, or run `orange point confirm P0011` later
orange inbox                      # if information is missing, Orange asks about this point
orange answer Q0002 --option 1    # choose option 1, or answer in your own words (the draft is redone)
orange point confirm P0011        # confirm the draft: it is then verified and scored
orange point show P0011
```

You can also import several ideas at once from your notes: `orange point import ideas.md`
(section 8.2).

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
- Data policy: the table has a **Training use** column (whether the vendor may train on your prompts,
  whether training applies only on the free tier, whether a checked policy leaves API training unstated,
  or "Runs locally" for a local runtime). `orange provider list --policy` adds one line per provider
  with the retention statement and the source it was checked against (and its date). A local runtime
  shows the "runs on your own machine" statement instead; a provider that no longer points at this
  computer shows no policy. The web Settings → Model providers shows the same notes under the built-in
  vendors; they are the vendors' own statements about their official API, are for information only, do
  not limit which providers you can use, and do not apply to relays.
- Rate limits: all calls to one provider share one limit, across every project and job the server
  runs, the web chat included. By default at most 8 calls run at the same time; a call that finds
  no free slot waits (the wait counts against its timeout). If a provider answers with HTTP 429
  (too many requests), lower the limit or add a per-minute cap:

  ```sh
  orange config set --app providers.deepseek.max_concurrent 4
  orange config set --app providers.deepseek.requests_per_minute 60
  ```

  The next call uses the new values; no restart is needed. A local model server is often best with
  `max_concurrent 1` or `2`.

#### Third-party relays

The web page is the easiest way: open Settings → Model providers, choose **Add relay**, and enter a name,
the API URL, the key and a price multiplier. You can add as many as you need. **Models & prices** lists the
models, takes prices and tests a model. The commands below do the same.

Give each relay a distinct provider ID and enter its own API key. Replace the example addresses
with the API bases from the relay. New IDs with a base URL default to the OpenAI-compatible API.
Use the second command for an Anthropic-compatible relay.

```sh
orange provider add relay-a --base-url https://a.example/v1 --price-multiplier 0.14 --key-stdin
orange provider add relay-b --kind anthropic-compatible --base-url https://b.example --key-stdin
orange provider test relay-a
orange provider models relay-a --refresh
orange provider models relay-b --refresh
orange provider test relay-a --model gpt-5.5
```

The connection test saves the model list. If it suggests adding `/v1`, run
`orange provider edit relay-a --base-url https://a.example/v1` and test again.
Omit `--refresh` to read the saved list. The `--model` test makes one short structured request
outside the project budget. The relay may charge for it. The test tells you when a relay does not
report token counts. Orange then estimates the cost from the text. It cannot count hidden reasoning,
so the bill can be higher.

Check prices against your bill. If the relay charges 1 CNY per listed USD, the multiplier is
about 0.14 at 7.2 CNY/USD. An exact price overrides the multiplier. For example, to charge
2 CNY for input, 8 CNY for output and 0.5 CNY for cached input per million tokens, use
`orange provider price relay-a foo-1 --input 2 --output 8 --cache-read 0.5 --currency CNY`.
The `--cache-read` rate (and the optional **Cached input** field in the web form) uses the same unit
and currency and cannot exceed the input price; without a cached input price, cached input tokens are
counted at the full input price. Run `orange provider price relay-a foo-1` without price flags to view
the stored price and its currency. Updating only `--input` and `--output` keeps any stored cache
prices; when you change the currency,
give `--cache-read` in the new one as well. Use 0 for free rates, and `orange provider price relay-a foo-1 --clear` to remove the whole
custom price entry (including cache prices).

Use the exact IDs each relay lists. For example, if both lists offer the models below, you can
mix them on one judge panel. `orange provider remove relay-b` shows affected roles before you confirm.

```sh
orange model panel judge relay-a:gpt-5.5 relay-b:claude-opus-5-5 relay-a:kimi-k3
```

**Privacy and model identity.** The relay can read everything sent to it and may substitute another
model. Orange cannot verify which model answered, even after a successful test.

### 4.2 Route roles to models

```sh
orange model list --provider deepseek     # model ids (models.dev catalog snapshot)
orange model set --app orchestrator        dashscope:deepseek-v4.1-flash
orange model set --app direction_clarifier dashscope:deepseek-v4.1-flash
orange model set --app explorer            deepseek:deepseek-flash
orange model set --app literature_scout    dashscope:qwen-plus
orange model set --app novelty_critic      moonshot:kimi-k3
orange model set --app venue_assessor      dashscope:qwen-max
```

The same model can have different ids at different providers: DeepSeek V4.1 Flash is `deepseek-v4.1-flash` at
DashScope and `deepseek-flash` at DeepSeek's own API. Use the ids that `orange model list --provider <id>` shows.

| Role | What it does | Suggestion |
|---|---|---|
| `orchestrator` | the main agent of the web chat page | strong reasoning model |
| `direction_clarifier` | the checklist and the domain-scan synthesis | strong reasoning model |
| `explorer` | writes idea cards (three perspectives in parallel) | mid-range, cheap model |
| `literature_scout` | literature helpers, e.g. search keywords for the points you add (see §8) | cheap long-context model |
| `novelty_critic` | judges novelty against the retrieved works | preferably another family than the explorer |
| `judge` | panel scoring and reasoning verification | **at least 3 models from at least 2 families** (below) |
| `venue_assessor` | assesses points against target venue profiles | strong reasoning model |
| `review_panel` | the panel of the self-check, off by default (15.3) | **at least 2 models from at least 2 families** |
| `area_chair` | merges the panel's items (15.3) | strong reasoning model |
| `outliner` | the paper's outline and claim list (15.2) | strong reasoning model |
| `section_writer` | writes one section at a time (15.2) | strong writing model |
| `latex_fixer` | fixes compile errors in section files (15.2) | coding model |

Routing has three levels: task > project (`orange model set` without `--app`, written to
`orange.toml`) > app (`--app`, written to `~/.orange/config.toml`).

Each role can have an ordered list of **fallback models**, tried when the main model is unavailable:

```sh
orange model fallbacks explorer dashscope:deepseek-v4.1-flash moonshot:kimi-k3   # project scope
orange model fallbacks explorer --app dashscope:deepseek-v4.1-flash              # app default
orange model fallbacks explorer --clear                                     # remove them
```

In the web Settings → Model routing, each role's **Fallbacks** column has an **Edit fallbacks** button:
add, reorder and remove models, then **Save** (or **Clear**). A fallback equal to the main model is
skipped. At project scope, clearing the fallbacks makes the app's apply. The judge panel and the review
panel have no fallbacks (the members are the panel; a member that does not answer has failed).

The task level is for one job only. Every command that starts a job takes `--model ROLE=PROVIDER:MODEL`
(short `-m`, repeatable): `orange explore start`, `orange point verify`, `orange direction scan`,
`orange paper write` and `orange paper review`. A panel (`judge`, `review_panel`) takes its models separated by commas:

```sh
orange explore start --hours 4 -m explorer=moonshot:kimi-k3 \
  -m judge=dashscope:deepseek-v4.1-flash,moonshot:kimi-k3,dashscope:qwen-max
orange paper review 1 -m reviewer=moonshot:kimi-k3
```

A sub-role such as `explorer.gap` falls back to its base role, as in the routing. The job is
refused before it starts (nothing is spent) if a role is unknown, the judge panel has fewer than 3
models or only one family, a reviewer shares the writer's model family, or the project allows only
local models and the override selects a remote one. The fallbacks stay as configured. On the web
board, expand "Models for this job" when starting an exploration, a writing job or a paper self-check.
Enter one `role = provider:model` line per role. The cost ledger records the model of every call
(`orange budget --by model`).

When `orange point verify` finds an exploration running, that exploration verifies the points with
its own models; `--model` is then not used, and the command says so.

The provider id `local` is reserved for Orange's own local models (`local:qwen3-embedding-0.6b`,
`local:qwen3-reranker-0.6b`: §1.2 and §4.5). If you added a provider of your own as `local` earlier (for
example an Ollama server), `orange doctor` warns about it; add it again under another id and point your
routes to that id.

### 4.3 The judge panel

The panel scores idea cards and verifies reasoning. It needs at least 3 members from at least 2
model families, so that no vendor's models grade their own output:

```sh
orange model panel judge dashscope:deepseek-v4.1-flash moonshot:kimi-k3 dashscope:qwen-max
orange model panel --app dashscope:deepseek-v4.1-flash moonshot:kimi-k3 dashscope:qwen-max   # NAME defaults to judge
orange model panel judge --clear                          # remove the panel at this scope
orange model routing
```

The judge is a panel, not a single model: `orange model set judge …` is refused. In the web
Settings → Model routing, the judge row has a **panel editor**: add models (duplicates are ignored),
remove them, and watch the live check ("N models from F families — needs at least 3 models from at
least 2 families"); **Save panel** stores the list, **Clear** removes it (at project scope the app
panel then applies). An old single-model value for the judge is shown as ignored, with a **Remove**
button. You can also set the panel in the config file directly:

```sh
orange config set --app models.panels.judge '["dashscope:deepseek-v4.1-flash", "moonshot:kimi-k3", "dashscope:qwen-max"]'
```

`orange model routing` lists the model each role actually uses and where the setting comes from.
The judge row shows the first member, with the others in the "Fallbacks" column. An invalid setup
(too few members or families, a wrong model id) is reported here, and both the CLI and the web show
the routing notes (for example an alias that has no exact snapshot) under each role.

The self-check's **review panel** is configured the same way; it needs at least 2 models from at least
2 families, plus one area chair model (15.3). Nothing uses it until you turn the panel on.

```sh
orange model panel review_panel moonshot:kimi-k3 dashscope:qwen-max
orange model set area_chair dashscope:deepseek-v4.1-flash
```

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

### 4.5 Knowledge-base search: embedding and reranking models

Without these two models the knowledge base (13) finds passages by their words (keyword search), and
nothing leaves your computer. An **embedding model** adds search by meaning; a **reranking model**
reorders the best results. Both are optional, and a small local model is enough:

```sh
ollama pull bge-m3                                     # Ollama on this computer
orange provider add ollama --preset ollama              # once (4.1)
orange model set --app embedder ollama:bge-m3
# a reranker behind a /rerank API (vLLM, Jina, Xinference, LocalAI), here a second vLLM on port 8001
orange provider add rerank --kind local --base-url http://127.0.0.1:8001/v1
orange model set --app reranker rerank:BAAI/bge-reranker-v2-m3
orange kb status                                       # shows whether both are in use
```

Or use Orange's own local models, which need no model server (optional components, §1.2):

```sh
orange component install qwen3-embedding
orange component install qwen3-reranker
orange model set --app embedder local:qwen3-embedding-0.6b
orange model set --app reranker local:qwen3-reranker-0.6b
```

They run on this computer, offline. Their vector size is known (1024), so nothing is asked;
`orange config set kb.embedding_dimensions 256` shortens the vectors (32 to 1024). While the component
is not installed, `orange kb status` says so and search uses keywords; once it is installed, the
knowledge base starts using it within a few seconds (and re-indexes, as for any new embedding model).

- Orange asks the embedding model once for the size of its vectors and remembers it. To set it
  yourself: `orange config set kb.embedding_dimensions 1024`. Models that can shorten their vectors
  (such as `text-embedding-3-*` or Qwen3-Embedding) are asked for that size with
  `orange config set kb.request_dimensions true`. If an unknown price or an exhausted budget prevents
  the probe, `orange kb status` says which; `orange kb refresh` retries it and shows the error.
- Changing the embedding model rebuilds the index in the background; until that is done, search
  uses keywords.
- If the embedding model stops answering (offline, out of credit, too many requests), new and changed
  files are still indexed and found by their words at once. Every successful batch is kept, and later
  retries embed only the passages still missing a vector, without reading the files again: Orange tries
  after 30 seconds, then waits twice as long after each failure, up to an hour (five minutes when only a
  price or budget is missing). A failed manual refresh
  leaves the automatic retry in place. Chat attachments recover after a later search, without making
  that search wait. `orange kb status` shows how many files are waiting and when the next try is;
  `orange kb refresh` tries now.
- Only embedding models can be set for `embedder`, only reranking models for `reranker`, and neither
  for a chat role: Orange refuses a model its catalog knows as another kind (a name it does not know,
  as on your own server, is accepted). The web settings list only the models that fit each role; for
  a model of your own server, such as `ollama:bge-m3`, choose **Other model…** and type its name.
- In demo mode (`ORANGE_RUNTIME=demo`) the knowledge base uses neither model (Orange's own local ones
  included) and sends nothing.
- **Privacy:** a cloud embedding model receives the text of every knowledge file and every search,
  and, whenever a point is verified or assessed against a venue, the point's title, problem, hypothesis,
  method and claimed increment (the scope similarity in section 5); a cloud reranker receives the
  passages it orders. A project with `privacy.local_models_only = true` does not
  use cloud ones (`orange kb status` says so) and searches by keywords instead. Anthropic and Gemini
  offer no reranking API.

## 5. Literature APIs and target venues

```sh
orange api list                          # every literature service: on/off, today's requests, status
orange api add openalex --kind openalex --mailto you@example.com
orange api add crossref --kind crossref --mailto you@example.com
orange api test openalex                 # one small request (it counts as a request of the day)
orange api disable europepmc             # switch a service off on this computer (enable: back on)
```

With `--mailto`, OpenAlex and Crossref serve your requests from their polite pool, which is more
reliable. Your e-mail goes only to OpenAlex, Crossref and Unpaywall (which requires it), never to the
other services. One address is enough: Unpaywall uses the e-mail of your Crossref or OpenAlex entry when
it has none of its own (Settings shows "Uses …" next to it).

**Which services Orange asks.** A new project searches OpenAlex, Crossref, arXiv, dblp, OpenReview and
Europe PMC (which covers PubMed), in that order: `literature.sources`, or Settings → Literature sources.
A project created with an earlier version keeps its list; add the new sources with
`orange config set literature.sources '["openalex", "crossref", "arxiv", "dblp", "openreview", "europepmc"]'`.
Besides the search sources Orange uses helpers that only receive identifiers: doi.org (which agency
registered a DOI), DataCite (data and software DOIs, such as Zenodo's), OpenCitations (the citation graph
when OpenAlex is switched off or out of credits) and Unpaywall (a legal open-access PDF link when the
agent looks a paper up, only with your e-mail). `literature.external_search` applies to all of them: with
the default `keywords_only` only keywords and identifiers leave your computer; with `off` Orange answers
from its cache only. PubMed ids (`pmid:…`) are looked up at Europe PMC: in a project whose sources do not
include `europepmc`, Orange says it cannot check them (add `europepmc` to the sources) rather than
calling them unknown.

**Semantic Scholar** is used only when you turn it on twice, because its API terms allow
non-commercial use only: switch it on for this computer, then add it to the project's sources.

```sh
orange api add semantic_scholar --kind semantic_scholar --key-stdin    # optional: a key, if you have one
orange api enable semantic_scholar
orange config set literature.sources '["openalex", "crossref", "arxiv", "dblp", "openreview", "europepmc", "semantic_scholar"]'
```

Without a key it shares a public pool with every other user and often answers "too many requests".
In Settings → Literature and other APIs, services with an optional key show "No key (optional)" until
you save a key (then "API key stored"); if Semantic Scholar is switched on there but missing from this
project's `literature.sources`, the row notes that it will not be used yet.
`orange api enable semantic_scholar` also switches on an entry you saved under another name (for
example `orange api add s2 --kind semantic_scholar --key-stdin`); the confirmation names that entry.

**Rate limits and today's usage.** Orange spaces requests by kind and caches answers for 7 or 30 days,
depending on the service. If the service asks for a wait longer than a minute, Orange reports that
kind of request as rate limited without sending it. Consecutive HTTP 429 responses pause that kind of
request for 2 minutes, doubling up to 15 minutes. For example, OpenAlex ID lookups can continue while
keyword searches are paused. A successful request already in flight ends the pause early.

`orange api list` and Settings → Literature and other APIs show for every service whether it
is on, today's requests (OpenAlex: the credits used and left) and its status (Settings also shows
Orange's pacing and how many requests the service says are left in its current window, until that
window ends): **OK**, **Not used today**, **Waiting N s** (the service asked Orange to slow
down), **Rate limited**, **Used up today** (OpenAlex credits; they reset at 00:00 UTC), **Key
rejected**, **Blocked** (a block or bot check), **Not answering** (also while Orange waits before
retrying after a failed request), **Off**. The counts are kept per day
in `~/.orange/cache/literature_usage.json`.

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

**Venue assessment in two steps.** Verification checks a point against your targets quickly (the
`venue_assessor` models). A venue you gave with `orange point add --venue` is checked too, first, and its
verdict is shown with the others, but only your targets decide whether the point is kept (the save rule
above; without targets a good point is kept as before). The careful check, the **fine assessment**, has
the whole judge panel review the point as simulated reviewers of one venue. It runs by itself after you
select a point, against the primary venue you confirmed when Orange has a profile of that venue itself
(`venue/…`; a tier such as `tier/ccf-b-ai-ml-conf` was already checked during verification and gets no
automatic fine assessment, and a point scored under an older rubric must be re-scored first). Switch it off
with `orange config set venues.assess_on_select false`. You can also ask for it whenever you like, for any
venue or tier:

```sh
orange point assess P0007 --venue jcp                # one point, one venue
orange point assess 7,8 --venue neurips --venue iclr --budget 2
orange point assess P0007                            # its primary venue, its own venue, then your targets
```

It shows the plan and asks first (`--yes` skips the question); each venue costs one scope check plus one
simulated review per judge, charged to the point's budget. The verdicts appear in `orange point show`,
`venue-fit.md` and the web's venue matrix; nothing else about the point changes.

**Scope similarity.** When an embedding model is set up (4.5), the scope check also compares the point with
up to 50 papers the venue published in the last three years (OpenAlex): 1 means "as close as the venue's own
papers are to each other", 0 unrelated. For this the point's text (title, problem, hypothesis, method,
claimed increment) and those papers' abstracts are sent to your embedding model, so a cloud embedding model
receives your unpublished idea (a project with `privacy.local_models_only = true` does not use one). The
judgment record names how many papers, which years and which embedding model. Without an embedding model,
nothing is compared and nothing is sent.

**Profiles of specific venues.** `orange venue show venue/jcp` lists, when the profile has them, the venue's
topics of the last three years with their shares and five typical papers (from OpenAlex). Maintainers draft
and refresh profiles with `orange-venue-builder` (see `docs/dev/VENUES.md` §7); every value it finds carries
its source and must be checked by a person before it is merged. Your own profiles are described in 5.2.

### 5.1 Evaluation basis and ranking lists

Your institution probably judges papers by one or two systems (CCF, JCR, the CAS ranking, SJR, a
university list …). Make them the **evaluation basis** of the project: their ranks are listed first
and shown to the simulated reviewers, and tiers are only ever compared within one system.

```sh
orange config set venues.systems '["ccf", "jcr"]'     # or Settings → Target venues → Evaluation basis
```

Orange ships tier profiles but not the licensed lists. **Import** the lists you have access to (a
JCR, CAS, SJR or Scopus export, or your university's own list) as CSV:

```sh
orange venue import jcr2025.csv --system jcr --edition "JCR 2025"
orange venue import school-list.csv                   # columns name, issn, system, tier, edition
orange venue import scimagojr2024.csv --system sjr --edition "SJR 2024"   # the scimagojr.com export as is
orange venue import cssci.csv --system cssci --edition 2025 --tier core   # a list without a tier column
orange venue data                                     # the lists on this computer
orange venue data remove jcr-jcr-2025
orange venue rank 0021-9991                           # look a venue up by ISSN, name or short name (offline)
```

Recognised columns: `name`, `issn`, `eissn`, `abbr`, `system`, `tier`, `edition`, `source` (Chinese
headers, the JCR export and the SCImago export too: its `SJR Best Quartile` is the tier, never the
overall `Rank`); UTF-8 or GBK. A file without an edition column needs `--edition`. Membership lists
(SCI, Scopus, EI, 北大核心) need no tier column; for a CSSCI or CSCD list without one, say the level
of every row with `--tier core` or `--tier extended`. JCR editions are often labelled by data year
(the release of June 2026 holds 2025 data): Orange warns you so that you name the edition the way
your institution does. The lists stay in `~/.orange/venues/imports`; licensed lists are for your own
use and Orange never uploads or shares them. In the web board the same is in **Settings → Ranking
lists** (upload with an optional tier, remove). If you remove the last list of a custom system that
is in your evaluation basis, Settings keeps it ticked with a "no list" badge until you untick it.

**Open lists** are downloaded only when you ask for it, and each command names the hosts it
contacts. Nothing about your project is sent.

```sh
orange venue download ccf      # official CCF list (www.ccf.org.cn), ISSNs from api.openalex.org, ccfddl.com
orange venue download ccf --file ~/Downloads/ccf.pdf  # the official list from a PDF you saved from the CCF site (read on this computer)
orange venue download doaj     # DOAJ journal list (doaj.org and its file store doaj-live-journal-csv.s3.amazonaws.com, about 25 MB; CC BY-SA 4.0)
orange init my-project --download-ccf                 # the same CCF download, as an init step
orange venue facts "Journal of Computational Physics" # OpenAlex facts (CC0): publisher, OA, APC, h-index
```

A download contacts only the hosts it names: a redirect to any other host is refused. The CCF download
asks OpenAlex only when OpenAlex is enabled (Settings → APIs, and the project's literature sources),
and your contact e-mail goes only to OpenAlex's polite pool, never to the other hosts.

The CCF download reads the official PDF (its SHA-256 is checked against the tested version) and
reports how many entries matched the open data, which tiers differ and which entries the official
list does not confirm. When the CCF publishes a new edition, the list is stored under that edition
(e.g. `8th-2027`) with a note. A project whose `literature.external_search` is `off`, and demo mode,
refuse downloads; `venue facts` then answers from the cache only. Data from these sources is shown
with every attribution it needs (a CCF list: the official list and ccf-deadlines MIT; DOAJ CC BY-SA
4.0; OpenAlex CC0).

The CCF site often refuses automatic downloads. Orange then says plainly that the official list was
**not** used and saves the open data instead, which may differ from the official tiers. To use the
official list: 1. open the CCF page (https://www.ccf.org.cn/Academic_Evaluation/By_category/) in your
browser and save the PDF of the list; 2. load it with `orange venue download ccf --file PDF`, or in
**Settings → Ranking lists** with **Use a PDF I downloaded**. The PDF is read on this computer;
www.ccf.org.cn is never contacted, and the file option works without network for the list itself
(then without new ISSNs from OpenAlex). A file that is not the CCF list is refused, and an official
list already saved is never overwritten by a failed download. The official list also replaces
matching entries of a CSV you imported for the same CCF edition (their ISSN and short name are kept);
entries it does not contain stay, marked unconfirmed. Loading the same PDF again keeps the ISSNs
already stored, even without network.

**Marks on venues and verdicts.** Profile data has expiry dates (acceptance rates, review criteria,
AI-use policy …). `orange venue list`/`show`, `orange point show` and the web board mark it, and
`orange doctor` counts the profiles with outdated data:

- `⚠` data may be outdated (the expired fields are named);
- `≈` low-confidence estimate: the target has no public review data to calibrate against (non-CS
  and Chinese-language venues), so the verdict is an estimate;

Built-in profiles are checked against their SHA-256 (`content/kb-venues/SHA256SUMS.json`) when they
load: a modified file is not used, and `orange doctor` names it (reinstall Orange; your own profiles
belong in `~/.orange/venues/` or the project, see 5.2).

Every venue verdict keeps a **judgment record**: the scope check, each simulated reviewer's verdict
with strengths, weaknesses and what is missing, why a level was capped, the weighted composite (a
score, never a probability), the ranks the reviewers saw and the evaluation basis. It is in
`venue-fit.md`, `orange point show --json` and the venue-fit matrix of the web board.

### 5.2 Your own venue profiles

You can describe a journal, a conference (`venue/…`) or a class of venues such as your school's list A
(`tier/…`) yourself and use it everywhere a built-in profile is used: as a target, for a point, a paper or a
writing package. In the web app open **Manage profiles** (in the target settings, and under or next to a list of venues), or:

```sh
orange venue profile new --name "Journal of Things"   # opens your editor; --from, --openalex to start from something
orange venue profile edit venue/journal-of-things
orange venue profile check                            # every own profile and broken file
orange venue profile copy venue/neurips venue/my-neurips   # --from-layer builtin copies a replaced original
orange venue profile export venue/journal-of-things -o mine.yaml
orange venue profile import mine.yaml
orange venue profile delete venue/journal-of-things
```

**Starting point.** An empty form, a copy of any profile, or an OpenAlex lookup by name or ISSN. The lookup
runs only when you ask: the name or ISSN, then the chosen venue's public id, go to api.openalex.org. It is
not available in demo mode, with `external_search = off` or with OpenAlex switched off. No model is called.

**Sources.** Every rule or number can name a web page or be marked as your own statement, with the date you
checked it and, if you like, an expiry date. A value without a source is allowed; it is shown as **no
source** and lowers the confidence of every verdict against the profile to low. A rank's source written by
hand in the YAML counts only when it is a web address with a date. Without an expiry date a source expires
6 months (AI policy), 12 months (conference) or 24 months (journal) after the date checked. With all sources
given the highest confidence is medium, never high: the bar is your own estimate and is not calibrated.

**Page limit.** In the part "Format" of the form you can also say what the limit counts (main text only, main text and references,
everything) and which sections at the end do not count (not when the limit counts the references or everything). Leave it at "Not stated" when the venue's page does not say
it: Orange then does not guess (15.1). Under "Review criteria" you can say whether the reviewers see the author names; with "no
(double-blind)" the PDFs of your papers for this venue leave them out (15.1). A profile with these fields cannot be read by an older Orange.

**Where the files are.** "This project" stores the profile in `<project>/.orange/venues/` (it travels with
`orange export` and git). "All my projects" stores it in `~/.orange/venues/` (it does not). You may edit the
YAML by hand (without anchors such as `&name` / `*name` and without repeating a key: a file that uses them, even
one that loaded in an earlier version, is now listed as broken); a file that cannot be read is listed with the field that is wrong and never stops the other
profiles from loading. Until the file is repaired, another profile with the same id (for example the
built-in one) is used if there is one. Repairing a broken replacement asks again whether to replace
(`orange venue profile edit <file> --replace`). Saving through the web form removes YAML comments.

Saving or deleting a profile of this project, and changing the target venues, makes a version in Version history
(16.3). A change to an "All my projects" profile does not: those files are outside the project. On the profile's web
page, **Set as target** adds it to this project's targets.

**Replacing a built-in profile** needs an explicit confirmation (`--replace`). Yours is then used; the
original can still be viewed and returns when you delete yours. Replacing one of your own profiles in the same place
(same project, or the profiles for all your projects) is different: it overwrites the file and the old content is
lost, so export it first if you want to keep it.

**Sharing.** Export gives one YAML file. On import, the sender's "own statements" are removed: check those
fields and state a source yourself. The same happens to a rank "source" that is not a web address.

**Changes and deletion.** When a profile changes, the verdicts made with the older version are marked as
outdated until the target is assessed again. Deleting a profile that is in use lists the targets, points and
papers first; past verdicts stay readable and keep the profile's name. Deleting by file name lists the uses
of every profile in the file; for a file that cannot be read they cannot be checked. Projects that are not
open are not checked.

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
| `--prevent-sleep` | keep the computer awake during the window | off |
| `--no-my-reasons` | do not tell the explorers your reasons this time (see below) | off |
| `--follow` | watch the progress after starting | off |

Each round goes like this:

1. Read the context: direction, existing points, ideas that must not come back (section 8), lessons learned.
2. Three explorers write idea cards in parallel: literature gaps, method transfer, new data or benchmarks.
3. Drop cards that repeat an existing point, an idea that must not come back, or each other.
4. Screen each card: a literature search and a novelty check.
5. The judge panel scores N/S/F/V/C.
6. A UCB rule picks the top k for verification.
7. Verify, then assess venue fit.
8. Record the lessons.

The run stops when the time, the budget or the rounds are used up, or after 3 rounds without a new
point, and then writes a report.

**The explorers know what you think of earlier research points.** The reasons you typed when rating (section 8.5)
or archiving (section 8) a point, and works you named as existing, go to the three explorers as a hint: avoid ideas
that would earn the same objection, look for ideas that share what you praised. No score is changed, and the judges
never see it. Whether this leads to better ideas has not been tested. A reason influences which *new* ideas are
looked for; it does not hold back a research point that is already there.

- **See the text.** The window that starts an exploration says how many research points it is about. **Show the
  text** shows what they are told, word for word. There you can edit what you wrote when rating or archiving a
  point, choose **Do not pass on**, or tick **Not this time**. **Start** waits until a change to
  a reason is saved or cancelled. In the terminal, `orange explore start` tells you first; for the text and a choice
  per point:

  ```sh
  orange point judgement                   # the text for the explorers, and what is held back
  orange point judgement --withhold P0009  # hold this one back; --pass-on P0009 passes it on again
  ```

  What you hold back stays back until you pass it on again, whatever else you do with the point. If you write
  something new about the point, only that is passed on. If the new text still contains a part you held back (the
  same reason next to a newly named work), nothing is passed on. The page of the point, `orange point rate` and
  `orange point archive` tell you which of the two applies.

- **How much.** Only the newest 15 lines of the last 12 months, and for each point only the newest thing you wrote
  about it. Points with the same reason share one line. At most 300 characters of a reason are passed on.
- **What is not passed on.** A rating without a reason, the reason of a score review, stage reasons and answers to
  questions about a single research point. Wishes that are not about one point belong in the research direction.
- **During a run.** If the run passes your reasons on, a reason you type meanwhile is passed on from the next
  round. If you turn the switch off meanwhile, nothing is passed on from the next round.
- **Imported projects.** Ratings and reasons from before the import may be somebody else's. Orange does not use them
  until you say whose they are: **They are mine** or **Someone else's** in the start window, or `orange point judgement
  --mine` / `--not-mine`. You can change the answer later. A reason you type yourself after the import is yours,
  also when it repeats the old one word for word (`orange point archive P0009 --reason "…"`). To read them before you
  decide: an archive reason is on the page of its point; for the ratings choose **They are mine**, look at **My
  ratings**, and change the answer if they are not. A folder that was simply copied has no record of an import; Orange
  cannot tell whose the reasons are and takes them for yours.

The report lists the research points the explorers were told about. To turn this off for the project, see
`explore.use_my_reasons` in section 12.

Verification depth:

- `quick` widens the literature search, rechecks novelty and asks two model families to look for defects
  independently. Venue assessment follows target priority and stops when one target meets the save rule.
- `standard` uses the same checks and allows one automatic revision (section 8). Orange does not run
  experiments, so it records the reason `mve_fallback_reasoning`. For an experiment verification, run the experiment yourself,
  import the results (section 14.2) and record them as evidence (section 8.3).
- `deep` uses up to three reviewer families and assesses **every** target with extra judge models.

**Reading the reasoning check.** Reviewers list defects and counterexamples. A flaw is fatal only if
fixing it would change the claim itself. Orange requires a proof (a counterexample, a derivation, or a
sentence quoted word for word from a listed paper) and asks another model family to check
it. If two families independently identify the same prior work with a matching quote, that can settle
the objection without a separate call. Each pass adds at most two such calls at `quick` or `standard`
depth and three at `deep`. A revision starts a fresh pass.

With the other gates met, a confirmed fatal flaw leads to `rejected`. If none is confirmed but one
remains unsettled, the result is `inconclusive`. Otherwise the point proceeds to venue assessment.
“No fatal flaw found by reasoning; still to fix: 3” means three items remain open. **This is a check by reasoning only. It does not show that the hypothesis is true.**
The two reviewers may describe one fault differently, so the count can include it twice. Open items do
not affect ranking. If a second family disputes a fatal claim or sees a repair for it, the to-do list
says so and shows both reasons. Lists show a point like this as “Reasoning check done”.

At any depth, if the point has valid experiment evidence with E ≥ 3 and every rigor item passed (see 8.3),
Orange skips all reasoning verification calls. If the other checks pass, the result is "verified (experiment)".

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
web Workspaces page shows them too. Every project numbers its own jobs: inside a project, JOB is a job of that
project, and `--workspace` (folder, name or ID) names another one.

**Who started a job, and did it do its job?** Every job records how it was started — by you, by the
chat agent, by automatic verification, by the fine assessment that follows a selection, after one of
your answers, or through the API — and a short list of acceptance criteria for its kind (for an
exploration: the report was written, every point that waits for input has an open question, the budget
held; for a card draft: every card was drafted, waits for your answer or was confirmed; for a venue
assessment: every target of every assessable point got a verdict). When the job completes, fails or is cancelled, Orange checks each
criterion against the workspace and keeps the result as the job's *acceptance check*: met, not met, or
not applicable (a cancelled job had no obligation to finish). A criterion that is not met does not
change the job's state; it tells you what to look at. `orange explore status` and the web job page
show both. A failed job cannot pass its acceptance check. Older jobs may show “No receipt recorded”.
Without a TeX installation the writing job still completes, the acceptance check passes and marks
"build attempted" as not applicable with the reason.
`GET …/jobs?via=chat` lists only the jobs the chat agent started.

**How many jobs run at once.** At most `jobs.max_running` jobs (app setting, default 4) run at the same
time on this computer, across all projects. A new job waiting for a slot shows “pending”. After a resume or an answer, a job
can show “running” and “queued” together. You can pause or cancel a queued job immediately.
A job waiting for your answer releases its slot. Change it with
`orange config set --app jobs.max_running 2`; it applies without a restart.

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
| draft | added by you; Orange drafts the card and waits for you to confirm it (8.2) |
| candidate | made by the agents and screened |
| unverified | added by you and confirmed |
| queued, verifying | waiting for or under verification |
| verified | passed verification |
| inconclusive | no clear result |
| below the bar | passed the gates but reached no target |
| rejected | failed a hard gate |
| selected | chosen by you to work on |
| in progress | you are working on it; the stage is shown (8.1) |
| completed | finished |
| archived | soft-deleted |

Flags in the last column: ★ pinned · ? needs your input · ‖ paused · ! failed · ~ needs re-checking ·
± judges disagree.

```sh
orange point add "one-sentence idea" --hypothesis "a falsifiable hypothesis" --dataset MIRACL --paper arXiv:2401.01234
orange point verify P0007 P0008            # several at once
orange point verify P0007 --depth deep     # deep: a third model family re-checks it, every target is assessed
orange point verify P0007 --revise         # revise an agent point from stored objections and verify again
orange point pin P0007                     # pinned points are verified first
orange point select P0007 --venue tier/ccf-b-ai-ml-conf --yes   # choose a point; confirms direction and primary target
orange point assess P0007 --venue jcp     # fine assessment by the whole judge panel (section 5)
orange point archive P0009 --reason "duplicates another project of the group"
orange point archive P0009 --never-again   # and Orange does not suggest this idea again
orange point rate                          # rate new points before you see Orange's view (section 8.5)
orange point restore P0009
```

- A point you add starts as a **draft** (8.2). Once you confirm it, it goes straight to the
  verification queue when `points.verify_mode = "auto"` (the default); with `manual` it waits for
  `point verify`. A draft is never verified. If the hypothesis or the method is still empty when the
  point is verified, Orange first completes the card. If key information is missing, it asks about this
  point only; other points carry on. Once you answer, Orange starts a verification of the point by
  itself when no exploration is running.
- **How Orange looks for earlier work on a point.** It sends short keyword queries (never your sentences)
  to OpenAlex, Crossref and arXiv: several queries of 4 key terms of the title, problem, method and
  claimed delta, plus one query that accepts papers matching *any* of the 10 strongest of those
  keywords. It then follows OpenAlex's citation links of the best hits (only the papers' public ids are
  sent) and finally ranks the results on your computer. For a card written mainly in Chinese, Japanese
  or Korean that has English queries, Orange uses those queries to represent the card for search and
  ranking, including semantic search in `full` mode. A paper whose record
  carries no abstract cannot be compared that way: if its title contains every keyword of one of the
  queries it keeps its place, otherwise it comes after the papers with an abstract, so the novelty check
  can miss it. Agent points also use
  the explorer's own queries. For a point you added, the `literature_scout` model first suggests 2–4
  keyword queries in the field's usual vocabulary (one cheap model call; the model sees the card like
  every model Orange uses, the literature services only get the keywords); they are kept as the point's
  search queries (provenance in `evidence.md`) and reused next time. Switch this off with
  `orange config set literature.query_expansion false`; it is skipped when no model is set for
  `literature_scout`.
- Reviewers also see cited works that Orange can identify, including works cited in the title,
  datasets or risks. If a search returns papers but the reviewer names no valid closest work,
  Orange clears its earlier suggestions on an agent point. A search with no results leaves the list
  alone. Orange preserves a list you edited, even if you cleared it.
- **Checking a point again.** Use `orange point verify P0007` for a verified, below-the-bar or rejected
  point flagged “~ needs re-checking” after a direction change or a card edit. You can also recheck
  these points without editing them if the card says “Checked under the earlier rule”. That rule
  required every reviewer to answer yes. Those points keep their original verdict and label, including
  “Verified (reasoning)”, until you request a new check. Orange does not recheck them automatically.
  If you change the problem, hypothesis, method, claimed contribution, datasets or validation plan of a point
  verified by reasoning, it is marked “Card changed, not checked again yet”: the last check says nothing about
  the new text. It does not matter when you made the change, for example while the point was queued. You can
  still select the point, but a writing package lists it with ⚠, also after you selected it. If you go back to
  the text that was checked, the result counts again and the mark is gone. A revision by Orange can also rewrite
  the validation plan; edit that on the web page, because `orange point edit` and `point.md` do not
  cover it. A new title, motivation or risk does not affect the check. `orange point show` names the reasons
  for “~”.
- **Automatic revision.** At `standard` or `deep` depth (when `points.revise_after_review = true`,
  the default), if an agent-proposed point passes the hard gates (novelty not refuted, N ≥ 2, F ≥ 2, no
  ethics block) and has no valid recorded experiment evidence, a confirmed or unsettled fatal flaw
  triggers one revision. A list of fixes alone never triggers it, and neither does a claim that is
  unsettled only because the call for the second opinion failed; verify such a point again.
  Orange revises the card once from the blinded reviewer objections (`explorer.revise_card`) and verifies
  the revised card from scratch (new literature lookup, fresh judge panel scores, fresh blinded reasoning
  reviews). Points you added, and cards whose text you edited, are never rewritten on their own. Each revision's earlier fields, objections and responses
  are recorded in `critique.md`, `orange point show` and the Revisions section on the web point page.
- **Revision on request.** Run `orange point verify P0007 --revise` or choose **Revise by the objections**
  on the web point page. This is available for eligible agent points that ended `rejected`, `inconclusive`
  or `below_bar` with a failed review or open items, and for **verified points with open items**.
  Orange skips items you ticked off. You pay for the rewrite and a fresh verification, without repeating
  the initial pass. **The new verdict replaces the current one and can be lower.**
  It uses your earlier edits as the starting point. If you edit the card during review or revision,
  Orange skips the rewrite and records why. If an explicit revision fails or the explorer gives up,
  the previous verdict and reasons stand. They still belong to the text that was checked, so a card
  you edited before keeps its mark. If you cancel after the card was rewritten but before it was
  checked, the new text stays and is marked “Card changed, not checked again yet”. You cannot select such a
  point until you verify it again. Resuming a verification job skips points it already finished,
  even if their verdict was inconclusive.
- Orange archives an agent point by itself, with the reason, when it fails a gate, ends below the bar of every
  target, or is not picked for several rounds in a row. Orange drops a new card that repeats it in the same words,
  and explorations are told not to propose the last 40 such ideas again. A reworded version can still come up.
  **Never suggest again** on the page of the point (`--never-again` in the terminal) keeps lightly reworded
  versions away too.
- **Archiving a point: why, and may it come back?** **Archive** on the web page asks for one sentence, which you
  can leave out, and has two buttons. If you rated the point *not worth it* and said why (section 8.5), that sentence
  is filled in already. The dialog for several ticked points is the same.
  - **Archive** puts the point away. A later exploration may suggest the idea again.
  - **Archive, never suggest again** (`--never-again`) also keeps the idea from coming back. The next
    explorations are told that you do not want it (the prompt lists the 100 newest such ideas; a rejected or
    below-the-bar point that you archive yourself counts as one of them), and Orange drops new cards that say the
    same in slightly other words, in Chinese too, however old the entry is. **The
    same idea in completely different words is not recognised and can still come up;** neither is a translation,
    for example a Chinese idea written in English. The other way round, a new idea that shares most of its words with
    the archived one can be dropped by mistake. We checked this on ideas written for the test, not on cards of real
    projects yet.

  A rejected or below-the-bar point is not suggested again anyway, so its dialog has only **Archive**.

  You can change your mind without restoring the point. The page of an archived point shows the reason, with
  **Edit**, and **Never suggest again** unless that is settled already; `orange point show P0009` shows the reason
  and the block as well. In the terminal, run the same command again: `orange point archive P0009 --reason "…"`
  replaces the reason, `--reason ""` removes what you wrote, `--never-again` adds the block. A reason you gave when
  rating the point (section 8.5) stays and is still passed on; change it under **My rating** on the same page or
  with `orange point rate P0009`. Only `orange point restore P0009` lifts the block; it also clears the reason.

  The sentence is kept in the project and shown on the point page and in the report of an exploration. The next
  exploration tells it to the explorers as a hint; you can see the text before the start, and hold it back
  (section 7). The chat model can read it too when you talk about the point, also when you hold it back (section 12.1).

**Editing `point.md`.** The files `point.md`, `evidence.md`, `critique.md` and `venue-fit.md` in
`points/P0007-<slug>/` (just `points/P0013/` for titles in Chinese or other non-Latin scripts) are
views generated from the event log. In `point.md`, edit only the text
between the `orange:begin` and `orange:end` markers (title, problem, hypothesis, motivation,
method), then run:

```sh
orange point sync P0007
```

Orange imports the changed fields and warns about conflicts if the point changed elsewhere in the meantime.

To change a few fields without opening the file, use `orange point edit` (it sends the revision you
saw; if the point changed in the meantime, nothing is written and you are told to look again):

```sh
orange point edit P0007 --hypothesis "a sharper hypothesis" --dataset MIRACL --dataset Mr.TyDi --risk "small test set"
```

In the web UI, **Edit card** on the point page does the same (title, problem, hypothesis, motivation,
method, claimed contribution, datasets, compute, minimal viable experiment, success threshold, stop criteria,
risks). If the point changed while the form was open, the form shows the new version, keeps your values
and lists the fields changed on both sides; **Save my changes over the new version** applies them,
**Discard my edits** keeps the new version. **Sync point.md** imports your edits of
`point.md`.

### 8.1 After you select a point: work stages, completion, deletion

```sh
orange point start P0007                       # selected → in progress, stage "planning"
orange point start P0007 --stage experimenting # or start in another stage
orange point stage P0007 writing               # forward: stages may be skipped
orange point stage P0007 experimenting --reason "the baseline changed"   # going back needs a reason
orange point complete P0007                    # asks first; --yes for scripts
orange point pause P0012 --reason "after the deadline"
orange point resume P0012
orange point purge P0009                       # archived points only; asks first
```

The stages are planning, experimenting, analyzing, writing and reviewing. The board shows the stage
on each card in progress, and the point page has the same buttons (**Mark completed** asks first, as
the CLI does: a completed point can be archived but never returns to a work stage). Planning is the time to write the
experiment plan (8.4); after **Start working** the web app offers it. `purge` deletes an archived point
for good: its folder, its experiment plan and its row disappear, but its experiments and runs stay and the event log
keeps its history. It cannot be undone, so it always asks (`--yes` skips the question). Orange then no longer uses your rating or your reason and may
suggest the idea again, also when you had archived it with **never suggest again**; to keep it away, leave the point in
the archive.

**Items to fix.** Find the current item ids with `orange point show P0007`. Tick items on the web card or run

```sh
orange point fix P0007 D3          # mark D3 done
orange point fix P0007 D3 --undo   # reopen D3
```

Only items under **To fix** can be ticked. A tick updates the box and remaining count. The score,
status and verdict stay the same. A fresh reasoning check replaces the list and its ticks, and gives
the items new ids, so the command prints the text of the item it changed. While a point waits for a
verification or is being verified, its items cannot be ticked. The boxes
in `evidence.md` are read-only.

**Disputed scores.** When the judges' scores for one dimension are more than 1 point apart, the
dimension is marked "± judges disagree" and the point cannot be recommended until you settle it
(it is still ranked by the judges' mean):

```sh
orange point review-score P0007 C --note "the metric is defined in the appendix"           # keep the mean
orange point review-score P0007 S --value 4.5 --note "strong pull from the application side"
```

The note is shown with the score ("reviewed by you"), and the judges' own scores stay in
`critique.md`. Scoring the dimension again (a re-score or a new verification) replaces your review.

**Scores from an older rubric.** When the scoring rubric changes, scores made with the old one are
not ranked and not reused. `point show`, the board and the point page say so. Re-score them:

```sh
orange point rescore             # every point with old-rubric scores; shows the estimate, then asks
orange point rescore P0002 P0005 --budget 3 --yes
```

The estimate is the median cost of this project's earlier judge calls (or catalog prices for typical
calls, when there are none yet). Re-scoring runs the literature search, the novelty screen and the
judge panel again, nothing else: the status of a point does not change. The web board has a
**Re-score** button above the list when there is something to re-score.

**"~ needs re-checking".** Besides a direction change or an edit of `point.md`, these mark a
point with a verification result stale, selected and in-progress points included (the reason is
shown with the flag):

- your target venues change (`venues.targets`, also by hand in `orange.toml`): reason "the target
  venues changed". Another priority of the same targets changes nothing;
- `venues.save_threshold`, `venues.systems`, `budget.per_point_verify` or any `mve.*` setting changes:
  reason "the project settings changed";
- an exploration finds newly published work that collides with the point. At the start of each
  exploration Orange re-checks up to `explore.literature_watch_points` (default 3) verified,
  selected or in-progress points not checked in the last `explore.literature_watch_days` (default
  30) days. A collision flags the point (reason "a colliding new paper appeared") and the exploration's findings
  name the paper; set the first setting to 0 to switch this off.

Hand edits of `orange.toml` are taken in by the server on the next request (a broken file is
ignored and the last valid settings stay; the server log says why). `orange config reload` does the
same at once and lists the changed settings and the points it marked stale.

### 8.2 Card drafts: adding an idea, papers and PDFs, importing notes

`orange point add` and **+ Add research point** on the board create a card draft. You give the idea
(one sentence is enough) and, optionally, a hypothesis, a method, datasets, a target venue, related
papers and PDFs:

```sh
orange point add "Sparse attention for long protein sequences" \
  --paper 10.48550/arXiv.2005.14165 --paper "Attention Is All You Need" \
  --paper ~/papers/our-preprint.pdf --dataset CASP15 --venue tier/ccf-a-ai-ml-conf
```

`--paper` takes a DOI, an arXiv id, a PubMed id (`PMID: …`), an OpenAlex / DBLP key, a paper title or
the path of a PDF (repeat it; at most 5 PDFs of 50 MiB each from the CLI, 10 MiB each in the browser).
An unknown `--venue` is refused; `orange venue list` shows the profile ids.

Both are used when the point is verified: the papers Orange found and verified are put first among
the works the novelty critic and the judges compare the idea with, and your target venue is assessed
first, followed by the project's targets (it is assessed even when it is not one of them). Its verdict is
shown with the others, but only the project's targets decide whether the point is kept (see "Venue
assessment in two steps" in section 5).

A background **draft** job then:

1. **Resolves the papers.** Identifiers are looked up and verified with the project's literature
   sources (5: OpenAlex, Crossref, arXiv, dblp, OpenReview, Europe PMC …); a title is searched with its
   keywords. Only identifiers and title keywords leave your computer. Each result is shown with its
   status: found and verified, retracted, not found, cannot be checked, not a valid identifier, or the
   lookup failed (tried again later). "Cannot be checked" is not "not found": a DOI registered with an
   agency Orange cannot read, a PubMed id while `europepmc` is not among the sources, or an OpenReview
   id (OpenReview ids are checked only together with the title: give the paper's title instead). After you
   add the missing source, "Draft again" or the next verification looks such an id up again.
2. **Reads the PDFs on this machine.** The text a reader cannot see (white or tiny text, text outside
   the page …) is left out, so a PDF cannot slip instructions to the model; the card says when such text
   was found. The paper's DOI / arXiv id on its first two pages, or else its title, is looked up so the
   PDF can count as prior work. The PDF itself is kept in `references/pdf/` of the project: that folder is
   git-ignored and never part of an export or a writing package.
3. **Drafts the card.** One `explorer` model call fills the fields you left empty (title when you gave
   none, problem, motivation, hypothesis, method, claimed delta, datasets, validation plan) from your idea, the papers'
   titles and abstracts and the PDFs' text. Your own text is never overwritten. When the idea lacks
   something essential (e.g. which data), the question goes to the inbox; once you answer, the draft is
   redone.

The CLI waits for the draft (Ctrl-C stops waiting, the job carries on), shows the card, the papers and
the questions, and asks **Confirm this draft?**. `--yes` confirms without asking (not when a question
is open), `--no-wait` returns at once, `--no-draft` adds the point as before (unverified, no draft).
On the web, the point page shows the draft, the resolved papers and **Confirm draft**.

```sh
orange point confirm P0011                 # draft → unverified (queued at once with verify_mode = "auto")
orange point confirm P11,P12,P13           # several; the ones that cannot be confirmed are listed
orange point list --status draft
```

Confirming cancels the draft's open questions. You can also edit the card first (`orange point edit`,
or **Edit card**); confirming then uses what you wrote. A draft whose drafting failed (the model call or
the point budget) says so; **Draft again** on the point page starts a new draft job.

**Importing ideas from notes or a PDF.** `orange point import` reads your notes (Markdown or text, up
to 2 MiB) or a PDF (e.g. a proposal) and adds each research idea in it as a card draft; ideas that are
already on the board (also archived ones) or that repeat each other are left out and listed:

```sh
orange point import ideas.md --venue tier/ccf-b-ai-ml-conf --max 10
pbpaste | orange point import -           # notes from standard input
orange point import proposal.pdf --no-wait
```

On the web: **Import ideas** on the board (a file or pasted text). The notes are read by the `explorer`
model like the rest of the card (they leave your computer only to the model you configured); a PDF is
read on this machine first, with hidden text left out. Every imported idea is then drafted as above.
The import's job page lists the drafts it added, the ideas it left out as duplicates (with the point
each one repeats) and says when the source was cut: only its first 60,000 characters are read, so import
a long document's later part (e.g. a paper's future work) separately.

### 8.3 Record experiment evidence

Orange does not run experiments. After you run them elsewhere and import them with `orange run import --point` (see
14.2), you can record those runs as the experiment evidence of a research point:

```sh
orange point evidence P0007                      # what is recorded, and the runs of this point
orange point evidence P0007 --metric acc --better higher \
    --method R0001,R0002,R0003 --baseline R0004,R0005,R0006 \
    --ablation R0007 --rigor all=yes --dry-run   # preview only; without --dry-run it asks, then records
```

In the web app, use **Record experiment evidence** on the point page: preview, then record. The values always come from
the evidence ledger; you cannot type them in. If you wrote an experiment plan (8.4) before the runs, you need not pick
them yourself: `orange exp check P0007` ends with this command filled in, and the dialog in the web app offers the planned
comparisons.

The evidence strength E follows fixed rules (no model is called):

| E | What it needs |
|---|---|
| 0 | At least 3 seeds per side and the method is consistently worse than the baseline (refuted) |
| 1 | No usable run, or no advantage |
| 2 | Right direction, but fewer than 3 seeds, or the advantage is within the variation between seeds |
| 3 | At least 3 different seeds per side and a consistent advantage |
| 4 | As 3, plus at least one ablation or robustness run |
| 5 | As 4, plus statistical significance (p < 0.05; at least 6 pairs with the same seeds or, with different seeds, for example 4 and 4 or 3 and 5) |

Note:

- A run must belong to the point, not be void, and have finished successfully: set `exit_code` (or `status`) in
  `run.json`, otherwise its status is unknown and it does not count.
- Orange uses the final value in `metrics.json` when available for a seed and counts each run once per seed.
- If `run.json` names one seed but the logged values belong to others, Orange does not guess: the run does not count.
  Name the seed of each value and import the run again.
- The rigor checklist (R) is **your statement**; Orange cannot check it. Two of its items are different when the point has
  a locked experiment plan: Orange answers "Metric pre-registered" and "No post-hoc metric swap" from the dates where it
  can (8.4), and every answer says who gave it. With any item failed or unanswered, the point is not experiment-verified.
- Some tiers need E >= 4 (CCF-A, for example), so E = 3 is `Below` for them.
- After recording, Orange assesses the venues again in the background (not with `venues.assess_on_select = false`).
- Voiding a used run later (`orange run mark … void`) invalidates the evidence; record it again.
- Changing the hypothesis or the method invalidates the evidence too, because the runs tested the old claim. If they
  still apply, record the evidence again.
- Each value keeps its data split. When a run has its value from another split than the rest, or names none, the list of
  runs says so.
- When the evidence changes, earlier venue verdicts are marked "made before the current evidence". They support no
  recommendation until the target is assessed again.
- A point keeps one evidence record. Recording again replaces it (the event log keeps the history): the dialog and the
  preview on the command line name the present record first, with metric, comparison and strength. The preview also says
  whether this is enough for "verified by experiment". A read-only workspace can only preview.
- If the means of the two sides are about a hundred times apart, one not above 1 and the other not above 100, Orange says that
  one looks like a fraction and the other like a percentage. This is a hint: it changes no number and stops nothing. Write
  the unit beside each value in the result files; values with different units are refused.

### 8.4 The experiment plan

Orange runs no experiments and writes no scripts for them. It can hold the plan: before the first run you write down
what will be measured, against what, how often, and what counts as success. You, or somebody you hand the plan to,
carries it out. Orange then shows the results you import beside the plan.

Each research point has one plan. On the web it is a page of its own: open the point, section **Validation plan**,
**Write the plan**. On the command line:

```sh
orange exp plan P0007      # the plan in force, or the draft and what it still needs
orange exp edit P0007      # edit the draft in your editor; --file plan.yaml takes it from a file
orange exp lock P0007      # shows the whole plan, asks, then locks it
orange exp export P0007    # save it as Markdown: P0007-plan-v1.md
```

**Write it.** Orange fills in what the card of the point says. Look at every filled-in text: it becomes part of the plan.

| Field | To lock | What to write |
|---|---|---|
| Hypothesis | needed | what the experiment tests |
| Metrics | at least one | the name, and whether higher or lower is better; the note takes the unit, the data split and how it is measured |
| Baselines | at least one | what your method is compared with |
| Datasets or test cases | at least one | |
| Random seeds | needed | the number per method and dataset (3 unless you change it), or **No randomness** |
| What counts as success, When to stop | needed | your own words; Orange shows them beside the results and does not calculate with them |
| Ablations, What to do, Budget, What the result will not show | optional | |

The same as a file for `--file`, which replaces the whole draft:

```yaml
hypothesis: Top-k sparse attention keeps the accuracy of a dense transformer at half the memory.
metrics:
- {name: peak memory, better: lower, note: GB}
- {name: accuracy, better: higher, note: '%, test set'}
baselines:
- {name: Dense transformer, note: official code}
datasets:
- {name: CIFAR-100}
seeds: 3            # or none, when nothing is random
ablations:
- {name: without the gate}
success: Accuracy at most 0.5 points below, with half the memory.
stop: After 40 GPU hours.
```

- Evidence strength (8.3) needs a metric on which your method should be **better**. If the claim is "not worse in A,
  better in B", plan both and record the evidence on B.
- Without randomness, one finished run per method and dataset fulfils the plan. Evidence strength still stays at 2 or
  lower without 3 seeds, so such a point does not count as verified by experiment.
- The web page saves the draft while you write. If your login ends meanwhile, or Orange was restarted, leave the tab open,
  run `orange web`, and press **I signed in again — go on** in the old tab: the text is still there. A restart keeps the
  address unless another program has taken the port. Then the old tab cannot save: copy the text into the new page.

**Lock it.** **Lock the plan…** shows the whole plan once more, then records the date and a checksum (SHA-256). Later you
can still change it (**Change the plan**): that makes version 2, needs a reason, and version 1 stays readable. For a run,
the version in force when it started counts. So lock before the first run.

If the point has runs already, Orange leaves them out of the plan unless you choose to count them
(`orange exp lock P0007 --count-earlier-runs`). For runs you count, the answer to "Metric pre-registered" is "Failed",
because they are older than the plan.

The locked plan is `contract.yaml` in the folder of the experiment, with each version as `contract-v1.yaml`,
`contract-v2.yaml` … beside it. They are copies, and part of the version history (16.3). Orange does not read changes
made there.

**Hand it over.** **Print or save as PDF** and **Save as Markdown** give a sheet for somebody who has no Orange: one row
per method and dataset with boxes for the seeds, how to hand in the results, and empty lines to note changes by hand.
Each row has the call for the training script, for example
`write_run_json(..., plan="Dense transformer", dataset="CIFAR-100")`. The function is in 14.2. With these two labels in
`run.json` Orange knows which row a run belongs to. Without them it asks. A run on several datasets names them together,
`dataset="CIFAR-100; SVHN"`, and gives the metrics of each dataset their own names; afterwards you say which value is from
which dataset. The sheet also has an example of `run.json` and of
`metrics.json`, for people who have neither the function nor this guide.

**Compare the results with it.**

```sh
orange run import results/* --point P0007     # several folders at once
orange exp check P0007                        # what is in, what is missing, what differs, the numbers
orange exp assign R0004 R0005 --as "Dense transformer" --data CIFAR-100
orange exp assign R0009 --not-in-plan --why "wrong learning rate"
orange exp metric P0007 accuracy --is acc     # the planned metric is called acc in the files
orange exp verdict P0007 reached --note "half the memory, 0.3 points below"   # or not-reached, unclear
```

On the plan page:

- **Results so far** says how many planned results are in, and for each entry how many are missing. A missing result is
  not a deviation. Above it stands the recorded evidence, if there is any: what was compared, its strength, the version of
  the plan it was recorded under when a newer one is in force, whether it is still valid, and a link to the point. When you
  say something else about a run that the evidence uses, for example set it aside, this line and the page of the point name
  the run and ask you to record the evidence again. The record itself stays as you made it, also in the files of the point.
  One case is not named there: when only the name of a value, such as `cifar100/acc`, told which dataset the runs used, and you
  then say that the metric is another value or was not measured, Orange asks for the dataset of these runs or says nothing.
  Record the evidence again yourself then. It does not happen when `run.json` names the dataset of each run.
- **Different from the plan** lists what is: a dataset that is not planned, a run older than the plan, a version locked
  after runs had started, a planned metric without a value. If only the name differs, press **Say which value is …** beside
  it.
- **Orange needs your answer** asks what only you can know: which entry of the plan a run is, which dataset it used, which
  value in the files is the planned metric. It names the folder each run came from, and the label of a run when the plan
  does not have it. Orange does not guess. With `accuracy` and `val_accuracy` in the same files it
  asks, for each dataset on its own. Under **Which run is which** and **Which value is which metric** you can change an
  answer. **Same for …** fills in other runs of the same experiment that had the same answer.
- **Numbers** stand beside your own words about success. Whether the goal is reached is your verdict, not Orange's. The
  column of a metric stays when there is no number yet, with the reason below the table.

Orange takes nothing for granted here. What it does not know gives no number, no comparison and no "Passed":

- **Several data splits.** Orange does not put results on `test` and on `val` together, also when one side writes `accuracy` and
  the other `Accuracy`. Say which split the plan means. Only when you name several splits for the metric yourself (one script
  writes `val`, the other `validation`) does it use them together, and the evidence then says which run has which. An ablation
  on another split does not raise the evidence strength.
- **Runs that name no dataset**, when the plan has several: say which one each run used. That `acc` is the accuracy on
  CIFAR-100 says nothing about runs you import later; they may be from SVHN and hold `acc` too, so Orange asks. Only a name
  with the dataset in it, such as `cifar100/acc`, tells where its value is from, and then only for this value.
- **One value for several datasets together.** When you have said that `mem_gb` is the peak memory on CIFAR-100, the one `mem_gb`
  of a later run on CIFAR-100 and SVHN counts for CIFAR-100 without a question, so give such a joint value another name in the files.
- **A dataset that left the plan.** When version 2 has only CIFAR-100, the results on SVHN are not counted for it. Runs from
  the time when both were planned and that do not name their dataset become a question.
- **A run on a planned and another dataset.** Say which dataset the value is from; until then it is left out.
- **Values with different units** under one metric give no number. Use one unit in the files and import them again.

**What it answers in the evidence.** When you record experiment evidence (8.3), **Record evidence…** on the plan page offers
the planned comparisons under **Compare with**, and `orange exp check` ends with the command, ready to run. In the browser,
a comparison that has results on both sides but no value to compare yet is named below the list. When some runs
call the planned metric `accuracy` and others `acc`, say so once as above: the evidence then uses both, and names the runs
with the other name. With a locked
plan Orange answers two items of the rigor checklist, "Metric pre-registered" and "No post-hoc metric swap":

| Answer | When | If you know better |
|---|---|---|
| Passed | every run used started after a version was locked that names the metric | answer "Failed": your "Failed" always counts |
| Failed: none of the metrics of the plan | no version from before the runs were imported names the value | if it is a planned metric under another name: `orange exp metric P0007 accuracy --is acc`, or **Which value is which metric** |
| Failed: older than the plan, or another version in force by the times in `run.json` | the plan came later than the runs | answer "Passed" with a note that says where and when you fixed the metric before, or what the right time is |
| your own answer counts | Orange cannot tell, and says why: no start time, a start close to the lock without a time zone, another hypothesis on the card, a data split or a dataset that nobody has named … | say it on the plan page, where the reason is a name, a split or a dataset |

On the command line the note goes with the answer:
`--rigor preregistered_metric=yes --note "preregistered_metric=agreed with my supervisor on 3 May"`.

A point keeps one evidence record, and the next one replaces it (8.3). If you planned several metrics, take the one on which your method should be **better**:
choose it under **Metric**, or use its command; `orange exp check` prints one for each metric. The record lists the other
planned metrics with their numbers in any case. It also names planned runs you did not use, runs you set aside (with the
date and your reason), baselines and datasets that came into the plan only after the runs had started, and those that were
in the plan then and were taken out later. A dataset counts as compared only when both sides have a value from it.

**What the plan cannot know.**

- The start time comes from `run.json`, which your own script writes. **Orange can show that the times fit; it cannot prove
  the order.** Whoever controls the computer can change its clock, `run.json` and the log. If others need proof, send the
  checksum to a colleague when you lock the plan, or register the exported plan with a public registry yourself.
- A local time written with a `Z` looks like a normal UTC time if it lies before the import. Orange then counts it as it is.
- That a run does not count, or that `acc` is the planned accuracy, is your word. Orange shows it with its date.

**Good to know.**

- `orange exp metric` replaces what you said about that metric before, and says what no longer counts. With `--data` only the
  answers for these datasets are replaced. The commands that `orange exp check` prints repeat your earlier answers, and where
  a command cannot keep them all, it says which ones it replaces.
- One `orange exp metric` command names one data split. To name several (for example, when each side has its own), use
  **Which value is which metric** in the browser.
- When a file holds both a value with exactly the planned name and the one you mean, evidence on the other one is "Failed: none
  of the metrics of the plan" until you say which value is the metric.
- An Orange that was started before the update does not know the experiment plan. If a command or the page says that the
  versions do not fit, run `orange server stop`, then the command again, or `orange web` for the page.

The plan of an archived point can be read; restore the point to change it. Deleting a point for good deletes its plan, and
the experiments and runs stay. Orange puts the plan into no prompt to a model.

### 8.5 Rate new research points yourself

Is a new research point worth a week of your work? Answer before you look at Orange's scores, so that they do not
influence you.

- **In the web UI:** when an exploration has finished, its page says above the report how many new points you can rate
  before you look at Orange's view; **Rate blind** opens them. **My ratings** at the top of **Research points** leads
  to the same page at any time. To rate blind, do it before you open **Research points**: that page shows the scores
  (see "When is an answer blind?" below).
- **In the terminal:**

  ```sh
  orange point rate          # the new points of the latest exploration, one after the other
  orange point rate P0007    # one point by its id, also to change an answer
  orange point rate P0007 --answer not-worth --why "only another benchmark table" --known-work "Smith et al., 2024"
  orange point judgement     # what the explorers are told, your ratings, and the table
  ```

**The blind rating.** Orange shows up to 5 points of the latest finished exploration, one at a time and in a random
order. An exploration that brought no new point, or archived all its new points itself, does not count: the earlier
set stays. You see what a colleague would see: the text of the card, the smallest experiment, the datasets and
compute, and the closest works. You answer *worth a week*, *not worth it* or *cannot tell*, and can add why, and name
a work that has done it already (Orange does not check that work). Only then does Orange show its conclusion, its
score, the main reason and the most serious flaw its reasoning check still lists, if there is one. On the web page
Cmd+Enter or Ctrl+Enter saves. After **Skip** (`s`) and **Skip the rest** (`e`) these points are not offered for blind
rating again. To go on later, just close the page (`q` in the terminal): the rest stays until an exploration brings
new research points, which then make a new set. Points that Orange archived, and points you have already done
something with, are not offered.

**What follows from an answer**

- A reason, or a work you named, goes to the explorers of the next exploration as a hint (section 7). An answer without
  either is saved, but the explorers do not learn why.
- **Not worth it:** Orange does not choose the point for verification by itself, unless you pin it. You can still
  verify it by hand. When Orange archives it later because it was not picked, lightly reworded versions stay away as
  well, as with **never suggest again**. In the blind rating you can archive it at once, with the reason you just gave.
- **Worth a week:** Orange does not archive the point for not being picked several rounds in a row. It may still
  archive it, like any other, when a verification finds it below the bar of every target. On the web page you can also
  pin it, so that it is verified first.
- Scores, conclusions and the order of the points stay as they are, and the judges never see your answer. The chat
  model is not shown your ratings either.

**One research point of your choice.** Its page has the section **My rating**. You rate it there, or change your answer,
with the scores in view, so such an answer is not blind.

**The table**, below the card on the web page and in `orange point judgement`, puts your answers next to Orange's
conclusions: what you said about the points that Orange recommended, and about the ones it did not. Checked points and
points with an early screening only are counted separately. It holds counts and nothing else; with fewer than 30 blind
ratings it says nothing reliable about how well you agree. You were asked about a week of your work, Orange judges how
well a point suits your main target, so a difference does not mean that either is wrong. For each point your first
blind answer counts, also when you change it later. Not counted are answers that were not blind, that belong to
another main target than the present one, or that were given under an older scoring rubric. Two more limits: points
that Orange archived itself are never shown in the blind rating, and only one target is looked at.

**When is an answer blind?** When you gave it in the blind rating, said that you had not seen Orange's scores, and had
not done anything else with the point before. In the terminal Orange asks once at the start whether you have seen the
scores. The web page has the box **I have already seen Orange's view of this point** and ticks it in advance when a
browser on this computer has shown the point with its score or conclusion: on the board or in the list, on its page, in
a report you opened, or next to an earlier answer of yours (after a rollback the same point can be offered again). The
board counts every card it shows, also one you did not scroll to; untick the box if you did not notice.
Orange keeps this record in its own folder on this computer (`~/.orange/scores-seen/`), not in the project, and it
begins when this version first opens the project. About a point that is older (after an update, or in an imported or
copied project) Orange cannot know, so the page asks **Have you already seen Orange's view of this point?** and saves
only after you have said it. What you saw in the terminal or in the chat is not recorded: tick the box yourself. An
answer that is not blind is used like any other, only not counted in the table.

A rating is saved in the project like every other change: it appears in the version history (section 16.3), and whoever
gets the project can read it. To change an answer, choose **Change** in the list **My ratings** or on the page of the
point, or rate the point again in the terminal; the earlier answers are kept. Give the same answer to change only the
reason or the named work: in the terminal Enter keeps the present text and `-` removes it, and in a script what you
leave out stays as it is (`--why ""` removes it). With a different answer, the earlier reason and the named work no
longer apply. In an imported project, earlier ratings are not used until you say that they are yours (section 7).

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

**Desktop notifications.** With `orange config set --app notifications.os true` (or the web
Settings → App defaults toggle), Orange shows a system notification when a question is created and
re-announces an unanswered one every 12 hours. It shows only the question id and its first line, on
this computer only (macOS, or Linux with `notify-send`); nothing leaves the computer. At most one
creation notification per workspace per minute; the inbox and the reminders still announce the rest.

**Assumptions instead of questions.** Only when Orange fills in the card of a point you added (`explorer.complete_card`) can
it record an assumption about wording, ordering or a cheap-to-reverse default. It needs a basis it can
check: a paper it was given, one of your earlier answers, a project setting, or a note of yours. When
the basis cannot be checked, or the category must never be assumed (hypothesis, metric, dataset, venue,
budget, ethics), or `points.ask_policy` is `strict`, it asks you instead. Each assumption is listed on
the point (`orange point show`, the web point page) with its basis. The inbox header counts them.
Other agents ask questions. Under `balanced`, minor questions can stay open while work continues.
Other steps may support sourced assumptions in the future.

## 10. Budget and costs

```sh
orange budget                       # total spending, by role by default
orange budget --by stage            # or by point / model / day
orange budget raise 20              # more budget for the project
orange budget raise 5 --job J0005   # more budget for one paused job
orange budget raise 2 --point P0012 # more budget for one research point
orange explore resume
```

The cost ledger records project model calls. `budget.currency` defaults to CNY and `budget.usd_to_cny`
sets the exchange rate. If a configured remote model or any fallback has no known price, Orange
blocks the request before spending tokens. Set the missing price in Settings → Model providers
or with `orange provider price` (section 4.1). Older ledger entries with unknown prices stay unknown.
Remote embedding and reranking requests, including vector-size probes, are checked and charged per batch
under the roles `embedder` and `reranker`, with their job and research point when they belong to one.
The ledger uses the reported input tokens, or an estimate marked as estimated when they are missing. If the server answers under an unpriced model name, the
requested model's price applies even when the answer reports zero cost. Local and self-hosted models
are free. An unknown price makes optional semantic search and
reranking continue without vectors or reranking. A used-up budget does the same outside durable jobs;
inside one it pauses the job instead of recording degraded results. Background indexing still writes
the keyword rows, reports why vectors are pending, and adds them later without ingesting the files again.
An index refresh you start explicitly shows the price or budget error.
When the money runs out the job pauses (reason: budget); add budget and resume it. In the web job
page a budget-paused job shows **Add budget and continue**: pick the job's or the project's budget,
enter an amount, and Orange raises it and resumes the job (if the other budget is still used up, the
dialog stays open so you can raise that one too). An active job with a budget has an **Add budget**
button. Each verification of a point also has its own limit, `budget.per_point_verify` (default 10). When
a point reaches it, only that point pauses (the board shows ‖ and the point page says why); the
job goes on with the others. The point page's **Add budget and continue** (or
`orange budget raise <amount> --point P0012`) lifts the pause, and the
next verification takes the point again (`orange point verify P0012` starts one at once). Changing
`budget.per_point_verify` itself (in `orange.toml` or the web Settings) does not lift a pause: it is
the default for every point, and since the judges score against it, points with a verification
result are marked stale.

The web chat (§11) is charged too, under the stage `chat` and the role `orchestrator`. Before each
answer Orange checks the budget; when it is used up, the chat says so instead of calling the model.
For every call the ledger keeps the versioned prompt it used (`prompt_ref`, e.g.
`orchestrator.chat@1#…`), the parameters that shape the answer (output language, request limit,
fallback models, the tools offered) and, for the chat, the conversation. So two answers can be
compared later: same prompt version and parameters, different model.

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
retries included. Venue lookups already completed remain counted if the following embedding request
pauses the job for budget. Answers from Orange's own cache cost nothing and are counted separately. Lookups
outside a job (in the chat, or `orange api test`) are not part of the report. Workspaces that ran
explorations before this version have no literature counts for those runs (the report says so).

## 11. The web board

```sh
orange web            # opens your browser with a single-use login link
orange web --no-open  # only prints the link
```

The web UI and the CLI share the same data, and SSE keeps the page up to date. Pages:

- **Workspaces**: your registered projects, open or create a folder, decide interrupted jobs, and
  **Remove from list** for any project (including ones whose folder was moved or deleted — removing
  only removes the list entry, never any file; open the folder again to bring it back, 16.6). If a
  project is removed while another browser tab is open on one of its pages, that tab replaces its view
  with a notice and a link back to the list;
- overview and point board;
- **Rate research points blind**, opened by **My ratings** on the Research points page: new points without Orange's
  view, then your ratings, the table and what the explorers are told (8.5);
- point detail, with **My rating** (8.5) and the **Export writing package** and **Start a paper** buttons (15);
- **Experiment plan** of a point: write and lock the plan, then compare the imported results with it (8.4);
- **Papers**: the paper projects and, for each paper, its outline, sections, build, checks, proposed
  references, AI-use statement, self-check rounds and the "ready to submit" checklist (15.5); a
  paper's page also has an **Export reproduction package** button (14.5);
- **References**: the reference library — add works with verification, confirm by hand, re-check
  retractions, fetch and read open-access full text (15.6);
- **Data & figures**: the datasets with their source, licence, version, size, SHA-256 and whether their
  files changed (import, register, edit, rehash, unregister), the state of `data/MANIFEST.sha256` and
  the runs that recorded other data (14.3); the figures of `results/figures/` with their provenance
  status, a preview and the plotted values, **Chart from the ledger** and **Record provenance…** for
  figures made elsewhere; the tables of `results/tables/` with their LaTeX source and **Table from the
  ledger** (14.4); reproduction packages of a paper or of chosen runs, with a download link (14.5);
- **Experiments**: the imported runs — list and filter (experiment, research point, mark, status), compare
  metrics and overlay curves, mark for paper / void, import results, the experiments and the evidence
  ledger; each run has its own page with provenance, metrics, curves, ledger entries and files (14.2);
- inbox and direction page;
- exploration panel: start, pause, resume, cancel, report; a budget-paused job offers **Add budget
  and continue**, and an active job with a budget an **Add budget** button (10);
- on the board, tick points and **Verify** them in one job at the depth you choose (an exploration that is
  running takes them itself); the ▾ next to a point's **Verify** button picks the depth for that point;
- settings: model routing (the judge panel and per-role fallbacks, with routing notes), providers and
  keys, literature APIs, budget, verification and questions, skills, target venues, updates (12, 16.5);
- chat, driven by the `orchestrator` role. It can use Orange's tools and asks for your approval
  before actions with side effects. It reads the project's `ORANGE.md` (13). Past conversations are
  kept: the **Conversations** list beside the chat (a toggle on narrow screens) reopens one — its
  messages, open questions and approvals come back — and you can rename or delete it there. Each tool
  call expands to show its arguments and result (keys and tokens are masked); when the agent starts an
  exploration, a card under the call shows its phase, round, working agents and spend, with a link to
  the exploration panel. With **Attach files** you give it Markdown, text or PDF files (up to 10 MB
  each) for this conversation only: its agent searches them with the knowledge base, and they are
  removed when you delete the conversation or after a day without use. Starting a new conversation
  keeps them (you can reopen the old one); only a draft that never got a message drops its files.
  From the terminal, `orange chat list / show / rename / delete` reads the same sessions (answering a
  question or approval is done in the web chat);
- settings → model routing lists for the `embedder` and `reranker` roles only embedding and reranking
  models; **Other model…** takes the name of a model your own server serves (4.5);
- **Version history**: the versions Orange saved, newest first, and **Roll back to this version** (16.3).

If the workspace is in a synced folder (iCloud, Dropbox, OneDrive, Google Drive, Nutstore), on a network
share or on an external drive, every page shows a warning banner. Its **Keep Orange's cache on this
computer** button does what `orange cache move` does (16.2). **Hide** hides the banner until you open the
web UI again.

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
| `points.revise_after_review` | `true` (default) / `false` — at `standard` or `deep` depth, revise an eligible agent point once and verify it again if a fatal flaw is confirmed or remains unsettled. Open fixes alone never trigger revision. |
| `explore.max_rounds`, `explore.top_k`, `explore.idle_rounds_stop`, `explore.max_hours` | exploration limits |
| `explore.use_my_reasons` | `true` (default) / `false`: tell the explorers your reasons for ratings and archived research points (section 7) |
| `budget.currency`, `budget.usd_to_cny`, `budget.project_limit`, `budget.explore_window` | budget |
| `budget.verify_cost_target` | target for the median cost of verifying one point, checked by `orange budget report` (10.1) |
| `venues.save_threshold` | `borderline` or `meets` |
| `venues.assess_on_select` | `true` (default) / `false`: start the fine assessment against the primary venue when you select a point (section 5) |
| `venues.systems` | the evaluation basis: rating systems your institution uses (JSON list, e.g. `["ccf", "jcr"]`, see 5.1) |
| `literature.external_search` | `off` / `keywords_only` / `full`: what may be sent to external literature services. With `full` the novelty check also sends OpenAlex the card's title, problem and method for a semantic search |
| `literature.sources` | search sources in order (JSON list): `openalex`, `crossref`, `arxiv`, `dblp`, `openreview`, `europepmc` (new projects get all six), `semantic_scholar` (non-commercial; also needs `orange api enable semantic_scholar`, see 5) |
| `literature.doi_cross_check` | `true` (default) / `false`: confirm a DOI that only an aggregator reported at its registry before a reference counts as verified (15.1) |
| `literature.query_expansion` | `true` (default) / `false`: let `literature_scout` suggest search keywords for the points you add |
| `privacy.local_models_only` | `true` allows only local models in this project: this computer, or a model server you marked as your own (4.4) |
| `privacy.zdr_only` | `true` allows only local models and providers you marked as having a zero-data-retention agreement (12.1) |
| `permissions.mode`, `permissions.approvals_reviewer` | what the chat agent may do without asking, in this project (12.2) |
| `jobs.max_running` (app) | jobs that run at the same time on this computer (default 4, see 7) |
| `telemetry.crash_reports` (app) | `true` records crash reports on this computer; they are never sent (12.1) |
| `notifications.os` (app) | `true` shows a desktop notification when a question is waiting and at the 12-hour reminders; only the id and first line, on this computer only (9) |
| `executors.default` | compute server for this project's experiments (`local` or a server id, see 14) |
| `models.panels.judge` | the judge panel (JSON list) |
| `models.panels.review_panel` | the review panel of the self-check (JSON list) |
| `kb.watch` | `true` (default) / `false`: index changed knowledge files automatically (13) |
| `kb.embedding_dimensions`, `kb.request_dimensions` | vector size of the embedding model, and whether to ask the model for it (4.5) |

**Literature searches always use English keywords**, whatever you set `agent_language` / `ui_locale`
to. The retrieval language is derived, not a separate setting: the international databases (OpenAlex,
Crossref, arXiv, …) index mostly English titles and abstracts, so Orange writes its search queries in
English even when it talks to you and writes reports in Chinese. English technical terms inside a
Chinese idea are kept; a purely Chinese idea still gets English keyword queries from the literature
scout (and, if none can be derived, Orange searches with the terms it has rather than nothing). This
does not change what is sent: in the default `keywords_only` mode only the idea's keywords leave your
computer.

You can also edit `orange.toml` directly; it is the authoritative project configuration. Its JSON Schema
is `schemas/config/orange-toml.schema.json` in the Orange repository, so editors with TOML schema support
can validate it. The web
Settings page has a **Verification and questions** section for `points.verify_mode`, `verify_depth`,
`ask_policy`, `revise_after_review` (with the honest depth hint and a pointer to the privacy modes) and
`explore.use_my_reasons`; **What the explorers are told**, below them, shows the text at any time. Download
mirrors (`mirrors.*`) are app settings; see [1.1 Mirrors](#11-mirrors-mainland-china). Update settings
(`updates.*`: channel, automatic checks, reminders) are app settings too; see 16.5. The web Settings page
has them under **Updates**: the installed version, the release channel, "Check for new versions
automatically" (off by default), reminders, the result of the last check and a **Check now** button (not in demo mode). When a
newer version is known, it shows its release notes and the command to run in a terminal; the web UI never
installs anything.

### 12.1 Privacy: where your data goes

Orange sends no usage statistics and has no server of its own to send anything to. Everything that can
contact something outside your computer is listed, with the hosts, what is sent and when:

```sh
orange privacy dataflow          # this project (models per role, literature services, full-text downloads, venue data, update checks …)
orange privacy dataflow --all    # also roles that have no model
```

The web shows the same under Settings → Privacy. By default literature services receive only a few
keywords (`literature.external_search = keywords_only`).

**Your reasons for ratings and archived points**, and the works you named as existing. An exploration sends them to
the model of the role "explorer", once per explorer and round (section 7). Literature services do not get them. But an
idea proposed after reading them can reflect them, and the keywords of an idea are searched. The prompt tells the model
not to copy your words; Orange cannot guarantee that it obeys. After "do not pass on", or with the switch off, the sentences stay in the project
files, in the version history and in an `orange export`, also after you delete the point.
"Do not pass on" and the switch are about explorations only: when you talk about a research point in the chat, the chat
model can still read its archive reason. It does not get the reasons of your ratings or the works you named.
A rollback (16.3) restores the settings and choices of that time: anything you held back or switched off since
is undone, so look at the text again before the next exploration.
If you keep your own version of an explorer prompt in `.orange/prompts`, add `researcher_notes` to its
`variables` and a line `{{ researcher_notes }}` to its text. Without them Orange skips your version and uses its own.
`orange doctor` names every prompt of yours that Orange does not use, and why.

Two project modes restrict where prompts may go:

- `privacy.local_models_only = true`: only models on this computer or on a server you marked as your
  own (4.4);
- `privacy.zdr_only = true`: additionally cloud providers you marked as having a zero-data-retention
  agreement: `orange provider zdr deepseek` (undo with `--off`; web: the provider's "Mark zero data
  retention" button). This is your statement about your account; Orange cannot verify it. The
  provider table shows training use, whether the vendor specifies a retention period and the date
  checked. Follow the source link for the policy wording.

A role whose models are all refused stops with an error instead of using another model; fallbacks
that are refused are skipped. Before you turn a mode on, the web settings show which roles would be
left without a model.

Crash reports are off by default. When enabled, the data-flow panel labels them “Stays on this computer”. With `orange config set --app telemetry.crash_reports true` an
unexpected error writes a small report to `~/.orange/crash-reports/` — error type, code location and
versions only, never prompts, points, papers, literature or paths. Nothing is sent: look at them with
`orange privacy crash-reports list` / `show ID`, delete them with `orange privacy crash-reports clear`
(web: Settings → Privacy), and attach one to a bug report yourself if you like.

### 12.2 What the chat agent may do: permissions

The chat agent works with tools: it reads your points, adds points, edits a card, queues verification
or starts an exploration. Background jobs never use these settings (they keep their fixed tools and ask
in the inbox). Choose a mode:

| Mode | The chat agent … |
|---|---|
| `default` | adds points and queues verification; asks before editing a card and before starting work that spends money |
| `accept_edits` | also edits cards without asking; still asks before spending money |
| `read_only` | only reads; every tool that changes something is refused |
| `bypass` | asks nothing (budget limits and deny rules still hold) |

```sh
orange permissions show                       # mode, rules, and each tool's decision
orange permissions mode accept_edits --app    # set the default for all projects
orange permissions rule add start_exploration deny
orange permissions rule add update_point ask --resource "P00*"
orange permissions rule remove 1
orange permissions reviewer auto_review --app # or: user
```

A rule names a tool, a group (`group:points`) or `*`, and optionally what the call acts on (a point id
or pattern, `new`, `explore`). Rules apply before the mode; when several match, deny beats ask and ask
beats allow. A rule with an unknown tool name is refused; if one reaches the configuration anyway,
every tool that changes something is refused until it is fixed.

By default, even a shared project's `orange.toml` can only tighten your app permissions. The stricter
mode wins, from `read_only` through `default`, `accept_edits` and `bypass`. Project deny and ask
rules apply. Project allow rules are ignored. A project can require your approval, and can request
automatic review only if your app already uses it. Settings and `orange permissions show` list
ignored settings, as do the commands that edit project permissions. To let all projects relax these
settings, enable **Let projects relax permissions** under **All projects (default)** or run
`orange config set --app permissions.project_may_relax true`. Projects can then override the mode
and reviewer and add allow rules. App rules still apply. The decision for adding a point uses
the resource `new`, and the decision for starting an exploration uses `explore`.

When the agent needs approval, the chat shows an approval card. With `auto_review` a model of the
`approval_reviewer` role decides first; when it cannot decide (no model set, budget used up, a
privacy mode refuses it, an error), the request comes to you — nothing runs without an approval. The
web has the same under Settings → Agent permissions.

When the agent wants to start an exploration, the card also says about how many research points the explorers
are told your opinion, with the text and **Not this time** (section 7). An exploration that started without
showing you a card (`bypass`, an allow rule or the automatic review) does not pass your reasons on.

### 12.3 Collaboration styles: how much Orange does on its own

There is no single "autonomy" switch; four settings together decide how often Orange stops for you.
Typical combinations:

| Style | Settings |
|---|---|
| **Full auto** — Orange explores, verifies and only stops for what it must not decide | `points.verify_mode auto`, `points.ask_policy balanced`, permission mode `accept_edits` (or `bypass`) with `permissions.approvals_reviewer auto_review` |
| **Gates only** — you choose what gets verified; Orange works in between | `points.verify_mode manual` (you run `orange point verify`), `points.ask_policy balanced`, permission mode `default` |
| **Co-pilot** — Orange asks about every gap and before every change | `points.ask_policy strict` (no assumptions: every gap becomes a question), permission mode `default` or `read_only`, approvals by you (`orange permissions reviewer user`) |

In every style some stops stay: questions in categories Orange never assumes (hypothesis, metric,
dataset, venue, budget, ethics) wait for you in the inbox, the writing job asks you to confirm the
outline, the citation gate holds, and a job pauses when it reaches a budget limit (`budget.*`, 10).
Background jobs never wait for an approval card: they ask in the inbox, and only the point or direction
the question is about waits.

## 13. Knowledge base, briefing and skills

```sh
orange kb add ./my-kbpack               # a folder with kbpack.toml; --scope user for all projects
orange kb add notes.md papers/          # Markdown, text and PDF files and folders (--subdir, --overwrite)
orange kb list
orange kb status                        # the index, the embedding and reranking models, the last indexing
orange kb refresh                       # index changes now (--rebuild: from scratch; --wait: wait for it)
orange skill add ./my-skill             # a folder with SKILL.md
orange skill list                       # by layer: built-in, user, project (marks copied built-ins that changed)
orange skill override novelty-check --scope user   # copy a built-in so you can edit it (--overwrite follows an update)
orange skill diff novelty-check         # copy → built-in now (--upstream: what changed in the built-in since you copied it)
orange skill keep novelty-check         # keep your copy after reviewing an update
orange skill check                      # the copied built-ins that need review after an upgrade
orange skill confirm my-runner          # confirm a skill's scripts (--revoke withdraws it; --yes skips the prompt)
```

- The files in the project's `knowledge/` folder (and in `~/.orange/knowledge` for all projects) are
  **indexed automatically**: while the server runs, Orange looks for changes every few seconds. To turn
  this off for a project, `orange config set kb.watch false`; then run `orange kb refresh` after a
  change. Upgrading a knowledge pack: `orange kb add ./my-kbpack --replace`. If indexing fails (for
  example the disk is full), Orange tries again after 30 seconds, then waits twice as long after each
  failure (up to an hour); a change to the folder is tried at once. Files in `data/raw/` are data, not
  knowledge: they are not indexed.
- The agents search the knowledge base in two ways: by words and meaning (meaning needs the
  embedding model of 4.5), and **exactly**, for a phrase, a symbol or a number, as grep does. Each
  exploration round also gives the explorers the passages that best match the direction.
- **Full texts of your references** that you fetched with `orange ref fetch` (15.6) are searched too,
  as their own layer ("References" in `orange kb status`): the agents can quote what a cited paper
  actually says. You never add files there yourself; the layer is refreshed automatically after a
  fetch.
- **Hidden text in PDFs is removed** before indexing, as in the self-check (15.3): white or tiny text,
  text outside the page or covered by a figure cannot slip instructions to the agents. `orange kb
  status` counts the files that had some (column "Hidden text"). PDFs indexed by an earlier version are
  read again once. With MinerU installed (§1.2) this still holds: pages with hidden text, and the pages
  next to them, are read with the built-in reader, and a PDF the built-in reader cannot check (encrypted,
  damaged) is not indexed even if MinerU could read it. Text MinerU recognises in a scanned page (an
  image) is what the image shows.
- **`ORANGE.md`** in the project folder is the briefing for every agent: what the project is about,
  the terms you use, what to avoid. (`AGENTS.md` is read instead when `ORANGE.md` is missing, empty or
  still the template `orange init` wrote — for example in an existing repository that already has an
  `AGENTS.md`.) Notes for all your projects go in `~/.orange/memory/` as Markdown or text files. The
  agents read both as background, not as orders, from the next call on; long files are cut (8000
  characters for `ORANGE.md`, 4000 for the memory folder). The simulated reviewers of someone else's
  manuscript (15.4) do not read them. Orange never follows a symbolic link here: an `ORANGE.md`,
  `AGENTS.md` or memory note that is a link is skipped, so a cloned repository cannot make the agents
  read (and send to the model provider) a file outside the project.
- Which briefing (by its hash) and which skill versions went into each background call is recorded
  with that call in the project's event log (the `budget.charged` entry), next to its model and cost.
- **Skills** whose `SKILL.md` names a stage (`metadata.orange.stage`: `explore`, `verify`, `venue`,
  `writing` or `reviewing`) go to the background agents of that stage: your project and user skills in
  full, the built-in ones when the agent asks for them. A skill with `metadata.orange.languages` (such
  as the built-in zh–en academic glossary) applies to every agent that writes in that language.
- **Built-in skills** (`orange skill list` shows them all, with a short description). Besides Orange's own
  (`research-point-card`, `novelty-check`, `venue-fit-review`, the zh–en glossary) and the ones ported
  from EvoSkills (`idea-tournament`, `adversarial-self-review`, `rebuttal-planning` …), three skills
  help with thinking, not with running anything:
  - `research-brainstorming` (stage `explore`): ten ways to look for a research direction — problem
    first or solution first, the abstraction ladder, tensions, ideas from a neighbouring field, "what
    changed", where methods fail, … — with a diverge, converge and refine workflow;
  - `creative-research-thinking` (stage `explore`): eight creativity frameworks — combining distant
    fields, restating the problem, structural analogies, relaxing or tightening constraints, negating
    assumptions, … — for genuinely new angles;
  - `claim-appraisal` (stage `verify`): does the evidence support the claim — design, leakage,
    unequal baselines, multiple comparisons, biases and fallacies — written as a critique with
    concrete remedies.

  The first two are ported from Orchestra Research's AI-Research-SKILLs, the third from K-Dense's
  Scientific Agent Skills (both MIT; each skill folder holds the license). Orange added its rules on
  top: cite only papers a literature search returned, never invent numbers, ask you about goals,
  constraints and the venue, write kept ideas as research-point cards for the novelty check and the
  judges, and never change a point's scores. Ask in the chat ("brainstorm directions with the
  creative-research-thinking skill") or let the agents pick them up.
- **Editing a built-in skill**: copy it first — `orange skill override <name> --scope user` (your skills)
  or `--scope project` (this project), or **Copy to my skills** / **Copy to this project** in web
  Settings → Skills. Your copy then replaces the built-in, and Orange records the version you copied
  from. When a later Orange version changes that built-in, Orange shows you the differences: `orange
  skill diff <name>` (and `--upstream` for what changed in the built-in since you copied it), or **Show
  changes** in the web. You then either follow the update (`orange skill override <name> --overwrite`,
  or **Take the new built-in version** — Orange always asks first, and warns that your edits will be
  lost if you made any) or keep your copy (`orange skill keep <name>`, or **Keep my copy**). `orange
  skill check` and the Settings banner list the copies that need review; `orange migrate` (run by
  `orange self update`) and `orange doctor` report them too. A built-in that no longer ships with
  Orange cannot be followed; your copy stays in use — delete its folder if you no longer need it.
- **Skills with scripts** need your confirmation before they are ever run, and Orange never runs them
  automatically. `orange skill confirm <name>` (or **Review scripts** in the web) lists the script
  files and asks you to confirm exactly those files; the confirmation is bound to their checksum, so
  any later change needs a new one. `--revoke` (or **Withdraw confirmation**) withdraws it. The consent
  is stored in your Orange home, never in the skill folder (a cloned project cannot confirm its own
  scripts).

PDFs set in **Chinese, Japanese or Korean fonts without a Unicode map** — such as the Fandol fonts that
ctex uses on Linux — are read through Adobe's character tables, as PDF readers do, so the knowledge base
indexes their real text. Glyphs Orange still cannot read (a font that gives no Unicode at all) are
indexed as “�”, never as made-up characters, and the refresh reports the file as **partly unreadable**
with the fonts and pages: searches cannot find what those places say, so read them in the PDF.

With the optional **MinerU** component installed (§1.2), the knowledge base reads PDFs with layout
analysis instead: reading order, formulas as LaTeX, tables and scanned pages — except on pages with
hidden text and the pages next to them, which keep the built-in reader's visible text (see above). With
**GROBID** it also takes a paper's title from GROBID when the PDF has no usable title of its own and
GROBID's title is visible on the first page.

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

Orange does not run experiments. This is a design decision: you run them on your own computer or
servers. What Orange does: it knows the servers you compute on, checks that it can reach them, and imports the results you computed there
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
orange run import ~/Downloads/sweep/* --point P0007                       # several folders, one run each
orange run list
orange run show R0001
orange run mark R0001 for_paper
orange run mark R0002 void --reason "test split leaked into training"
```

What the folder may contain:

| File | Content |
|---|---|
| `run.json` | provenance: `git_commit`, `git_dirty` (+ `git_dirty_sha256`), `config_sha256`, `env_lock` (`{path, sha256}`), `data_manifest_sha256`, `seeds` (or `seed`), `hardware`, `started_at`, `ended_at`, `exit_code`, `cost`, `argv`, `labels` (with an experiment plan: `plan` and `dataset`, see 8.4); other keys are kept as they are; `contract_sha256` (the checksum of the plan) is accepted but not needed |
| `metrics.jsonl` | one JSON object per line: `{"name": "bleu", "value": 31.5, "split": "test", "seed": 7, "step": 200}` or `{"step": 200, "loss": 0.31, "acc": 0.92}` |
| `metrics.json` | final values: `{"acc": 0.93}` or `{"acc": {"value": 0.93, "split": "test"}}` |
| `stdout.log`, `stderr.log`, `cmd.sh` | logs and the command line |
| `artifacts/…` and anything else | stored under `artifacts/` |

A small helper for the end of a training script. Call it in your code's git repository with the run's
folder; it fills in every field a **complete** run needs. Give `started` in Unix seconds: call `time.time()` when the run
begins (`time.perf_counter()` is no date). `plan` and `dataset` are the names from the experiment plan (8.4); leave them
out if you have none. `data/MANIFEST.sha256` is the project's data manifest, see 14.3:

```python
import hashlib, json, pathlib, platform, shutil, subprocess, sys, time

def write_run_json(folder: str, *, seed: int, started: float, config: str, env_lock: str = "uv.lock",
                   data_manifest: str = "data/MANIFEST.sha256", exit_code: int = 0,
                   plan: str = "", dataset: str = "") -> None:
    git = lambda *a: subprocess.run(["git", *a], capture_output=True, check=True).stdout
    sha = lambda data: hashlib.sha256(data).hexdigest()
    file_sha = lambda path: sha(pathlib.Path(path).read_bytes())
    dirty = bool(git("status", "--porcelain").strip())
    out = pathlib.Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(env_lock, out)  # the reproduction package takes the lock file from here
    record = {
        "git_commit": git("rev-parse", "HEAD").decode().strip(),
        "git_dirty": dirty, "git_dirty_sha256": sha(git("diff", "HEAD")) if dirty else None,
        "config_sha256": file_sha(config),
        "env_lock": {"path": pathlib.Path(env_lock).name, "sha256": file_sha(env_lock)},
        "data_manifest_sha256": file_sha(data_manifest),
        "seed": seed, "argv": sys.argv, "started_at": started, "ended_at": time.time(),
        "exit_code": exit_code,
        "hardware": {"hostname": platform.node(), "os": platform.platform()},
        "labels": {k: v for k, v in {"plan": plan, "dataset": dataset}.items() if v},
    }
    (out / "run.json").write_text(json.dumps(record, indent=2))
```

- If you write `run.json` yourself, give `started_at` in Unix seconds or as a time with its zone, such as
  `2027-01-02T09:00:00+08:00`. Orange reads a time without a zone as UTC. It says so when it imports the run, and also
  when the time has no minutes, lies before the year 2000 or is later than the import (often a local time with a `Z`).
- With several folders, one that cannot be imported does not stop the others. It is listed at the end, and the command
  then ends with an error code. With `--title` they all go into that one new experiment. The import says which folder
  became which run; `orange run list` and the Experiments page show it later.
- A `run.json` with a syntax error does not stop the import, but the run has no seed, times or labels then. Orange says so:
  repair the file, import the folder again, and void this run.
- For a point with a locked experiment plan, runs go into the experiment of the plan unless you name another one. Orange
  then says what each run is in the plan and which results are still missing.
- Put your run folders in `.gitignore`, otherwise they count as uncommitted changes. Commit new code files
  (or at least `git add` them) before the run: `git diff HEAD` does not see files git does not know.
- The folder is copied into `experiments/E0001-<title>/runs/R0001/`; your original is not changed.
  The metric values go to `results/ledger.jsonl`: one entry per metric (and split / seed), the
  final value from `metrics.json`, otherwise the last value logged. The ledger is only ever
  appended to by Orange; do not edit it by hand.
- If provenance fields are missing, the import still works and the run is marked **partial**;
  `orange run show` lists what is missing. Complete provenance is what makes a number reproducible.
  Complete means: commit, clean tree or the hash of the uncommitted changes, config, environment lock,
  data manifest, seeds, hardware, start and end time, exit code.
- If `run.json` names no environment lock but the folder holds exactly one (`uv.lock`, `pixi.lock`,
  `poetry.lock`, `conda-lock.yml`, `Manifest.toml` …, or a `requirements.txt` in which every package is
  pinned), Orange records it and says so. What `run.json` says is never changed. Name any other file,
  such as `environment.yml`, in `env_lock` yourself.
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
- **In the web: the Experiments page** (`Experiments` in the navigation). It lists the runs with their
  status, mark, main metrics, seeds, duration, cost and provenance (complete / partial, the missing
  fields in the badge's tooltip). Filter by experiment, research point, mark and status — the filters
  stay in the URL, so other pages can link to them. Tick 2–8 runs to **compare** their metrics in a table
  and **overlay their curves** (choose a metric and, when there are several, a split; one line per run
  and per seed; optional log y; a run without that curve is listed as "no curve logged"). Mark a run
  **for paper**, **remove** its mark, or **void** it (a reason is required; voiding is final — no paper
  can ever cite the run, and figures or tables showing it become invalid). **Import results…** imports a
  folder on the computer where Orange runs (a research point, a new or existing experiment, where it ran,
  labels, "mark for paper"; a new experiment without a title is named after the folder); if the files were already imported it offers to open the existing run or
  import a second copy anyway. After a successful import the new run opens. If there
  were warnings (a skipped link, a renamed file, partial provenance …) or the point has a locked experiment plan, the
  dialog stays open instead: it names the run and its experiment, lists the warnings, says what the run is in the plan
  and which results are still missing, and **Import another** takes the next folder. The page also lists the **experiments** and the **evidence ledger**
  (every imported value, oldest first, with its source file:line and whether it is citable). Each run
  links to its **run page**: facts (the folder it was imported from, started / ended / duration, exit code, cost, where it ran, seeds,
  labels, notes, command), **provenance** (each field with its value — commit and hashes shortened, the
  full value in the tooltip and a copy button — or "missing"; hardware; the data-manifest check),
  **metrics**, **curves**, **ledger entries** and **files**. A research point's page still shows its runs
  read-only, now linking to the run page and to Experiments filtered by the point.
- `orange run show` has a **Data** line: whether the run's `data_manifest_sha256` is the SHA-256 of the
  project's current `data/MANIFEST.sha256` (14.3) — "same data", "data changed since the run", "not recorded
  by the run". An import whose `run.json` records another manifest says so.

Imported results can be compared with the experiment plan of their point (8.4) and recorded as its experiment evidence
(8.3).

### 14.3 Datasets: where the data come from

Register the data your experiments use, with their source, licence and version. Orange keeps the files in
the project and their SHA-256 in a manifest, so a reader can check that a result was computed on the data
the paper names.

```sh
orange data import ~/Downloads/mnist --name MNIST --license CC-BY-SA-3.0 --version 1998 \
    --source http://yann.lecun.com/exdb/mnist/ --citation lecun1998
orange data import ~/work/mnist-normalised --name "MNIST normalised" --processed
orange data register data/processed/features --name "Features v2"   # already under data/
orange data list
orange data show D0001
orange data edit D0001 --license CC-BY-SA-3.0
orange data rehash D0001          # after you changed files under data/processed/
orange data manifest              # data/MANIFEST.sha256 against the files; --refresh rewrites it
orange data manifest --check      # read the files never checked on this computer (see below)
orange data remove D0002          # unregister; the files stay
```

- `import` **copies** a local file or folder into `data/raw/<name>/` (or `data/processed/<name>/` with
  `--processed`); your original is not changed. Orange never downloads data: `--source` is a note (a URL, a
  DOI or a description). Raw data are made read-only, so that nothing changes them by accident; processed
  data stay writable (run `orange data rehash` after you changed them).
- `data/MANIFEST.sha256` lists every file under `data/raw/` and `data/processed/` with its SHA-256, in the
  format `sha256sum` reads: `cd data && sha256sum -c MANIFEST.sha256` checks the data without Orange.
  `data/DATASHEET.md` describes each dataset (source, licence, version, citation, files, size). Both are
  rewritten by Orange; edit the datasets, not these files.
- The data files are **not** in the project's git history (`data/raw/` and `data/processed/` are in
  `.gitignore`; datasets can be large); the manifest and the datasheet are.
- A dataset without a licence is marked "licence unknown": check the licence before you publish anything
  made from it.
- Have your experiment record which data it used: put the SHA-256 of `data/MANIFEST.sha256` into the run's
  `run.json` as `data_manifest_sha256` (`sha256sum data/MANIFEST.sha256` gives it). `orange run show` then
  tells whether the data are still the same (14.2).
- Limits: 100 000 files and 64 GB per import, and 256 MB must stay free on the disk. Links, `.git` folders,
  files that are not regular files and hidden files and folders (names that start with a dot, such as
  `.gitattributes` or `.zenodo.json`; the manifest leaves them out too) are skipped and listed.
- Showing the datasets or the manifest never reads your data files: Orange compares sizes and dates with
  what it hashed before. After you copied the project to another computer (or deleted Orange's cache), the
  files are shown as **not checked on this computer** until you run `orange data manifest --check` (on the
  web: **Check files**), which reads each file once — with many GB of data that takes a while.
- `data/` may be a link to a folder on another disk; `data/raw/`, `data/processed/` and what is inside them
  must not be links.
- On the web, **Data & figures** (11) lists the datasets and the manifest and does the same: **Import
  dataset…** (a path on the computer where Orange runs), **Register existing…**, **Edit**, **Rehash**,
  **Unregister**, **Write manifest and datasheet** and **Check files**.

### 14.4 Figures and tables from the ledger

A paper's figures must come from code (15.1). Orange can draw simple charts and tables itself, straight
from the ledger, and records where every number came from.

```sh
orange figure chart --name acc-by-rank --metric acc --run R0001 --run R0002 --run R0003
orange figure chart --name lr-sweep --metric loss --kind line --x label:lr --split test --width 88
orange figure redraw lr-sweep.pdf --width 180      # the same values, another width
orange figure list                    # every image in results/figures/ and its provenance
orange figure show acc-by-rank.pdf
orange figure register loss.png --script analysis/plot_loss.py --run R0004   # a figure you plotted
orange figure register overview.pdf --author                               # a diagram you drew
orange table generate --name main --metric acc --metric f1 --run R0001 --run R0002 --paper W0001
orange table list
orange table show main
```

- `figure chart` writes `results/figures/<name>.pdf` (for the paper), an `.svg` preview, the chart's data
  (`.chart.json`) and its provenance (`.pdf.provenance.json`: the runs and ledger entries it shows). `bar`
  (default): one group per run (or per run label with `--x label:<key>`), one bar per metric; `line`: x is a
  numeric run label (`--x label:lr`). Several seeds give the mean with an error bar (±1 standard deviation).
  Without `--run`, the citable runs that have the metric are used (at most 40 runs, 6 metrics). If a metric has
  values for several splits, Orange asks you to choose one (`--split`). In a paper:
  `\includegraphics[width=\linewidth]{figures/<name>.pdf}`.
- `--width` is the width of the chart in the paper, 60 to 200 mm: 88 for one column of a two-column paper, 180 for both;
  without it, 127. Letters are drawn equally large at every width, so a chart drawn for the place where it stands is easy to
  read there. When the runs and names do not fit, Orange says how wide the chart must be at least.
- `figure redraw` draws a chart of Orange again with the values it shows; runs that you imported later stay out. Without
  `--width` the width stays. A chart whose file you changed, or that shows a run you marked void since, is not drawn again.
- A chart that several papers show changes in all of them. When they show it at different widths, draw a second one under another name.
- Charts have their font in the file. Those drawn by an older Orange do not; `orange figure redraw <name>.pdf` puts it in.
- Chart labels are plain ASCII: metric names that are not are shown as m1, m2 …;
  write titles and captions in another language in the paper itself.
- `figure register` records the provenance of an image you made (PDF, PNG or JPEG in `results/figures/`):
  the plotting script (its SHA-256 is recorded; `figure list` warns when it changed since) and the runs or
  ledger entries it plots, or `--author` for an illustration you drew. Images made with a generative model
  cannot be registered.
- `table generate` writes `results/tables/<name>.tex` (a plain `tabular`, one row per run and seed) and a
  `.csv`. Every cell is `\ov{…}` of one ledger entry, never a number Orange computed, so the table passes the
  number check. With `--paper` the table is also copied into that paper (`papers/W0001-…/tables/<name>.tex`;
  every value must be one of the paper's values); include it with `\input{tables/<name>}`.
- Orange never overwrites a figure or table you made; its own charts and tables only with `--overwrite` or `figure redraw`.
- On the web, **Data & figures** (11) shows every figure's provenance status, a preview and, for an Orange
  chart, the plotted values with their ledger entries; **Chart from the ledger**, **Record provenance…** and
  **Table from the ledger** do what the commands above do.

### 14.5 Reproduction package

```sh
orange repro export --paper W0001                  # everything behind one paper
orange repro export --run R0001 --run R0002 --zip  # chosen runs, as a .zip
orange repro export --paper W0001 --out ~/Desktop/repro-W0001 --no-code
orange repro export --paper W0001 --no-plan        # without the experiment plan
```

A reproduction package is what someone needs to rerun your experiments: per run its `run.json`, command line,
metrics, logs and ledger values; per experiment its plan (`contract.yaml`, 8.4), configurations, environment lock and — when the
experiment's `code/` is a git repository that has the run's commit — a snapshot of that commit's files as
stored in git (Orange reads them from git itself and runs none of the repository's filters, so a Git LFS file
stays a pointer; `--no-code` leaves the snapshot out); the dataset registry with `MANIFEST.sha256` and `DATASHEET.md`; for a paper also its
values, build record and the figures and tables it includes with their provenance and plotting scripts. A
`README.md` explains how to reproduce each run and says honestly what is missing (incomplete provenance, data
that changed since a run, files changed since the import, code that could not be included). `manifest.json`
and `CHECKSUMS.sha256` (`sha256sum -c CHECKSUMS.sha256`) describe and check the package.

- With `--paper`, the runs are those whose values the paper uses (`\ov{…}`) plus those behind its figures and
  tables. Void runs are never included.
- Each run's environment lock is included and checked against the SHA-256 the run recorded. Among the files imported
  with the run any name counts; elsewhere in the project it must look like a lock (`uv.lock`, `*.lock`,
  `requirements*.txt` …). The README names the file for each run and says when it differs or was not found. Hidden files and
  folders (such as `.env` or `.aws/`), the folders that are never shared and files over 5 MiB are never included.
- The experiment plan of the research point goes in with every version, as you locked it; changes that somebody made in
  `contract.yaml` do not. The README lists the versions with their dates and says for each run which one was in force when
  it started, by the time in `run.json`, and whether you left the run out of the plan. Others can see that the times fit;
  the order is not proven by that. For a point without a plan in Orange, a `contract.yaml` in the folder of the experiment
  goes in, and the README says that it was not locked in Orange.
  The plan holds your hypothesis, your notes and the budget, which others will read then. `--no-plan` leaves it out; on the
  web, untick **Include the experiment plan, all versions (hypothesis, notes, budget)**.
- **The data files themselves are not included**, nor large artifacts (checkpoints; they are listed with size and
  SHA-256) or the PDFs of your library: share data where their licence allows and point to them in the README.
- The package goes to `results/repro/` (not in git) unless you give `--out`; Orange never overwrites an existing
  folder or file.
- On the web: **Export reproduction package** on a paper's page, or **Reproduction package** on **Data &
  figures** for a paper or chosen runs; a zip can then be downloaded.

## 15. Writing package

Orange keeps **paper projects** with the checks a paper must pass (15.1) and can draft a paper with
its **writing job** (15.2): an outline you confirm, then the sections, every citation verified and
every result number taken from the evidence ledger. When a research point is ready to be written up,
you can also export a **writing package**: a folder, or one zip, with everything a paper needs from
Orange and nothing it must not contain. You, a co-author or another writing tool start from it.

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
| `outline.md` | an outline for the paper type (empirical, or theoretical when nothing is experimental), following the built-in paper-drafting skill; open items stay as visible TODOs. Open objections of the reasoning check stand first, under “To fix before writing” |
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

### 15.1 Paper projects: ledger values, number check, citation gate, safe build

A paper project is a folder `papers/W0001-<venue>/` that you write in (LaTeX). Orange creates the
skeleton, prints numbers from the evidence ledger, checks every number and every citation, and builds
the PDF safely.

```sh
orange paper new "Graph transfer for molecules" --type empirical --venue venue/neurips \
  -p P0007 -e E0001 -a "Ada Lovelace"          # → papers/W0001-neurips/
orange paper show W1                            # status, files, what you can do next
orange paper values W1                          # orange-values.tex from the ledger: the keys you may use
orange paper lint-numbers W1                    # numbers not taken from the ledger (also: orange lint-numbers W1)
orange paper cite-check W1                      # the citation gate; writes library.bib (re-checks retractions first)
orange paper build W1                           # checks, then LaTeX → papers/W0001-neurips/build/main.pdf
orange paper format W1                          # pages against the limit; options change venue, template, limit, short title, author names
orange template add iclr2027.zip                # a journal's or conference's official template, from the publisher's zip
orange paper export-word W1                     # the same checks, then Word → papers/W0001-neurips/export/W0001.docx (one-way)
orange paper mark W1 confirm-outline            # after you filled in outline.md
orange paper mark W1 submittable                # only when every check passes
```

- **Types and languages.** `--type empirical | survey | theory | position` sets the default sections
  (papers without experiments are fine). `--paper-lang en | zh-CN` (default: the project's
  `paper_language`) picks the template: `article-en` (pdfLaTeX) or `article-zh-cn` (XeLaTeX + ctex,
  references in GB/T 7714-2015). `--template` picks another one: add the
  official template of a journal or conference as described below.
  An English paper needs an English title for submission: Orange points it out when the title is Chinese
  (you can go on; change `title` in `paper.toml` any time, the next build uses it). Chinese names and words
  in an English paper are printed (normal weight also in headings); a rare character the font lacks stops
  the build and is named, with its place. Inside a formula, put Chinese text in `\text{…}`, as in `$L_{\text{训练}}$`.
- **Files.** You edit `paper.toml` (title, authors, points, experiments, runs, sections, value
  formats), `outline.md` and `sections/*.tex`. `main.tex`, `orange-values.tex`, `library.bib` and
  `disclosure.tex` are generated: they say so in their first line and are rewritten. `build/` stays
  out of git.
- **No links in the paper folder.** If a file of the paper — `outline.md`, a section, a generated
  file, `ai-use.jsonl` — is a symbolic link (a cloned or shared repository keeps them), or a folder of
  the paper leads outside it, Orange neither reads nor writes through it: it says "… is a link" and
  stops (the writing job refuses to start), so a link can never hand another file of yours to a model
  or let Orange overwrite a file elsewhere. Replace the link with the file itself. The web marks such
  a section "A link: not read". The folders Orange fills itself — `reviews/` (the self-check rounds)
  and `reports/` (the job reports) — may not be links at all, not even to another folder of the paper:
  a writing or self-check job refuses to start, and a self-check round or report is never written
  into or read from such a folder (the paper then shows no self-check rounds). The build follows the
  same rule: a section, or a file a section `\input`s, that is a link is an error of the build ("… is
  a link"), even when it points to another file of the paper — the same files the writing job and the
  section view refuse.
- **The outline comes first.** `paper new` writes `outline.md` as a template (headings and
  placeholders). `confirm-outline` refuses the file while it is empty or still that template: fill it in
  first, or let the writing job propose one (15.2).
- **Who the authors are.** Each entry of `authors` in `paper.toml` is one person, with these keys: `name = "Ada Lovelace"`,
  `affiliation = "Example University"`, `email = "ada@example.org"`, `orcid = "0000-0002-1825-0097"` and `corresponding = true` (the corresponding
  author). Only `name` is required. Many official templates of journals print the affiliation and the e-mail address. For a new paper you can give
  all at once, `-a "Ada Lovelace <ada@example.org> (Example University)"`: Orange puts the address and the affiliation where they belong. The affiliation
  needs the address before it: "Li Wei (李伟)" is a name, so without an address write the affiliation into `paper.toml`.
- **Authors are people.** Orange and language models can never be authors: such names are refused
  in `paper new` and in `paper.toml`.
- **Numbers come from the ledger.** Write a result as `\ov{R0003.acc.s3}` (number and unit) or
  `\ovn{…}` (number only). The keys come from runs of the paper's points and experiments that are
  marked "for paper" (14.2), plus unmarked runs you list in `paper.toml` `runs`; void runs never.
  Precision, unit and scale per key go into `paper.toml` (`[values."R0003.acc.s3"] precision = 1`).
  An unknown key stops the build. A number you assert yourself (a hyperparameter, say) is written
  `\orangeraw{0.001}`; the check lists those separately. `lint-numbers` reports every other number,
  with file, line and column (every build shows them as warnings, too); years, "Section 3"-style
  references (the word must stand on its own: "baseline 72.4" is reported), names such as GPT-4 and
  labels such as (1) are fine, and in formulas only integers 0–10 and integer sub- and superscripts
  are. Numbers that end up printed are checked wherever they are: `\item[…]` labels, `\setcounter`,
  `\tag{…}` (except whole equation numbers), footnote marks, default values of `\newcommand`.
- **Citations** are written only as `[@citekey]` (`[@a; @b]`, `[@a, p. 12]`) with keys of verified
  entries of `references/library.json`. After the comma only a page or a part may follow (`p. 12`,
  `pp. 3–5`, `sec. 3.2`, `第 3 页`); anything else is a malformed citation. Unknown, unverified and
  retracted keys and any typed citation command (`\cite`, `\citep`, `\citetalias`, `\textcites` …)
  are errors; entries whose retraction status is unknown are warnings. `\todo{…}` marks a missing
  citation while drafting; it blocks "ready to submit". Add the works you want to cite with
  `orange ref add` (15.6). `cite-check` first asks again whether the cited works were retracted
  (those not checked in the last day; only their DOIs are sent), so a paper retracted after you added
  it is caught here; `--no-retraction-check` skips that when you are offline.
- **How a reference is verified.** Orange looks the claimed DOI, arXiv id, PubMed id (`pmid:…`), dblp
  key or title up in the project's literature sources and checks title, authors and year. A DOI that
  Crossref and OpenAlex do not know is asked at doi.org; when DataCite registered it (Zenodo, figshare,
  Dryad, software and data), DataCite's record is checked. A DOI that only an aggregator reported
  (OpenAlex, Europe PMC, Semantic Scholar, dblp) is confirmed at its registry first
  (`literature.doi_cross_check`, on by default): a DOI that no agency registered, or that is registered
  for another work, fails the reference that cites it ("Check the DOI"), and is left out of a work found
  by its title. When the registry cannot be reached, verify again later. An OpenReview id
  (`openreview:…`) can only be checked together with the paper's title (OpenReview does not answer
  look-ups by id without an account); citing the published or arXiv version is better. An id that none
  of the project's sources can look up (a PubMed id without `europepmc`) is reported as "can only be
  checked on …", not as missing: add that source, or cite another identifier.
- **Safe build.** Before LaTeX runs, Orange refuses section text that could read or write files or
  run programs (`\write18`, `\input{/etc/…}`, `\catcode`, `\directlua`, `\string` …), checks the
  citations and that every figure has a `.provenance.json` saying it was produced by code from named
  ledger entries or runs (figures made by a generative model are refused). Environments are limited
  to the usual ones (`figure`, `table`, `tabular`, `itemize`, `equation`, `align`, `theorem` …), ones
  your template lists in `template.toml` (`environments`) and ones you define with `\newenvironment`
  or `\newtheorem`. LaTeX then runs without shell escape, with a time limit (`--timeout`, default
  180 s), and Orange checks which files TeX read and wrote in every pass, and — before they run —
  which files BibTeX, biber and the PDF converter of XeLaTeX (xdvipdfmx) would read: anything outside
  the build folder and the TeX installation stops the build and deletes its files, and so does a
  record of a pass that Orange cannot check. Orange uses TeX
  Live on this computer, else the TeX Live Docker image (`orange component install texlive`, §1.2;
  a build never downloads it). Tectonic is recognized but not used: it cannot show which files it read; to build
  without installing TeX, use the Docker image. `orange doctor` shows which TeX engine paper builds will use, and
  tells you when something is missing (no TeX, the Docker image not installed, biber installed but not starting —
  Chinese papers then use the `gbt7714` BibTeX style instead of biblatex). Errors and warnings
  are shown with file and line. On Ubuntu or Debian these packages are enough (the set Orange's own
  tests compile with): `sudo apt install --no-install-recommends latexmk texlive-latex-extra lmodern`,
  and for papers in Chinese also `texlive-xetex texlive-lang-chinese texlive-bibtex-extra`; for Chinese
  (CJK) characters in an English paper also
  `latex-cjk-common latex-cjk-chinese-arphic-gbsn00lp latex-cjk-chinese-arphic-bsmi00lp`; for a venue's template
  that builds on a class of TeX Live (IEEE, ACM, Elsevier, LNCS, ...) also `texlive-publishers cm-super`.
- **What the last build looks like.** After a build, Orange says how many pages the main text has (with its
  figures and tables; without acknowledgements, AI-use statement, references and appendix), where the text
  ends, and what to look at, each with its name and its place in the section file (the name of the venue is in the language of the project):
  `Table 2 “Runtime of all variants” sticks out 14.1 mm past its column or the page`. It names everything that TeX
  reports as sticking out by 1 mm or more, figures and tables that are taller than the page, a title block with more authors than it has room for, text in a PDF figure that is
  printed smaller than 6 pt, pictures (PNG, JPEG) below 150 dpi as printed, and fonts that are not embedded or
  are Type 3, which some submission systems refuse. These are common values, not the rules of your venue.
  You need no target venue for this. In a paper with two columns, a table that does not fit into its column fits in `table*` (a figure in `figure*`), which uses both.
  The same is in `orange paper show W1` and on the paper's page (15.5). **Not checked**: overlaps, text inside
  PNG and JPEG pictures, pictures inside a PDF figure, tables made smaller with `\resizebox`, and wide things
  that you centre or move with `\centerline`, `\makebox` or negative space: TeX reports nothing for those, even
  when they run to the edge of the paper. A footnote on the last page of the main text that runs on to the next page is
  not counted. When the next section has no heading and begins a page with a figure or table at the top, the main text
  can be counted one page too long. Look through the PDF yourself before you submit.
  When the text in a chart that Orange drew is too small, or its font is missing, **Draw it 88 mm wide** on the paper's page
  (or the command that `orange paper show` prints) draws the chart again as wide as the paper shows it, with the same values; then build again.
  For this the paper must give the chart a width, as in `\includegraphics[width=\linewidth]{…}`; for one with `scale=` or `height=` Orange says what to write first.
  A chart printed narrower than 52 mm stays too small, and one with many runs needs more: give it more room (in a two-column paper across both columns, `figure*`), or draw it with fewer runs.
  When other papers show the same chart, Orange names them: it changes there, too. After a finished self-check, a new drawing counts as a change of the paper: **Accept the round for the current text** (15.3) costs nothing.
- **The page limit.** A limit counts pages in the venue's own format. Orange's two general templates set the text in
  another size and on another width, so with them it names the limit beside your pages and says "Not compared".
  It compares once the paper uses the venue's official template, which you add yourself (next point).
  ```sh
  orange paper format W1                          # show: pages, limit, what was compared
  orange paper format W1 --venue venue/iclr       # also takes the venue's official template, when you have one
  orange paper format W1 --template my-conf --page-limit 10 --counts main_text
  orange paper format W1 --page-limit none        # back to the limit in the venue's profile
  ```
  These change `paper.toml` and nothing else; your comments in it stay, and your text is not touched. Build again
  afterwards. A **limit of your own** goes before the one of the profile, and works without a venue too, with any
  template of your own. `--counts` says what it counts: `main_text` (with its figures and tables), `with_references` or
  `all`; without it the limit counts as the venue's profile says, else the main text. In the file: `[format]`,
  `page_limit = 10`, `page_limit_counts = "main_text"` (the second line only together with the first), `short_title = "…"`, `names = "omit"`.
  The profiles of ICLR and NeurIPS say what their limit counts; ICLR does not count an ethics and a reproducibility
  section at the end of the text, and Orange leaves them out, as long as no other section comes after them. When a
  profile does not say what its limit counts, Orange says "over" or "within" only when that is true either way; you can add it in
  your own profile (5.2).
- **Official templates.** Orange brings no template of a publisher along and downloads none: save the `.zip` from the venue's
  author page yourself, then add it. Add only files from the venue's own site: a template is program code that is run on
  your computer, and a copy that somebody passed on may have been changed. You need no target venue for that.
  ```sh
  orange template add iclr2027.zip --venue venue/iclr       # a folder works too; --name gives it a name of your choice
  orange template list                            # all templates, and whether their sample builds
  orange paper format W1 --template iclr-2027     # use it; new papers for the venue take it by themselves
  orange template update iclr-2027 --try          # try it again, after a repair or an update of TeX Live
  orange template remove iclr-2027
  ```
  In the web UI: **Papers → Paper templates…**, or the button **Add an official template…** on a paper's page, also without a venue.
  Orange takes the class and style files out of it, turns the publisher's sample paper into a template, and builds a small
  trial paper with it. The report says what the PDF of the trial holds (title, authors, abstract …), what is missing, and what you should look
  at: parts that only the sample mentions (a checklist, a statement), placeholders, where the template switches
  between the version for the reviewers and the final one, and lines of the sample whose text is printed in every paper (a made-up name
  in the page head, say): change or remove those in the template's `main.tex`, then try again. **Open the sample PDF and compare it with the publisher's**: Orange checks that
  the template works, not that it follows the venue's rules. When there are several sample papers, Orange asks which one fits (`--sample`):
  look at their options and reference styles, which is often all that differs (Elsevier's three, say). The report names the `main.tex` with its full path.
  A template whose trial does not build is kept, but no paper can use it; the report names the error and the file to repair.
  After any change to its files it has to be tried again: **Try again** under **Format** on the paper's page, or `orange template update ID --try`.
  Some classes print a made-up conference, date, ISBN or DOI of their own (ACM: "Conference'17, July 2017") until `main.tex` gives the real
  one; the report and every paper with the template say so.
  Say of which venue it is (`--venue`, or later `orange template update ID --venue venue/iclr`; `--no-venue` takes that back):
  only then are your pages compared with the venue's limit, and a new paper for this venue takes the template by itself, as does a
  paper whose template you left to Orange (`--template none`). Of two for the same venue, the one whose id comes last in the alphabet
  counts, so name them with the year. The id comes from the name (`orange template list` shows it): "ICLR 2027" is `iclr-2027`, and a name in Chinese
  becomes eight characters and the year, such as `3f0c1a7e-2027`, so that the later year of one journal still comes last. In `orange template` and `--template` the name works as well as the id.
  A template that you replace (`--replace`) stays the official one of the same venues.
- **Short title.** Some classes print the title in the page head, and "Title Suppressed Due to Excessive Length" when it is too
  long (ICML: "… Excessive Size"): Orange points that out. Give the paper a short title, with **Change…** or `orange paper format W1 --short-title "…"`. It is printed only when the
  publisher's sample shows a place for one.
- **Author names, for venues that review blind.** When the venue's profile says that its reviewers do not see the author names (ICLR and
  NeurIPS do), Orange leaves them out of the PDF: "Anonymous Authors" (in a Chinese paper 匿名作者) stands in their place, without affiliations and e-mail
  addresses, and the acknowledgements are not printed: a section of their own, listed in `paper.toml` as `acknowledgements` or
  `acknowledgments`. Those that you write inside another section are printed; Orange points them out. Without a venue, or when its profile does not say, the names are printed. You decide for
  each paper, with **Change…** or:
  ```sh
  orange paper format W1 --names omit             # leave them out, also without a venue; print: print them; auto: as the venue asks
  orange paper format W1 --names print            # the final version for a venue that reviews blind: print them all the same …
  orange paper accept-format W1 --gate names_printed --reason "final version"   # … and say why, once (else there is nothing to accept)
  ```
  When the names are left out, each build also searches the paper for them: full names in the usual forms ("A. Lovelace", "Lovelace, Ada"), e-mail addresses and
  ORCIDs in the text and the AI-use statement, in the PDF with its figures, in the properties of the PDF, and in the hidden data that its figures bring into it (metadata, private data of a drawing program,
  layer names). The file name and the author of a PDF figure stay out of the PDF. Every place is listed with
  its file and line and a few words around it, or with the page. These keep the paper from being ready to submit, until you change them or accept them with a reason;
  a place that comes later is asked about again. Links to an account (GitHub, for example) are only pointed out.
  A Chinese name of two characters is often an ordinary word as well (高峰, 方程). Inside other words it is only pointed out. Where it stands
  alone, next to a punctuation mark, a space or 和, 与, 及, Orange asks once whether it is the name or the word; your answer holds for the whole paper. In English text
  a sentence can look like a name: "… in Appendix B. Long sequences …" in a paper by Ben Long. Accept such a place.
  Citing your own work is fine. **Not searched for**: names in the reference list (nor in a figure that stands between the references), a family name alone, your affiliation,
  other spellings of a name (Jan Berg for Jan van der Berg), names inside PNG and JPEG pictures, and sentences such as "our earlier work [3]". Read the paper for these yourself, and remember what you
  upload next to the PDF: supplementary files, and your LaTeX files with their comments.
  If you print the names although the venue reviews blind, for the final version say, Orange asks for your reason once.
  Some official templates hide the names by themselves until a line in the template is changed. Orange then says so and names the line
  for the final version; it does not change it. **The Word file always prints the names and the acknowledgements.**
- **What official templates can and cannot do.** Tried with the classes of TeX Live (IEEEtran, elsarticle and cas, acmart, llncs,
  mnras) and with the style files of ICLR, ICML, ACL, AAAI and CVPR; not with NeurIPS, and not yet with the archives exactly as
  publishers offer them. ICML prints an affiliation and the e-mail address of the corresponding author: enter both, else
  their places stay empty. `corresponding = true` has no effect with IEEE's conference style, and where the report says that Orange cannot fill in the authors: write those into the template's `main.tex`
  yourself. A paper without names leaves them out again; look at its title block then, because the package authblk prints the word "immediate" when there is no author at all. The journal styles of IEEE, MNRAS and others that set the authors in one row
  print the address of the corresponding author only. With MNRAS write `\begin{figure}` without `[t]`: its class takes no position and prints the letters. ACL's title block has a fixed height: with many authors or long affiliations Orange says that it is too tall; leave out some e-mail addresses, or set a larger
  `\titlebox` in the template's `main.tex`. AAAI's style allows no Chinese characters, also not in a name. Templates that need biblatex or LuaLaTeX, and REVTeX and achemso, do not work. CCS concepts, highlights,
  checklists, biographies and an English title or abstract of a Chinese journal are not filled in; the report names them. Word templates and
  `.rar` or `.caj` files are not LaTeX templates, and Orange says so.
- **Where the files are.** The files of an official template belong to its publisher. They stay in `~/.orange/templates/` on this computer: Orange
  puts them into no export and no replication package. On another computer add the same `.zip` under the same name, and papers that
  use it go on as before. Your paper's `main.tex` starts like the publisher's sample, as every submission does. A template written by hand goes into the same
  folder, or for one project into its `.orange/templates/<id>/` (`docs/dev/WRITING.md` §5); that one does travel with the project, and into its exports.
- **After a new template, page limit or choice about the names** set this way, a finished self-check still counts: the reviewers read the text,
  and the text is the same. After a new venue it does not: they read the paper for the old one. When you
  change these lines in `paper.toml` by hand, the self-check is outdated as after any other change. So it is when you leave a template that is missing or damaged:
  Orange cannot compare then. Accept the last round for the current text (15.3); that costs nothing. Changing the files of an official template, its `main.tex` for the final version say, asks for a new build, not for a new self-check.
- **A template that is missing or damaged** (on another computer, say, or without a file that its `template.toml` lists
  under `files`) does not keep the paper from opening. Its page and `orange paper show W1` say what is wrong, and a writing job or a self-check does not start, so that no model is paid for a paper that
  cannot be built. When you change the files of a template, Orange asks for a new build, and a paper that was ready to submit
  goes back to "revising" with it.
- **The same sources give the same PDF.** Building unchanged sources again gives a byte-identical
  `build/main.pdf`, so a writing or self-check job that has to repeat a build (after a crash, say)
  still serves and reviews the PDF it recorded. For that, TeX takes every date from the time the paper
  project was created, not from the clock: the PDF's creation date is that time, and `\today` in a
  section prints the day the paper was created. If a section should show another date, write it out.
- **AI-use statement.** Orange writes a statement in the paper's language from its AI-use ledger
  (`ai-use.jsonl`) and puts it where the target venue asks: a section before the references, the
  acknowledgements, your method section (write `\orangedisclosure` there, in any section), and
  `submission/ai-disclosure.txt` for submission forms. Check it: Orange only knows its own use. If
  Orange recorded nothing and the venue requires a statement, Orange does not claim that no tool was
  used: write the statement yourself in `paper.toml`, `[disclosure] statement = "…"`; until then the
  paper shows a to-do note in its place.
- **Ready to submit** (`mark … submittable`) needs: an author, no unsourced number, no failing
  citation, a retraction check of every cited work with a DOI in the last 7 days (marking the paper
  makes one first; it fails only when Orange cannot reach Crossref or OpenAlex), no open `\todo`, safe
  sources and figures, a readable venue profile when `paper.toml` names a `venue` (an unreadable profile
  also blocks writing and self-check revision), compliance with the venue's ban on AI-written text (if
  `ai_text_allowed` is false and Orange wrote or revised sections that remain in the paper, rewrite all
  model-written text and record the date yourself in `paper.toml` under `[disclosure]` as
  `ai_text_rewritten_on = YYYY-MM-DD`; Orange never sets this field, a date in the future is not
  accepted as a declaration, and recording it does not invalidate
  a finished review), the statement where the venue wants it (and
  written, if the venue requires one), a successful build of the current sources without `[?]`
  or `??` in the PDF, no more pages than the limit where Orange can compare them (where it cannot, it says so, and you may
  go on: count yourself), and a pre-submission self-check of the current text without open blockers (15.3). If you change the
  sources afterwards, `paper show` lists what fails now, and the next build moves the paper back to
  "revising".

#### Export to Word (one-way)

You can export a paper to Word (`.docx`), for example for a journal or a co-author who asks for it.
**The export goes one way. Your LaTeX files stay the only source: edits made in Word do not come back
into Orange.** The Word file always prints the author names and the acknowledgements, also when the PDF leaves them out: remove them
before you send it to a venue that reviews blind.

1. Install **pandoc** 3.1 or newer (Orange does not ship or install it): macOS `brew install pandoc`;
   Debian or Ubuntu `sudo apt install pandoc` (check the version: `pandoc --version`, older releases
   ship an older pandoc); Windows `winget install --id JohnMacFarlane.Pandoc`; or
   <https://pandoc.org/installing.html>. `orange doctor` shows whether it is found and usable. TeX is
   not needed for this export.
2. Export:

```bash
orange paper export-word W1                                      # → papers/W0001-neurips/export/W0001.docx
orange paper export-word W1 --csl gb7714-2015-author-date
orange paper export-word W1 --reference-doc ~/templates/my.docx
```

   Or use **Export to Word** in the Word export panel of the paper page, then **Download DOCX**.

- **The same checks as the PDF.** An unverified citation, an unknown value key, a forbidden command or a
  figure without the required provenance stops the export, and no Word file is written.
- **Citation styles.** `gb7714-2015-numeric` (default for Chinese papers), `gb7714-2015-author-date`,
  `chicago-author-date` (default for English papers), or the path of your own `.csl` file (a full,
  "independent" style).
- **Your own template.** Export once, open the file in Word or LibreOffice, change its *styles* (fonts,
  headings, captions, page setup), save it and pass it with `--reference-doc` or under **More options**.
  The default names Times New Roman, 宋体 and 黑体; the fonts are not embedded, so a computer without them
  uses substitutes. Pictures in the body of your template are not carried into the export; pictures in
  its headers and footers (a logo) are.
- **Figures.** PNG and JPEG are used as they are. A PDF figure needs `pdftocairo` or `pdftoppm`
  (Poppler) or Ghostscript; on macOS `sips` is the last resort and gives low resolution. Without any of
  them the Word file shows a visible placeholder.
- **Your own macros.** Macros and environments of your paper are carried out as LaTeX would: definitions
  end with their group or table cell. For one inside a formula or a `[…]` Orange does not know where it ends: check the place the report names. What Orange cannot carry
  out is listed in the report. A macro that calls itself shows its name. One of `\NewDocumentCommand` with a star or with an
  optional argument first (`o m`) is **left out with its text**: write such a place out, or check it in the PDF.
  A `\providecommand` changes nothing when your template has that command already: the PDF then shows the template's text. When a file of your template mentions the command, Word shows your text, with a report entry at the
  first use. When only a class or a package defines it that is not among the files of your template (`\abstractname`), there is **no entry**: compare it with the PDF.
- **Conditions.** Orange follows switches (`\newif`, `\newboolean`, `\newbool`, `\newtoggle`), also those your template's main file
  sets, `\unless`, `\ifx`, `\if` on a letter or digit (`\if0\blind`), and tests of a text (`\ifthenelse{\equal{…}{…}}`, `\ifblank`, `\ifdef`, …). It cannot decide a condition on a number (`\ifnum`,
  `\ifthenelse{\value{…}>1}`), a switch of your venue's class (`\ifanonymous`), a switch that is set inside a command it does not know (`\AtBeginDocument{…}` in a section), a formula, a `[…]` or the format of a table column,
  or one whose name or `\anontrue` such a command gets (`\pgfkeys{/my/anon=true}`). A command Orange does not know directly before `\anontrue` (`\linenumbers\anontrue`) leaves the switch undecided, too: write `\anontrue` first. Nor can it decide a switch of your template that another file of the template may set differently, or whose name or `\anontrue` the main file uses with `\let`, `\csname`, `\pgfkeys` or a macro of its own that takes the value as an argument,
  or a test of a macro whose text is not certain: one of the template, one made with `\DeclareRobustCommand`, one that a command Orange does not know may have changed (`\appto`, `\StrLeft`, `\pgfmathsetmacro`), or one that was redefined where Orange cannot decide or follow it. A `\providecommand`, `\providebool` or `\providetoggle` is not certain either, unless your text or the main file
  defined that name before, for the template or a package may have it already: after it, set the switch, or define the command with `\renewcommand` (when another file of the template mentions that command, both texts still show). Nor can Orange tell whether a command is defined that another file of your template mentions (`\ifdefined`, `\ifdef`). Then **Word shows both texts, also the one the PDF hides**, and
  a macro defined in both has its last meaning. For `\ifdefined` with a command of a package it assumes an answer and shows one text. Each of these places has a report entry that names the condition (`condition_undecided`): **before you send an anonymous version, look at each of them.**
  Look also at each skipped command (`command_skipped`) that may set a switch: Orange does not notice when a command of a style file sets a switch that your text declares (`\newif`), or when a command it does not know takes the `\anontrue` behind its arguments (`\mycommand{x}\anontrue`). Word can then show the wrong text, without a `condition_undecided`.
  A whole environment that the template hides, for example with `\excludecomment`, is shown in Word too, and the report only says that `\begin{…}` was skipped: in an anonymous version check each of them.
- **Numbers and references.** Figures, tables, equations, theorems, sections, items, sub-figures,
  algorithms and listings are numbered as in LaTeX, including `\setcounter`, `\renewcommand{\thetable}{S\arabic{table}}`,
  `\numberwithin`, `subequations`, `\tag` and the appendix, also when your template's main file sets them before the first section. A `\renewcommand{\thetable}` inside a group or environment ends with
  it. Counters of your own (`\newcounter`), chapters and `secnumdepth` count too. A reference shows the number LaTeX prints for that label, wherever the label stands, and links to the
  target. It shows `??`, with a report entry, when the label is in an environment Orange does not know (one of your venue's class, of `\declaretheorem`, `IEEEeqnarray`) or behind a command
  Orange does not know and that may count something: what is counted there does not count in Word, so also check the numbers behind it. Behind the caption of a figure or table such a command usually does no harm. A reference to a page or to a line of an algorithm shows `??` too, and one to a footnote the number Word gives the note; inside a formula there is no link. A theorem, lemma or definition that only your venue's class
  defines gets Orange's title and number, with a report entry: compare them with the PDF. `\cref` uses Orange's own names (“Figure 1”), not yours from `\crefname`;
  captions also say “Figure” and “Table” when you renamed them or hid the label (`labelformat=empty`), with a report entry.
- **Lists.** Word counts the usual numbers (1., (a), i), also with `start` and `resume`). A label of your own
  (RQ1, “Step 1:”, 一、) is text at the start of the item, without a bullet; an empty one (`\item[]`) leaves the bullet out, and a dash or a star becomes Word's bullet.
- **Tables.** Line breaks in cells (`\makecell`, `\shortstack`, `\parbox`, `minipage`, a nested one-column
  table, `\\` after `\centering`), merged cells, table notes and text in the column format are kept; `r@{.}l` becomes one column with
  `3.14`. A nested table with more columns becomes text, with a report entry. A `longtable` shows its first
  head and last foot once; a note that stands only in a repeated foot is reported. Row and cell colours are
  lost, with one entry per table; the colours of `\textcolor` and `\color` are lost, with one entry each for the paper.
  In a table whose column format counts the rows (`>{\stepcounter{…}\arabic{…}}c`), the numbers can be wrong when it also uses `\omit`, `\hiderowcolors` or a rule command of your own; the report names these commands: compare with the PDF.
- **Units.** Units of siunitx are written with symbols and powers (W m⁻¹ K⁻¹), whatever `per-mode` says. A
  unit that siunitx does not define shows its name, with a report entry: declare it with `\DeclareSIUnit`.
- **Pictures.** A picture takes the same share of the text width as in the PDF, also in a `subfigure`, a `minipage`, a table
  or a paper of two columns, and never more than the text is wide. Parts of one figure stand side by side where they do in the PDF, also in the rows and columns of a `tabular`, but parts inside a `minipage` that has another
  beside it come one below the other, and so do sub-tables. Pictures that fill the line get a little smaller, so that Word keeps them in it (by 3 % when there are five). `trim` with `clip` becomes
  a crop, so the Word file still holds the whole picture: cut it before if the rest must not get out. `trim` without `clip` cuts nothing, as in the PDF, and is reported: the picture has the width you ask for, in the PDF it is larger. Widths that your template names (`\newcommand{\halfcol}{0.48\columnwidth}`, a `\newlength`, a column of `\newcolumntype`) are followed. A length Orange cannot read is reported, and so is a rotation: a picture with such a width of its own has the size of its file, and one in a `subfigure`, `minipage` or table column of such a width is as wide as the line. Among them are widths with an argument (`\newcommand{\part}[1]{#1\columnwidth}`) and names with more than one meaning in the template. A `\resizebox` that stretches a picture out of
  its proportions is not followed. A size in centimetres needs the width of the page. Orange reads it from `\documentclass`, the margins of `geometry` and `\setlength`; it does not know that of `fullpage`, `geometry` without margins,
  `\newgeometry`, `\textwidth=16cm` or a class or package of your venue that it has not learned, and the picture is then somewhat too wide or too narrow: write its width as a share of `\linewidth`. A picture sized in `em` takes about half
  the share of the line it has in the PDF when the paper has two columns. A heading between two rows of sub-figures comes below the last part of the row above it. In a `tabularx` that also has columns of text, a picture in an `X` column can be larger than in the PDF.
- **Layout.** Figures with a caption of their own come one below the other, also when the PDF has them side by side; a float with several captions becomes
  several, and `\captionof` and `\captionsetup{type=table}` are followed; `\intertext` divides its formula in two. Font sizes and spacing follow the Word template.
  Tables stand in the middle, with the rules of `\midrule` and `\cmidrule`; vertical rules are left out, and so are the rules of `\specialrule` and a `\cmidrule` below only a part of a merged cell (the latter without a report entry). A word that is wider than the page (a long sequence) makes the other columns of its table narrower, too, so words in them can break: put a space into it. The same happens when many columns just fill the page: a smaller font in the table helps. The page is A4 with page numbers, unless your template says otherwise.
- **Inline code** keeps its text as it is. Shorthands from `\lstMakeShortInline` or `\MakeShortVerb` are not
  recognized.
- **Read the report.** What Word lost or shows differently comes first, before the warnings of the paper
  checks; the command prints 15 entries and names the file with all of them. Whatever Word shows differently or not at all is listed with file and line: a
  figure that could not be converted or did not arrive in the file, a formula or an algorithm shown as LaTeX source, a command pandoc
  skipped, a reference shown as `??`, or a passage not found in the Word file. The report is also in
  `export/word-report.json`.
- **Limits.** Numbers (figures, tables, equations, theorems) are plain text that Orange assigns, not Word
  fields: they can differ from your venue's LaTeX class and do not update when you edit. No page
  references, table of contents or venue Word templates. The GB/T 7714 styles do not show the page or section of a citation (`[@key, p. 12]`); the report names each place. Algorithms and `tikzpicture` drawings are shown as
  source; a small drawing in the line (`\tikz …`, such as a circled number) and macros
  with a star or an optional argument first in `\NewDocumentCommand` are left out, each with a report entry. The output was checked with LibreOffice and, on sample papers, with Microsoft Word 16 for Mac, not with WPS; aligned equations can
  show `&` marks in LibreOffice, not in Word. Check the file before you send it.

### 15.2 The writing job: Orange drafts the paper, you decide

```sh
orange paper write W1 --follow             # outline → (you confirm) → sections → references → build
orange paper outline W1                    # read the proposed outline (papers/W0001-…/outline.md)
orange paper outline W1 --confirm          # confirm it (or answer the question in the inbox / web)
orange paper outline W1 --revise "Shorter related work; make C2 a limitation"
orange paper progress W1 --follow          # where the job is; orange paper report W1 when it is done
orange paper refs W1                       # works found for missing citations: accept or dismiss them
orange paper accept-ref W1 RP1 --candidate 1
orange paper write W1 -s related-work      # a later revision of one section can cite what you accepted
```

1. **Outline first, and you confirm it.** The outliner proposes the main message, a goal and key
   points for every section of `paper.toml`, and the list of claims. Every quantitative or
   comparative claim must point at a ledger value (`\ov{…}`), a figure or a verified reference;
   Orange checks each one and **weakens or drops** a claim without support (listed at the end of
   `outline.md`). Whether a claim quantifies or compares is decided by Orange from the claim's words
   (a digit, a percentage, "than", "outperforms", "baseline", 优于, 提升 …), not by the model's own
   label. Then a **blocking** question appears in the inbox: confirm, or say what to change (the
   outliner proposes again). Choosing "confirm" with a note that asks for a change ("confirm, but drop
   C3") counts as a change request — in the inbox, in the web and through the API alike; only a plain
   "OK" or "confirm" as the note confirms. An empty `outline.md` (or the untouched template) cannot be
   confirmed: "confirm" is refused and the question stays open, so write the outline back (or ask for
   changes) and answer again. You may also edit `outline.md` yourself before confirming (keep
   the `{#…}` anchors of the headings); Orange reads it back and checks the claims again. **No section
   is written before you confirm.** If nobody answers (or you pause the job), the job pauses and asks
   again when resumed; a change you asked for while it was paused is not lost: the resumed job
   revises the outline with it first.
2. **One section at a time** (the abstract last), in the paper's language. A section may cite only
   `[@citekey]` of verified library entries and write results only as `\ov{key}` of the paper's ledger
   values. Before anything is saved, Orange runs the same checks as the build — the LaTeX safety
   check, the citation gate, lint-numbers — on what the model wrote. A failing section gets one repair;
   whatever still fails becomes a visible `\todo{…}` ("citation needed", "number pending"), and text
   with unsafe LaTeX (for example `\input` of a file or `\write18`) is replaced as a whole. Typed result
   numbers, `\cite`, `\orangeraw` and unknown value keys never reach your files. Model text is checked
   more strictly than your own: it may not let TeX compute or print a number (`\the`, `\numexpr`,
   `\inteval`, `\setcounter`, a counter such as `\thepage` or `\thefootnote` …), may not define commands
   or environments (`\newcommand`, `\newenvironment`, `\DeclareMathOperator` …; `\newtheorem` is
   fine, and the definitions already in your file may stay), may not put a decimal after a name or a
   word like "Step" or "Table" ("GPT-3.5", "Section 3.2": it writes `\ref`), writes `\ref` itself only
   after such a word ("Table~\ref{…}"), may not hide a number behind commands that print nothing
   (`\relax95.\relax3` prints "95.3"), may not write digits inside a `\todo{}`, and may not use
   superscript or other non-ASCII digits. When a section is revised, the numbers you asserted with
   `\orangeraw{…}` are kept and the model may not add new ones; if it drops one, the report says so, and
   a LaTeX fix that drops one is refused.
   **Your edits win.** If you save a section file while the job is writing or fixing that section,
   the job does not write over it: your text stays, nothing is recorded for that section, and the
   report says so (run the job again for the section if you want it rewritten).
3. **Missing references.** A section may say which works it still needs (keywords only). Orange
   searches the literature APIs with those keywords (your privacy setting applies: by default only
   keywords leave your computer), verifies what it finds, and **proposes** the verified works:
   `orange paper refs W1`. Nothing is cited until you accept it; run the job again for a revision
   that cites it.
4. **Build and fix.** Orange assembles the paper with the template and builds it safely (15.1). On
   a compile error the LaTeX fixer may change only section files, at most three rounds, and its
   changes pass the same checks.
5. **Checks and report.** At the end, lint-numbers, the citation gate and the "ready to submit"
   gates run; `orange paper report W1` says what was written, what became a to-do, which references
   are proposed and what still blocks submission. The AI-use ledger records the outline and every
   section with model, prompt version and date — every model whose text a section holds, also a
   fallback model that served its repair —, so the AI-use statement is correct.

- **Paper types without experiments** (survey, theory, position) need no ledger values; their claims
  rest on verified citations and on the paper's own argument. The citation gate is the same.
- A venue whose profile cannot be read or whose AI-use policy prohibits AI-generated text is refused:
  Orange writes no text for that paper (the checks and the build still work). The same policy is
  checked again during a writing job: if a ban or a missing profile appears while the job waits for
  outline confirmation, confirming is refused and the question stays open so you can fix `paper.toml`
  or import the profile and confirm again (without a waiting job, confirming your own outline stays
  allowed); if it appears while the job is running, the job re-checks before revising the outline,
  before each section, and before a LaTeX compile fix, and stops as failed while keeping sections
  already written.
- One writing job per paper at a time. Pause, resume or cancel it like an exploration
  (`orange explore pause --job J0003` …). Its budget is the project's, or `--budget`.
- The models: roles `outliner`, `section_writer` and `latex_fixer` (`orange model set --app outliner …`). In
  demo mode (`ORANGE_RUNTIME=demo`) the whole flow runs offline with scripted `[DEMO]` text and a
  small library verified against the offline demo corpus.
- Orange checks numbers and citations, not whether every sentence is supported: a comparison
  without a number ("our method is better") can appear in a section even when the outline weakened
  it. Read the sections against the claim list in `outline.md`. Numbers spelled as words are not
  checked either.
- You remain the author and responsible for the content: read every section, resolve the to-do
  markers, and check the AI-use statement before submitting.

### 15.3 Pre-submission self-check: two AI reviewers, then revision

```sh
orange paper review W1 --follow            # build → reviewers → revision → review again (2 rounds)
orange paper reviews W1                    # the rounds: blockers, major and minor items, hidden text
orange paper reviews W1 --round latest     # one round in full, with the response to every item
orange paper review W1 --rounds 1 --no-revise   # one round, no revision (you revise yourself)
orange paper accept-review W1 --reason "the number was checked by hand" --item K2
orange paper mark W1 submittable
```

This is a **self-check before you submit**, by AI reviewers — not the venue's review. Two reviewers read
the paper:

- the **methods and statistics reviewer** gets, besides the text, every value the paper prints with its
  ledger entry and the provenance of the run behind it, the numbers you typed by hand (`\orangeraw`), the
  outline's claims and the rigor checklist. It checks the numbers against the ledger, statistical
  claims (one run, no spread, an improvement inside the noise), fair baselines, data leakage and metric
  swaps;
- the **citation reviewer** gets every cited work's title, authors, venue, verification and abstract, and
  the sentences that cite it. It checks whether each citation plausibly supports its sentence (from the
  abstract; checking against the full text comes later), and flags unverified, retracted or missing
  references.

How it works and what you can rely on:

1. **The reviewers read only what a reader sees.** Orange extracts the text of the built PDF and first
   strips **hidden text**: white or near-white text, text in the colour of the box behind it, text in an
   invisible render mode, a font under 2 pt (also letters squashed flat), letters that reach past the
   edge of the page or of the clipping area, text under what is painted over it (one box, several thin
   strips side by side, or layers of semi-transparent white together), text under a soft mask or blend
   mode Orange does not evaluate, layers that are off when the PDF opens, and invisible characters
   (zero-width, direction controls). It decides letter by letter, so visible text cannot carry hidden
   words along, and what it cannot evaluate (an unusual colour, white text over a picture it cannot
   read, a clipping shape it does not know) it treats as hidden, not as visible. Hidden text in your own
   PDF is reported as a **blocker** (a submitted paper must not carry it); `hidden-text.json` shows what
   it says. This protects the review against "prompt injection" — an instruction to the reviewer hidden in
   the PDF. Text that a trimmed figure cuts off (`\includegraphics[trim=…, clip]`) is stripped too, but
   reported as a **minor** item: it is still in the PDF, yet no sign of hiding on purpose (crop the
   figure file itself if it matters).
   **Chinese, Japanese and Korean fonts without a Unicode map** — such as the Fandol fonts that ctex
   uses on Linux — are read through Adobe's character tables, as PDF readers do, so the reviewers get the
   real text. Glyphs Orange still cannot read (a font that gives no Unicode at all) reach the reviewers
   as “�”, never as made-up characters, and are reported as a **minor** item with the fonts and pages
   (no blocker): typeset that text with a font that fontspec or ctex loads as usual. `hidden-text.json`
   lists them under `undecodable`.
   **Your names stay with you**: when the PDF prints the authors, Orange builds a second copy without them, on your computer, and the reviewers
   read that one (one more run of TeX per round; they do not see the acknowledgements). If that copy does not build, no model is asked.
   Authors whom you wrote into a template's `main.tex` are left out of it, too.
   A line of your text with an author's name, e-mail address, ORCID or affiliation
   as `paper.toml` has it reaches the models as `[author block removed]` — in the PDF's text, and also in the sentences that cite a work, the outline's claims, the title and everything the
   reviser is shown. A section whose own text carries such a line is not revised (the reviser would have
   to see it): `response.md` lists it for you to revise yourself. Other spellings (A. Lovelace, the family name alone, the affiliation in
   other words) are sent as you wrote them. All this is for the self-check. The writing job sends no list of the authors, but a section that already
   has text goes to the model as it stands, so that its words are kept: with a name in it, if you wrote one there.
2. **Every item needs evidence.** An item names its severity (blocker, major, minor), the section, the
   exact words it is about, the issue, what to change, and its evidence: ledger keys, runs, citekeys,
   claims or line numbers of the text the reviewers read (`visible-text.txt`). Orange checks all of it:
   an item whose quote is not in the paper is lowered one level, an item with only a quote becomes
   minor, an item without any evidence is dropped. Orange adds its own findings too (a citation still
   marked as needed, a number typed by hand, a run with incomplete provenance, an AI-use statement that
   is not visible in the PDF …). If a reviewer's model call fails (an outage, an answer that breaks the
   format twice), the round is **not** a complete self-check: Orange adds a blocker for it and stops;
   run `orange paper review W1` again later.
3. **Revision, then another round.** For each section with items, the section writer revises the text
   and says for every item whether it changed something or why it does not follow it; the revision passes
   the same checks as a written section (verified citations and ledger values only), and the AI-use
   ledger records it. Then the paper is built and reviewed again — at most `[review] max_rounds` rounds
   per run (`paper.toml`, default 2; `--rounds` for one run). It stops early when no blocker or major item
   of the reviewers is left. No revision follows the last round, so nothing goes unreviewed. A venue whose
   AI policy prohibits AI-generated text gets the review but no revision; if you change `paper.toml` to
   such a venue (or one whose profile cannot be read) while a self-check is already running, the review
   itself continues, while section revisions and compile fixes stop without changing your section files. A revision that breaks the safety
   rules is discarded and the section stays as it was; a section longer than 20 000 characters is not
   revised (Orange would have to show it cut); a section you edit while the revision runs keeps your
   text. What the reviser says you must do yourself (run another seed, check a passage) is listed as
   notes in `response.md`.
4. **Files.** Each round is in `papers/<ID>/reviews/round-<N>/`: `review.md` (to read), `review.json`
   (every item with its evidence), `visible-text.txt`, `hidden-text.json`, and after a revision
   `response.md` / `response.json` (each item → its change). `orange paper report W1` summarises the job.
5. **Ready to submit** needs the latest round without open blockers, and that round must have reviewed
   the **current** text: if you (or a writing job) change the paper after the round, review it again.
   Fix the blockers and review again, or accept them explicitly — `orange paper accept-review W1 --reason
   "…"` records your reason with the paper (all open blockers, or the ones you name with `--item`; without
   `--item` it also accepts the latest round for the current text, e.g. after fixing a typo). If you do
   not want an AI review at all, the same command before any round waives the self-check, again with your
   reason.

- A writing job and a self-check never run on the same paper at the same time: Orange refuses to start
  one while the other is active.
- The models: roles `methods_reviewer` and `citation_reviewer`. They must be from a different model
  family than the section writer — and than every model the AI-use ledger records for the paper's
  sections, the models that wrote the text under review (a reviewer that shares the writer's blind
  spots is a weak check); the very same model counts as the same family. Orange refuses the job
  otherwise, and also when it cannot tell a model's family (a local or self-hosted model it does not
  know): to allow such a model, declare its family in `~/.orange/models.toml`
  (`[[models]]` with `provider = "ollama"`, `id = "my-model"`, `family = "llama"`). A reviewer's fallback
  of the writer's family (or of an unknown one) is never used, and an answer that comes from such a model
  counts as a failed reviewer. In demo mode the whole loop runs offline (`[DEMO]` items).
- The reviewers see the paper's text and the data listed above, nothing else; they never change your
  files. The items are judgments: read them, decide, and stay responsible for the paper.

#### Review panel and area chair (optional)

By default one methods reviewer reads the paper. With the **review panel**, several reviewers from
different model families do that work independently, and an **area chair** model groups their items.

```sh
orange model panel review_panel <model-a> <model-b>   # at least 2 models from 2 families (4.3)
orange model set area_chair <model-c>
orange paper review W1 --panel                        # this run only
orange paper review W1 --no-panel                     # this run without it
```

To have it on for a paper, set `panel = true` under `[review]` in `paper.toml`. Set it **before** a
round, or use `--panel`: changing `paper.toml` after a round makes that round outdated.

- A round makes one call per panel model, one for the area chair and one for the citation reviewer, so it
  costs correspondingly more.
- Each item still has to pass the evidence checks above before the area chair sees it. The area chair
  cannot add or remove items: what it sets aside stays in the report with its reason. Each item shows who
  raised it; after merging, the highest severity any of them gave counts.
- The area chair can set aside only what a single reviewer raised, and only with a reason. An item that
  several reviewers raised stays, whatever its severity. A single reviewer's blocker or major also stays
  when another reviewer raised an item about the same passage or evidence (for a major, only a major or
  blocker item counts).
- A blocker only one reviewer raised, which the area chair would set aside, is shown as **disputed**: it
  stays open, is not sent to the reviser, and you decide (fix it, or `orange paper accept-review` with your
  reason). Until you do, the later rounds of the same job carry it along, marked with the round it comes
  from, also when no reviewer raises it again — unless a later round has a blocker quoting the same
  passage (even when that blocker is about something else), in which case the new round's blocker replaces
  it. A new job (a new `orange paper review`) starts afresh.
- "The same passage" is decided from the quotes and evidence references alone: two reviewers who describe
  one problem with different quotes and evidence are not recognised as agreeing unless the area chair
  groups them.
- If a reviewer or the area chair fails, the round is not a complete self-check.
- The models must be of other families than the writers, as for the single reviewer.
- Limits: the panel has only been tried with demo and test models; **whether it finds more real problems
  than one reviewer has not been measured**. It is not available for `orange paper review-external`.
- Reviewer and area chair calls are recorded in the AI-use ledger but are **not** part of the generated
  statement, because they write no text of the paper. If your venue asks for any use of AI, add your own
  sentence with `[disclosure] statement`.

#### Checking whether cited texts support your sentences (`cite-support`)

```sh
orange paper cite-support W1 --estimate          # show planned model calls, start nothing
orange paper cite-support W1                     # print estimate, ask to confirm, start
orange paper cite-support W1 --yes --follow      # skip prompt and follow live progress
orange paper cite-support W1 --show              # show the latest report
orange paper cite-support W1 --refresh           # ignore cached verdicts and re-check
```

This durable background job checks each `(citing sentence, cited work)` pair in your paper's sections
against **only the locally stored text** of that cited work (nothing is fetched over the network): its
stored full text first (fetch open-access copies beforehand with `orange ref fetch`), else its stored
abstract; if neither is stored, the pair is reported as **cannot check** without calling a model.

- **Important limits:** verdicts are automated judgements by the `citation_reviewer` model, and **real-model
  quality has not been measured on real papers yet** — verify every flagged citation yourself.
  Only the first 8 MiB of a stored parsed text are read and searched, and sentences over 2,000 characters
  are trimmed to a window around the citation marker. **Not found** means no supporting passage appeared
  among the best-matching retrieved passages of the stored text (Orange did not read the whole text, and
  this does not mean the cited work or your sentence is wrong). When only an abstract was available, or
  when the sentence and stored full text use different scripts without a sent vector match, **not found**
  is marked as **weak evidence**. If a reranker is configured for the knowledge base, it receives the
  citing sentence and the candidate passages of the stored work as they are in the index (not redacted for
  the paper's authors). Unreadable section files (non-UTF-8, over 2 MiB, or symbolic links) refuse
  starting a new check, while `--show` and the web panel still display the last intact report with a
  note that outdated items cannot be determined until the file is readable again.
- **Quote verification and caching:** for `supported`, `partly_supported` and `contradicted`, Orange
  checks that the model's quote appears verbatim in the retrieved passage and current source text (at
  word boundaries for non-CJK scripts, and keeping signs and whole numbers intact without slicing a
  range such as `10-25`); if not, the verdict is lowered to `cannot_check` (`quote_not_found`).
  Finished model verdicts are cached by sentence, context, redacted source text and prompt version, so
  re-running after editing one sentence only re-checks the affected pairs (`cannot_check / no_passage`
  is not cached, so a later run searches again — for example after configuring an embedding model).
- **Self-check integration and web UI:** a citation support check runs independently of writing and
  self-check jobs (`orange paper progress` and `orange paper report` prefer an active job when one is
  running). When fresh results exist for the current text, `orange paper review` turns contradictions
  into `major` findings and full-text (non-weak) `not found` results into `minor` findings (weak and
  `cannot_check` items never become findings). On the paper's web page, the **Citation support** panel
  next to **Self-check** shows the estimate before letting you start a check, explains what a full-text
  **Not found** means, marks items whose text changed since the check, keeps supported items collapsed and
  displays weak evidence without error colour.

### 15.4 Reviewing someone else's manuscript

```sh
orange paper review-external ~/Downloads/submission-123.pdf
orange paper review-external manuscript.pdf --out ~/reviews/sub-123   # a new or empty folder
```

**Many publishers — IEEE, Springer Nature and others — forbid reviewers to upload a manuscript under
review to AI services that do not comply with their rules.** So Orange reviews someone else's manuscript
only with models that run **on this computer or on your own server** (`orange provider self-hosted`, see
4.4). If a reviewer role uses a cloud model, Orange stops before anything is sent, lists the models and —
in a terminal — asks whether to use them **for this one run**; `--confirm-remote` says yes in advance.
Nothing is remembered: the next run asks again. Without your confirmation a cloud *fallback* model is
never used either.

The same hidden-text stripping applies: hidden text in a submission is reported as a blocker, with a
note that it may be an attempt to manipulate an AI-assisted review — something to tell the editor.
Glyphs Orange cannot read (fonts that give no Unicode for their text) are a minor item and a warning in
the terminal: the reviewers saw “�” there, so read those pages yourself. The
reviewers write in the manuscript's language (English or Chinese, detected from the text), so that
their quotes are the manuscript's own words; Orange's headings stay in your language.
Orange searches no literature for it and writes nothing into your project: the results go only to a local
folder (default `~/.orange/reviews/external/<id>/`, readable only by you). That folder must lie outside
every Orange workspace — `--out` inside one (also through a link, e.g. a relative `--out` typed in your
project folder) is refused before the manuscript is read, because the workspace's snapshots would commit
the manuscript's text to its history. The results folder also tells git to ignore it. Treat the items as
notes for your own judgment, not as your review — and check the venue's rules before using any AI tool.

**From the web.** On the **Papers** page, **Review someone else's manuscript** opens the same review. The
publishers' warning is shown first and cannot be dismissed; check the venue's rules. The dialog lists the
reviewer models and where each runs (this computer / your own server / remote service). If a primary
reviewer model is remote, you must tick **Use these remote models for this one review** to start (nothing
is remembered); if only fallback models are remote, a note says they are not used unless you allow them.
Give the manuscript as a **PDF picked in the browser** (at most 10 MB) or an **absolute path** on this
computer. An uploaded PDF goes only to the Orange server on this computer, is kept in a temporary folder
outside your projects and **deleted after the review** (also if it fails). An optional results folder
(absolute, new or empty) is under **Advanced**; by default the results go to `~/.orange/reviews/external/`.
While the review runs the dialog stays open ("this can take several minutes; keep this page open"); the
result shows the counts, the hidden-text report, the language, the models used, the results folder and the
items. Only local models are safe by default — the confirmation is for this one run.

### 15.5 In the web UI: from research points to a PDF

Everything in 15.1–15.3 also works in the browser (`orange web`), on the same files: the CLI and the web
page show the same paper, and the page updates itself while a job runs.

1. **Start a paper.** On a point page, the **Papers** box lists the papers that use the point and has
   **Start a paper**. For several points, open **Research points**, switch to **List**, tick them and
   click **Start a paper**. The dialog asks for the title (the point's title by default), the paper type,
   the language, the target venue (the project's primary target by default), the template (the venue's official one, when you
   have it) and the authors. When the
   language is English and the title contains Chinese, a hint under the title says an English submission
   needs an English title (the point's title is often Chinese, so it shows as soon as the dialog opens);
   it does not block creating the paper, and `title` can be changed in `paper.toml` later. Authors are
   people: Orange and AI models are refused. Their names stay in `paper.toml` on this computer and are
   only printed in the PDF and the Word file. The collapsed **Experiments and runs this paper uses** part lets you tick
   experiments and citable runs: the for-paper runs of the chosen points and experiments are used, an
   unmarked run only when ticked here, a void run never. With **Start the writing job now** ticked (the
   default), Orange creates the paper and starts the writing job (15.2), then opens the paper's page.
   **Papers** in the navigation lists all papers with their status, last build and self-check.
2. **Confirm the outline.** The **Outline** box shows `outline.md`. A new paper's file is only a
   template (headings and placeholders): the box says **Not proposed yet** and offers nothing to confirm.
   Let the writing job propose an outline, or write your own with **Edit the text**. While the writing
   job is drafting the outline, the box says so, and you can neither confirm nor edit it. Once it waits
   for you, you can **Confirm the outline**, **Ask for changes** (a note to the outliner; this answers the
   job's question, which is also in the inbox, linked from the box) or **Edit the text** yourself and
   save it (keep the `{#…}` anchors; when you confirm, Orange reads the file back and checks the claims
   again). The page saves only if nobody changed the file meanwhile; otherwise it says so and you reload.
   If you change the file in an editor while the outliner is still working, Orange does not write its
   proposal over your text: it asks the outliner again, starting from your version. No section is written
   before you confirm.
3. **Run and follow the job.** **Write with Orange** asks which sections to write; the first time, all of
   them are ticked. Later, **Run the writing job again** ticks none: tick only the sections Orange should
   rewrite. Each ticked file is replaced by a new version that starts from its current text, your own
   edits included; the other files stay as they are. Commit or copy a hand-edited section first if you
   want to keep it exactly as it is (Orange's git snapshots are taken when a job ends, not before it
   starts). A bar under the title shows the paper's writing or self-check job: the phase, what each agent
   is doing, sections done, and a link to the job page with pause, resume, cancel and the report; the job
   page shows the sections written (writing job) or the latest round and its open blockers (self-check),
   and links back to the paper. While a job of the paper runs, **Cancel paper** and **Archive** are
   disabled: cancelling the paper would not stop the job, so pause or cancel the job on its page first.
4. **Read the sections.** **Sections** shows each `sections/<name>.tex` as LaTeX, read-only, and which
   ones Orange wrote. Every `\ov{key}` / `\ovn{key}` number is clickable: it opens the number's source —
   the ledger entry, the run and the run's provenance — with a link to the run page (the same view as the
   **Numbers from the ledger** panel below). A key that is no value of this paper says the build stops at
   it. Edit the files with your own editor; Orange checks them at every build.
5. **Build.** **Build PDF** runs the safe build (15.1) and waits for it (up to three minutes by default).
   The box shows the last build: success and page count, or the stage where it stopped (preparation,
   source safety check, citation gate, figure provenance, LaTeX), with each error and warning at its file
   and line, and **Show TeX log** for the end of `build/main.log` (not while a build is running: the log
   of an unfinished build is not shown). **Download PDF** appears after a successful build, next to
   **Preview PDF** (the browser's own PDF viewer, in the page) and **Open in a new tab**. If your browser
   downloads the file instead of showing it, use **Download PDF**. Below it, **Format** shows what the last
   build looks like (15.1): the pages of the main text, and everything that sticks out, is too small to read
   or has a font that is not embedded, with its place. After a failed build, or one from an older Orange, it
   asks you to build again. **Change…** opens venue, template, author names, page limit and short title of this paper: when you choose a venue, its
   official template is proposed, if you have one. Next to it stands the step that helps now, for example
   **Choose a venue…**, **Add the official template of …** or **Set a limit for this paper…**. After adding a template there, one click
   uses it for this paper and builds.
6. **Numbers from the ledger.** This panel lists every number the paper may print: its key (with a copy
   button for `\ov{key}`), the printed text, the metric · split · seed, the run (a link to the run page),
   the experiment, and whether the text uses it. **Source** (or clicking the row) opens the ledger entry
   and the run's provenance. Runs linked to the paper but excluded are listed with their reason — void,
   not marked for paper, or listed but missing; a not-marked run can be **Mark for paper** right there.
   Keys used in the text that are no value of the paper are listed as "the build stops at these keys".
   **Write orange-values.tex** regenerates `orange-values.tex` and `values.json`.
7. **Numbers and citations.** **Check numbers** lists every number of the body that is not a ledger value
   (`file:line:column`, with a suggested key when one prints that number) and the numbers you typed by hand
   (`\orangeraw`). **Check citations** runs the citation gate: unknown, unverified or retracted works and
   typed `\cite` commands are errors, works whose retraction status is unknown are warnings, and every open
   `\todo` is listed.
8. **Proposed references.** When a section asked for works it could not cite, the writing job searched the
   literature APIs (keywords only, by default) and verified what it found. **Accept** adds a candidate to
   the project library; **Dismiss** drops the proposal. Nothing is cited until you accept it, and only a
   later run of the writing job cites it (tick the sections that should cite it).
9. **AI use and disclosure.** The box shows the statement the next build prints, where it goes for the
   target venue, and the AI-use ledger: every outline, section and revision a model wrote, with model,
   prompt version and date. If the venue requires a statement and Orange recorded nothing, write your own
   in `paper.toml` (`[disclosure] statement`): Orange never claims that no tool was used.
10. **Self-check.** **Start self-check** runs the pre-submission self-check of 15.3 (rounds: as in
    `paper.toml`, or 1–3; revise between rounds or not; **Review panel** on or off for this run, 15.3); it is offered once sections are written (not
    right after the outline is confirmed). Every round is labelled **Pre-submission self-check**: it is
    not the venue's review. Open a round to read its items by severity: the issue, the quote (marked when
    it is not in the paper), the evidence, what to change, whether Orange lowered it, and what the
    revision did about it; then, per section, what the revision did — revised, unchanged, or not revised
    (for example a revision that Orange found unsafe and discarded) — with the reviser's notes for you and
    the items left to you. Only the latest round counts: older rounds are marked as superseded. Open
    blockers of the latest round can be accepted with a reason: each is listed with a tick box (all ticked
    by default) and the start of its issue text; only the ticked ones are accepted, and at least one must
    be ticked. If the paper changed after that round, accepting the blockers does not make the round count
    for the current text: that is a separate step, **Accept the round for the current text**, with its own
    reason (for example after fixing a typo), or run the self-check again. Before any round you can waive
    the self-check with a reason. Every reason stays with the paper.
11. **Ready to submit?** The checklist shows each gate with ✓ or ✗ and why it fails: authors, numbers
    from the ledger, citations (and open `\todo`), safe sources, the AI-use statement, a current build
    without `[?]` or `??`, the format of the venue, and a self-check of the current text without open blockers.
    The format has a third state, **–** "not compared": nobody has checked your pages against a limit. It does not stop you; the
    reason stands above the button and in the message after it. For the author names (15.1), **Accept…** next to the line records your reason. **Mark ready to
    submit** works only when no gate fails. While the outline is not confirmed, or the paper was not built since, a line above the button
    says which step comes first. If you change the sources afterwards, the next build moves
    the paper back to "revising" and the checklist shows what fails now.
12. **Timeline.** Every step of the paper — created, outline, sections, builds, checks, self-check
    rounds, acceptances, status changes — with who did it and when, and the reason of a status change
    (Orange's own reasons in words, for example that the sources changed after the paper was marked
    ready to submit).

If `paper.toml` is not valid, the top of the page says so, with each place in the file that is wrong; the
checklist is not shown as passed and the writing job cannot be started until the file is fixed.

Of `paper.toml` the page changes only venue, template, author names, page limit and short title. It does not edit the rest or the sections (use
your editor) and does not export LaTeX sources.
Reviewing someone else's manuscript is on the **Papers** page (15.4). Clicking numbers inside the PDF
itself is not offered (it would need a PDF text layer and an extra component); the click-through is from the LaTeX source and the
**Numbers from the ledger** panel.

### 15.6 The reference library

`references/library.json` holds the works the project can cite. Besides the writing job's proposals
(15.2), you manage it yourself — in the terminal with `orange ref`, or on the web's **References** page:

```sh
orange ref add 10.1145/3292500.3330701          # a DOI, arXiv:1706.03762, a dblp key, pmid:…, an OpenAlex id or a title
orange ref add "A handbook of bridge monitoring" --author "Grace Hopper" --year 1987 --allow-unverified
orange ref from-point P0007                     # the works a research point names (its closest works …)
orange ref list --status unverified             # all | citable | unverified | retracted
orange ref show vaswani2017attention
orange ref confirm hopper1987handbook --note "Checked the printed edition"
orange ref import refs.ris --dry-run            # preview an exported list (RIS, EndNote, NoteExpress, RefWorks, BibTeX)
orange ref import refs.ris --entries 1-5,8      # import selected entries as unverified
orange ref verify --unverified                  # verify unverified entries against the literature services
orange ref check-retractions --paper W1         # ask again whether the cited works were retracted
orange ref fetch vaswani2017attention           # open-access full text (several keys, or --all)
orange ref text vaswani2017attention            # read the text Orange extracted
orange ref remove hopper1987handbook
```

- **Every work is verified before it is added**, the same way as the writing job's proposals: it must
  exist, and the title, authors and year you give must match. If it cannot be verified, nothing is
  added and Orange shows why and the works that came close. `--allow-unverified` (web: "keep it as
  unverified") keeps it anyway, but it cannot be cited until you **confirm it by hand** with a note
  saying what you checked — for books, reports, theses or papers no database knows. A retracted work
  can never be confirmed. Adding a work that is already in the library (also under another identifier,
  for example the DOI of a preprint you added by its arXiv id) leaves the existing entry as it is.
  A PubMed id needs `europepmc` among the project's literature sources, and an OpenReview id
  (`openreview:…`) is checked together with the title (`--title`), as in 15.1.
- **Works your research points name** — the closest works found while screening novelty, the work
  that refuted a point, the papers you gave (with the works a card draft found for a title or a PDF
  you gave, 8.2) — are added with `orange ref from-point` (up to 20 points) or, on the paper page, with
  "Add the works this paper's points name". Each is verified again.
- **Importing exported reference lists** (`orange ref import FILE`, or "Import a file…" in the Library
  section of the web **References** page). You can export your bibliography from **CNKI**, **Wanfang**,
  **EndNote**, **NoteExpress** or **Zotero** in a structured export format — **RIS**, **EndNote**
  (`%`-tagged or XML), **NoteExpress**, **RefWorks** or **BibTeX** — rather than a formatted citation
  list such as GB/T 7714 (`[1] …[J]`), which Orange refuses and asks you to re-export in one of the
  structured formats. Orange previews the file locally (nothing leaves your computer, even in demo mode;
  personal notes and attachment paths are dropped and never stored) and imports the entries you choose
  as **unverified** (not citable yet). Afterwards, run `orange ref verify --unverified` (or "Verify" in
  the dialog / under the "Not verified" filter) to check them against the enabled literature services
  (sending identifiers and, in the default privacy mode, title keywords), or confirm entries that no
  international database covers (such as Chinese theses, standards or CNKI-only papers) by hand with
  `orange ref confirm <citekey> --note "…"`.
  To **undo** an import right after doing it, roll back to the previous snapshot in **Version history**
  (note that rolling back reverts the whole project to that point, so do it right away; if you have done
  other work since — or created the workspace without git, so there is no version history — remove
  unwanted entries with `orange ref remove`).
  **Tested with hand-written sample files only; no real export from CNKI, Wanfang or NoteExpress has
  been tested yet.** NoteExpress labels follow the commonly seen form (no published description was
  found); volume, issue and pages come from the imported file and are not confirmed by verification.
- **Retractions.** Papers are retracted after you cite them. `orange ref check-retractions` asks
  Crossref and OpenAlex again, and Europe PMC for PubMed's retraction flag when `europepmc` is one of the
  project's sources (only the DOIs and PubMed ids are sent; a work any of them reports as retracted counts
  as retracted, and a work PubMed flagged stays retracted while Europe PMC cannot be asked; works checked in the last day are skipped unless
  you add `--force`, which also asks the services afresh instead of using answers Orange saved up to a
  day ago — except when the literature access is off, where only saved answers exist). The time shown
  as "checked" is when the services gave the answer. A newly retracted work is no longer citable and the
  citation check reports it. If you fetched its full text earlier, the text stays, but it is marked
  "RETRACTED" in its title, its first heading and a line under it, so every passage the agents find in it
  says so.
  `orange paper cite-check` and marking a paper ready to submit do this for the cited works
  automatically. Preprints without a journal DOI cannot be checked; their retraction status stays
  "unknown" (a warning, not an error). If the check cannot reach the services, the stored status is
  kept and the error is shown.
- **Full text** is downloaded only when you ask (`orange ref fetch`, the web's "Fetch full text"), and
  only from open-access sources: for arXiv papers the LaTeX source first (turned into clean text),
  else the arXiv PDF, else a free PDF that OpenAlex (or Unpaywall, when it is set up with a contact
  e-mail) knows. Nothing behind a paywall is fetched, and
  nothing for a retracted work (`--all` skips them; the web offers no "Fetch full text" for them).
  Hidden text is removed and counted: LaTeX comments and excluded comment environments, white, tiny,
  zero-size or phantom text, conditional branches that are never typeset (`\iffalse`, `\if0`,
  `\ifnum0=1`, `\newif` switches that are never turned on) and the arguments of macros that typeset
  nothing (`\newcommand{\hide}[1]{}`, `\todo` with `todonotes` disabled). This is a best effort: LaTeX is
  a programming language, and a source can still hide text in ways Orange does not evaluate. It makes
  planted instructions to the agents harder, not impossible. The files go into `references/pdf/` and
  `references/parsed/`; they stay on this computer: they are never committed to git, exported or packed
  into a writing package. The agents can search them (13). Downloads are refused in demo mode and when
  the project's literature access is off (`orange config set literature.external_search off`).
- **Exit codes** for scripts: `ref add` exits 1 when the work could not be verified, `from-point` when a
  work could not be verified, `import` when nothing could be imported because no record was readable,
  `verify` when any work was not verified or could not be checked, `check-retractions` when a checked
  work is retracted, and `fetch` when one of the downloads failed (the others are still fetched).
  `--json` prints the server's answer.

## 16. Maintenance

```sh
orange doctor                # health check
orange workspace list        # registered projects on this computer (16.6)
orange workspace remove REF  # take a project off the list without touching its files (16.6)
orange workspace new-id [FOLDER]  # give a copied project folder an ID of its own (16.6)
orange server stop
orange doctor --rebuild      # rebuild the state cache from the event log (server stopped)
orange migrate --dry-run     # check the workspace format version
orange export -o ~/backup/   # zip without caches, PDFs and experiment code
orange self check            # is there a newer Orange? (reads the release list; installs nothing)
orange self update           # asks, backs up, installs the new version, migrates the workspaces (16.5)
orange self backup           # back up ~/.orange and every registered workspace
```

`orange doctor` warns when the **LLM request cache** is on (`ORANGE_LLM_CACHE=record|replay|reuse`
when the server started). The cache is a development and test tool: it stores model answers under
`.orange-cache/llm/` and serves them again for the same request at zero cost. It is never on by
default. If you did not turn it on yourself, run `orange server stop`, unset the variable and start
again.

### 16.1 Moving a workspace to another computer: export and import

```sh
orange export -o ~/backup/                        # on the old computer
orange import ~/backup/thesis-20261204-101500.orange.zip ~/research/thesis
orange import ARCHIVE                             # into ./<folder name in the archive>
orange import ARCHIVE --no-git                    # leave the version history in the archive out
orange import ARCHIVE --new-id                    # a copy with its own ID, next to the original
```

`orange import` never overwrites anything: the target folder must be new or empty. Before it writes
anything, it checks every entry of the archive. It refuses absolute paths, `..`, links, device files,
nested git repositories and archives that are larger than `--max-size` (default 20 GB) or that expand
suspiciously. The files are unpacked into a temporary folder next to the target, which is renamed into
place at the end, so a failed import leaves nothing behind.

- **Workspace ID.** The copy keeps its ID unless this computer already knows it (the original or another
  copy is registered here). Then it gets a new ID, so both can be open at the same time. `--new-id`
  forces a new ID.
- **Jobs.** Jobs that were still running when the archive was made cannot continue on another computer.
  They are marked as failed with "needs restart" and listed, and their open questions are withdrawn; start
  them again when you need them.
- **Older formats.** An archive from an older Orange is migrated during the import (16.4). An archive from
  a newer Orange is refused: update Orange first.
- **Version history.** An archive made with `orange export --include-git` contains the version history.
  It is kept, but its git settings are reset for safety (only the repository format is kept, and hooks
  are removed). Without git, or with `--no-git`, the workspace starts without history. The history folder
  must be named exactly `.git`: an archive with another spelling of it (`.GIT`, `.git.`, …, the same folder
  on a case-insensitive disk) is refused, because its settings would not be reset.
- **Cache and citation support.** An export never contains `.orange-cache/`; if an archive does, that
  folder is skipped and the cache is rebuilt. Saved citation-support reports
  (`papers/<ID>/cite-support/report.json`) travel with the archive, so unchanged abstract-based verdicts
  are reused on the new computer without paying for model calls again. Downloaded full texts
  (`references/parsed/`) are not exported, so results that were based on a full text are checked again
  until the full text is fetched again.
- **Own venue profiles.** Profiles stored in this project (`.orange/venues/`) are in the archive; user-layer
  ("All my projects") profiles are not. `orange export` lists any user-layer profiles used by the project
  and tells you to run `orange venue profile export <id>`; `orange import` lists any used profiles that
  cannot be read on the new computer so you can restore them with `orange venue profile import`.
- **Paper templates.** Of the build folder of a paper, the archive has the PDF, the log and the sources, not the files of its template: an official one
  belongs to its publisher (15.1). The PDF of the last build is there on the new computer. To build again, add the same template there under the same name.
- **Data.** `orange export` includes your registered datasets (`data/raw/`, `data/processed/`), so an archive
  of a project with large datasets is large too: raise `--max-size` when you import it. Only a data import
  that was interrupted (`data/.orange-staging-*`) is left out. The backups Orange makes itself (16.4, 16.5)
  leave the datasets out.

### 16.2 Workspaces on a synced folder or an external drive: where the cache lives

Orange keeps rebuildable data (the state cache, chat sessions, the search index, HTTP and model caches)
in `<workspace>/.orange-cache/`. Sync clients and slow or removable drives handle this busy folder badly.
`orange doctor`, `orange init`, `orange import` and the web banner warn when a workspace is in a synced
folder, on a network share or on an external drive. You can then keep the cache on this computer:

```sh
orange cache show            # where the cache is, and its size
orange cache move            # keep it in ~/.orange/workspaces/<workspace ID>/
orange cache move --back     # move it back into the workspace folder
```

Your research data (events, points, papers, `orange.toml`) stays in the workspace folder; only the cache
moves. If the drive is mounted under another name later, Orange still finds the cache. A copy of the
workspace in another folder uses its own `.orange-cache/`. That one cannot be moved to this computer while the
cache of the original is there: give one of the two an ID of its own first (16.6). When `--back` finds a cache in
the workspace folder already (another computer uses the same folder, or it is from a backup), it sets that one
aside in `.orange-cache/stale/`.

Your chats are in the cache. Orange never deletes them when it moves a cache or gives a project a new ID. If it
knows of chats of this project, or of a copy of it, in another place than the cache in use, `orange cache show` and
`orange doctor` name that place and say how to get at them.

The move is refused while a job of the workspace is running, and while a chat answer is still being written
(wait until it has finished). The server closes the workspace for a moment and opens it again, and open web
pages reconnect by themselves.

### 16.3 Version history and rollback

When git is installed, Orange saves a version of the workspace automatically after each finished stage
(`[git] auto_commit`). The web UI shows these as "versions" and hides git (`[git] hide_in_gui = true`);
with `hide_in_gui = false` it also shows the version IDs and authors.

```sh
orange history               # the newest 20 versions: ID, time, what happened
orange history -n 100
orange rollback 3f2a9c1      # shows what would change, asks, then rolls back
orange rollback 3f2a9c1 --yes
```

A rollback:

1. first saves the current state as a new version, so you can undo it by rolling back to that version
   (the command prints its ID);
2. brings the files back to the chosen version;
3. brings the research state back. The research log keeps every entry, but what happened after that
   version no longer counts. New points, runs and papers still get new IDs; IDs are never reused. Money
   spent on model calls stays counted in the budget.
4. marks jobs that were running at that version as failed with "needs restart".

What no longer counts can be done again: for example, a question that was answered after that version is
open again, and a new answer to it takes effect.

A rollback is refused while a job is running (stop or finish it first), while a chat answer is still being
written, for a read-only workspace, and for a version saved by an older or newer Orange format.

### 16.4 Upgrading the workspace format

A new Orange version can change the workspace format (`schema_version` in `orange.toml`). Orange then
refuses to open an older workspace and asks you to migrate it:

```sh
orange migrate --dry-run     # try the migration on a copy; nothing changes
orange migrate               # back up, migrate, check, then replace the changed files
orange migrate --all         # every workspace registered on this computer
```

`orange self update` runs `orange migrate --all` of the new version for you (16.5). If you upgraded by
running the installer yourself, stop the server with `orange server stop` and run `orange migrate --all`;
the installer reminds you of this.

`orange migrate` first writes a backup (an export archive in the cache's `backups/` folder, without the
registered datasets, 16.5). It runs the
migration on a copy, checks that the research state can still be read, and only then replaces the changed
files. `orange.toml` is replaced last. The event log is never rewritten: a migration may only add to it.
If a step fails, your workspace is left as it was and the message names the backup. `--all` reports
folders that are missing (for example, on a drive that is not connected) and goes on.

A workspace written by a **newer** Orange opens read-only: not only when `orange.toml` has a newer
`schema_version`, but also when its event log was written by a newer Orange (a newer envelope `v`). You
can read it but not change it until you upgrade Orange; `orange doctor` says so (`doctor.events_newer`
for the log, `doctor.schema_newer` for `orange.toml`). `orange import` refuses an archive whose log is
newer, and `orange migrate` refuses such a workspace — upgrade Orange instead.
In a read-only workspace Orange does not regenerate paper values, build papers or export writing packs
into the workspace; the citation check still runs but does not rewrite `library.bib`. Chat conversations
can still be renamed and deleted (they live in a local cache, not in the project).
The web says why the workspace is read-only (a newer `orange.toml` or a newer event log) in a banner at
the top of every workspace page, and disables the controls that would change the workspace.

### 16.5 Updating Orange

Orange never updates itself in the background. It reminds you, and you decide when to update:

```sh
orange self check                  # the newest version of your channel; "Orange is up to date" or "Orange X is available"
orange self update --dry-run       # what an update would do; nothing happens
orange server stop
orange self update                 # asks, then: backup → the new version's installer → orange migrate --all
orange self update --beta          # the beta channel (pre-releases) for this one update
orange self update --version 0.2.0 # exactly this version (never an older one than you have)
orange self backup                 # the same backup on its own
```

`orange self update`:

1. reads the list of Orange releases and picks the newest one of your channel;
2. shows what it will do and asks (`--yes` answers for you). It refuses while the Orange server is running:
   stop it first with `orange server stop`;
3. **backs up** `~/.orange` and every registered workspace (below). If the backup fails, nothing is
   installed. Older update backups beyond the newest three are removed (below);
4. downloads the new version's own installer, checks it against the release's checksums and runs it. The
   new version is installed next to the one you have and replaces it only once it works, so if anything
   fails, your Orange stays as it was (the message says so and names the backup). If the installer reports
   an error only after the new version is in place (for example, it could not link the `orange` command),
   the message says that the new version is installed, and the workspaces are still migrated;
5. runs `orange migrate --all` of the new version (16.4), which backs up each workspace again before it
   migrates it.

If Orange was not installed by its installer (for example you run it from a source checkout with
`uv run`), `orange self update` only tells you what is new and how to update by hand.

**Channels.** `stable` (default) offers releases only; `beta` also offers pre-releases (alpha, beta,
release candidate). Change it with `orange config set --app updates.channel beta`, or for one command with
`--beta`.

**Reminders.** After a command in a terminal, Orange prints one line when the last check found a newer
version (at most once a day per version). If Orange has not looked for updates for 30 days, it suggests
`orange self check` (at most once a week). The web UI shows a banner you can hide per version. Reminders
only read a file on your computer; turn them off with `orange config set --app updates.remind false`.

**Checking automatically.** Off by default: Orange makes no network request on its own. With
`orange config set --app updates.auto_check true` (or the toggle in the web Settings page), the local
server reads the release list about once a day while it runs. Never in demo mode: there Orange reads a
release list only from a local file (`updates.feed_url` set to a file), and `orange self check`, `orange
self update` and the web **Check now** button refuse any other list. A check is one request to
`api.github.com` (or the list you set with `updates.feed_url`; `ORANGE_UPDATE_FEED` overrides it). It sends
nothing about you or your research: no version, no ID, only a generic program name.

| Key (`orange config set --app …`) | Default | Meaning |
|---|---|---|
| `updates.channel` | `stable` | `stable` or `beta` |
| `updates.auto_check` | `false` | let the server check about once a day |
| `updates.remind` | `true` | the reminder line and the web banner |
| `updates.feed_url` | unset | another release list: an `https://` address or a local file in the same format, for example a copy that is easier to reach than GitHub |
| `updates.keep_backups` | `3` | how many backups made by `orange self update` are kept; `0` keeps all |

**The backup** is a folder `~/.orange/backups/<time>-<update|manual>-<version>…/` with:

- `orange-home.tar.gz`: your settings (`config.toml`), the workspace registry, the job database, your own
  skills, knowledge and memory, imported ranking lists and external reviews, and the encrypted key file if
  you use one. Left out: the installed program (`runtime/`), caches, earlier backups and the running
  server's files. Keys in the system keyring are not files and stay where they are.
- `manifest.json`: what was backed up, from which version, and where each workspace's archive is.
- Each workspace is exported (like `orange export`) into the `backups/` folder of its cache
  (`.orange-cache/backups/`, or below `~/.orange/workspaces/<workspace ID>/` if you moved the cache, 16.2),
  the same place `orange migrate` uses. These backups leave out the registered datasets (`data/raw/`,
  `data/processed/`; `data/MANIFEST.sha256` and `DATASHEET.md` are kept, so `orange data manifest --check`
  can tell whether the data are still the same), reproduction packages (`results/repro/`) and writing
  packs (`papers/packs/`): datasets can be many GB and an update never changes them. Copy large datasets
  yourself if you want a second copy of them. A workspace whose folder is missing (a drive that is not
  connected) is listed as not backed up; any other workspace that cannot be backed up stops the update.

To restore: stop the server, unpack `orange-home.tar.gz` into `~/.orange`
(`tar -xzf orange-home.tar.gz -C ~/.orange`), and bring a workspace back with
`orange import <archive>` (16.1); copy its `data/raw/` and `data/processed/` over from the old folder, since
the backup does not contain them.

**Old backups.** Each update makes a new backup, so `orange self update` keeps only the newest three of its
own backups (`updates.keep_backups`; `0` keeps all) and removes older ones together with the workspace
archives their `manifest.json` lists; it says when it removed some. Backups made with `orange self backup`
are never removed. You can delete any backup folder in `~/.orange/backups/` (and the archives in a
workspace's `backups/` folder) yourself when you no longer need it.

**While no release is published**, `orange self check` says that the channel has no release yet. Until then,
install from a source checkout or from release files (see [section 1](#1-install-and-check)).

### 16.6 Listing and removing projects from the list

Orange keeps a list of the projects you have opened on this computer in `~/.orange/workspaces.json`. If
a project folder was moved or deleted — or you simply want to tidy the list — you can inspect and clean
up the list without touching any files:

```sh
orange workspace list                  # name, folder, ID, state (ok / folder missing), last opened (local time)
orange workspace list --json           # machine-readable list (local; no server needed; ISO timestamps with offset)
orange workspace remove REF            # REF: ID, unique ID prefix (4+ chars), unique name, or folder path
orange workspace remove REF --yes      # skip confirmation (required with --json)
orange workspace new-id [FOLDER]       # give a copied project an ID of its own (default: the project you are in; --yes as above)
```

- **No project files are touched.** Removing only takes the entry off the list; nothing in the project
  folder is deleted or changed, and a deleted folder is never recreated. If you moved the project's cache
  to this computer (`orange cache move`, 16.2), that folder under `~/.orange/workspaces/<id>/` is left in
  place and its path is printed.
- **Safety checks.** Removal goes through the local server so an open project is closed cleanly. While a
  project folder exists on disk, removal is refused if a chat answer is being written or a job of the
  project is running or waiting for an answer (including right after a server start before recovery has
  reopened the project, or an interrupted job waiting for resume/abandon); paused or finished jobs do not
  block removal. When the folder is **missing** (deleted, unreadable due to permissions, or now holding a
  different project — all shown as **folder missing** in the list without breaking listing or removal),
  removal cancels any jobs of that
  project that are still running, waiting for an answer, or orphaned and prints their IDs — only after you
  have confirmed a missing-folder removal (if the folder vanishes while a present-folder prompt or dialog is
  open and unfinished jobs exist, removal is refused without cancelling anything so you can bring the folder
  back or confirm again; a chat answer in progress still refuses, and if stopping a job fails, removal is
  refused and the entry stays on the list). If the folder was moved and reopened at a new path after you
  loaded the list, a stale removal for the old path is refused so the reopened entry is not dropped.
- **Bringing a project back.** Open its folder again with `orange web --workspace <folder>` or the form
  on the **Workspaces** page (when a missing folder is back, or from its new path — even if the server
  still had the moved project open, as long as no job or chat is active; if a job or chat is active on the
  old path, Orange refuses and tells you to move the folder back or run `orange server stop` first). A
  project command run inside the folder (for example `orange inbox` or `orange direction set`) puts it back
  on the list — or switches the server to a moved folder without writing to the old path — because the CLI
  works on the folder you are in. If another project now lives at a moved project's old path, opening that
  path opens the project that is actually there as itself, and removing the old entry writes nothing into it.
  Removed projects do not reappear after a server restart.

**Copies of a project folder.** Every project has an ID in its `orange.toml`, and a copy of the folder made
in Finder or with `cp` has the same one. The ID belongs to the folder on the list. While that folder is
there, Orange opens no other folder with the same ID: a command in the copy, or opening it on the
**Workspaces** page, is refused with a message that names both folders, and nothing is written in either of
them. Then:

- **To work on the copy as a separate project**, run `orange workspace new-id <copy>`. After you confirm,
  the copy gets an ID of its own and goes on the list; the original is not touched. In the copy, jobs that
  were unfinished when you copied the folder are marked as failed (they belong to the original) and their open
  questions are withdrawn. Versions saved before the change stay in the history but can no longer be rolled
  back to. Orange does not save a version first. Both projects still have the same name: use the folder or the
  ID with `--workspace`, or rename one with `orange config set project.name NAME`. The copy keeps its settings, its research data and
  what was spent so far. Its chats are in the folder and are copied with it. If the original's cache was moved to
  this computer (`orange cache move`, 16.2), the chats stay with the original and the copy starts without them,
  unless both have used that cache, or the original cannot be found: then both have the chats made so far, and
  later chats are separate. The command says what happened and where other chats are.
- **To keep the copy instead of the original**, take the original off the list with
  `orange workspace remove <original>` and open the copy.
- To move or copy a project to another computer, `orange export` and `orange import --new-id` (16.1) avoid
  the question.

**Moved and replaced folders.** A project you moved needs no new ID: run a command in the new folder (or
open it once), and the list follows. `--workspace` with an ID or a name works only while the project is in
the folder on the list. When the folder is gone, or another project is in its place, Orange says so and does
nothing; it does not work on the other project. A folder given with `--workspace` always means the project
that is in it.

**A limit.** When the folder on the list cannot be found, for example because its drive is not connected,
Orange cannot tell a copy from a project that was moved. A copy opened then takes over the place on the list,
and later the original is the one that is refused. Its files are not changed; the same two commands sort it
out. If the original's cache was moved to this computer (16.2), the copy also shows the original's chats from then
on, and new ones are added there. The same happens when you open a copy before you open the original at its new
place, or put a backup in the place of the project. Orange does not guess whose chats they are; it deletes none
and says where they are: run `orange cache show` in the project that misses some, or `orange doctor` while Orange
refuses to open that project. If the original is still in its old place, `orange workspace new-id <original>` gives
both projects the chats; or take the copy off the list and open the original, which then has them again. Otherwise
copy them as `orange cache show` describes. One case Orange cannot help with: chats that are in the folder of a copy
which you renamed or moved afterwards. They are shown only there.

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

**Keep Orange's data elsewhere.** Set `ORANGE_HOME`. Workspaces can live in any folder. For a workspace
in a synced folder (iCloud, Dropbox …), on a network share or on an external drive, `orange doctor`
warns; keep its cache on this computer with `orange cache move` (16.2).

**The web page says the UI is not built.** The install source had no web build (for example, a
git install). Install the release wheels, or run `scripts/build_web.sh` in your checkout and then
`sh packaging/install.sh --source . --force`.
