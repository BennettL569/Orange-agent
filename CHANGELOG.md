# Changelog

All notable changes to Orange are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic versioning
(0.x: anything may still change). Plan references (§, M1a …) point to `docs/Orange-规划-v0.3.md`.

## [Unreleased]

### Added

- **Compute servers** (D7, §5.10; `docs/dev/COMPUTE.md`): `orange compute list|add|remove|test|default`
  and Settings → Compute servers. SSH servers are defined machine-wide in `[compute.backends.<id>]`;
  the connection test runs the system `ssh` (argv list, clean environment, no controlling terminal,
  no password or key stored; `BatchMode=yes` and `ConnectTimeout` also on every jump hop, which
  Orange builds as a ProxyCommand chain because `ssh -J` starts the hop without them) and reports
  OS, Python, CPUs, memory and GPUs, with a distinct message and hint for unknown / changed host
  keys, refused logins, timeouts and DNS failures. `local` describes this computer (Apple GPU,
  `nvidia-smi`). Backend plugins: entry-point group `orange.compute_backends`. Orange does **not**
  run experiments yet; the interfaces (`RunSpec`, `ComputeBackend`) are fixed. `RunSpec` names
  read-only data of the workspace (`data/`) in `workspace_inputs`.
- **Run import and evidence ledger** (§5.1, §5.10): `orange run import|list|show|mark` copies a
  folder of results computed elsewhere (`run.json`, `metrics.jsonl`, `metrics.json`, logs,
  artifacts) into `experiments/E<NNNN>-<slug>/runs/R<NNNN>/`, writes the authoritative `run.json`
  with provenance (`partial` when fields are missing) and appends the metric values to
  `results/ledger.jsonl`. Runs can be marked `for_paper` or `void` (final, never citable). The
  imported `run.json` is kept as `run.source.json`; importing the same files twice is refused
  (`run.already_imported`, `--allow-duplicate` overrides); files that change while they are copied
  abort the import. JSON Schemas in `schemas/compute/`. The point page lists its runs.
- **Writing package** (plan M1a node 2, §5.11; `docs/dev/WRITING-PACK.md`): `orange paper pack P0007
  [P0012 …] [--venue ID] [--out PATH] [--zip]`, `POST …/papers:pack`, an **Export writing package**
  button on the point page, and tick boxes in the List view of Research points for several (at most 20).
  The package holds `manifest.json` (format `orange-writing-pack` version 1, Orange version,
  `created_at`, the points' revisions, SHA-256 of every file; JSON Schema in `schemas/papers/`), a
  README in the agent language with honesty notes (verified / inconclusive / unverified claims, open
  questions, warnings), the cards, `references.bib` + CSL-JSON with only verified library entries
  not known to be retracted (each with its verification record; entries whose retraction status is
  unknown or that carry an expression of concern are flagged; retracted, unverified and missing works
  listed in `excluded.json`), the linked runs' `run.json` (only a regular file inside the workspace
  that is a valid run record, never through a link) and ledger entries (void runs left out), the
  target's requirements (scope, length, AI-use policy) and an outline skeleton from the paper-drafting
  skill for the paper type. Never third-party PDFs or full texts. Unknown points are refused; points
  that did not pass verification are packed with a warning. Local paths given with a point stay out.
  Same state, same files (only `created_at` differs, plus the venue files once profile data expire);
  nothing is ever overwritten; `papers/packs/` is git-ignored.
- **Cost baseline** (M0 P1-4; `docs/dev/COST-BASELINE.md`): `orange budget report [--job J]
  [--since DATE] [--json]`, `GET …/budget/report` and a compact table in Settings → Budget: P50 / P90
  of tokens, cost and literature requests (per service) per point, per point including its share of
  the exploration, per verification and per stage (rows per point, per card before it is a point, or
  per job; screening and pre-score calls now carry the card), and the check of the median verification cost
  against the new `[budget] verify_cost_target` (default 5 in the budget currency; a target, not a
  limit). Literature requests (retries included, cache hits apart) are now counted per job and point:
  one `budget.literature_used` event per lookup step. `scripts/cost_baseline.py` explores N points on
  a scratch workspace (demo runtime by default, `--runtime real` with configured keys, capped by
  `--max-cost`, 30 CNY by default for real runs) and writes the report to `evals/results/`.
- **Self-hosted model servers** (§5.9, §5.18): `orange provider add … --self-hosted`,
  `orange provider self-hosted ID [--off]`, a checkbox / button in the web settings. Providers report
  `locality` (`this_machine`, `own_server`, `remote`); the settings show "Your server <host>". The
  flag is bound to the host it was given for (`self_hosted_host`): a changed `base_url` counts as a
  server on the network again until confirmed. Plain `http` to a public address is never "your
  server".
- **M0 P0-2 crash drill** (§6): `scripts/m0_crash_drill.py` kills a real demo-mode server with
  `kill -9` at 10 seeded-random moments (model calls, literature searches, a blocking question,
  the verify job, report writing), restarts it each time and checks recovery time, duplicate events,
  the blocking question and the budget ledger against the demo provider's bill. Results and how to
  rerun: `docs/dev/M0-CRASH-DRILL.md`. Recovery counts only once DBOS has dispatched every live
  workflow again (`recovery_attempts`), also for a job that waits for an answer; every kill must hit
  its phase, and the ledger is reconciled with the bill per model call. Demo mode gained
  `ORANGE_DEMO_LITERATURE_LATENCY_S` and `ORANGE_DEMO_TRACE` (a JSONL trace of the simulated
  provider, with its bill).
- **Mirrors for mainland China** (§5.16): `install.sh --mirror cn` (Tsinghua TUNA PyPI, npmmirror
  Python builds, uv from the PyPI mirror; checked on 2026-11-28), and `--pypi-mirror`,
  `--python-mirror`, `--uv-mirror URL|pypi`, `--mirror none`, with matching variables. The settings are
  remembered in `~/.orange/runtime/install.toml` and reused by the next run; `orange self update`
  prints the upgrade command with them, and `orange doctor` shows the mirrors in effect. The sha256 of
  the pinned uv is now in the installer (GitHub tarballs and PyPI wheels), so a mirror cannot change
  it. `[mirrors]` app settings (`preset`, `pypi_index`, `python_downloads`, `hf_endpoint`,
  `modelscope_endpoint`, `model_source`) for the optional components, with `orange_core.mirrors`.
- **Installation test** (M0 P1-7): `packaging/install_test.sh` installs as a new user (home under a
  Chinese path with a space), times download → `orange init`, runs a demo session and measures the
  installed size (`packaging/measure_install.py`). `.github/workflows/install-test.yml` runs it monthly
  on Ubuntu 24.04, macOS arm64 and Windows + WSL2, plus an informational `--mirror cn` job.
- `literature_scout.search_terms`: before the quick verification of a point without search queries
  (one you added), the `literature_scout` model suggests 2–4 keyword queries in the field's vocabulary;
  only the keywords reach the literature services, and they are kept as the point's search queries.
  `[literature] query_expansion` (default `true`) switches it off; it is skipped when the role has no model. Older runs replay without the new step.
- `evals/diagnose_novelty.py`: where is the source paper of each novelty item, and why is it missed
  (raw scratch recordings outside the repository); novelty-prior reports `recall_at_10_expanded` under
  `--runtime real`; a no-leakage test of the novelty runners.

### Changed

- The 300 MB core-size target of §5.16 / P1-7 was dropped (decision of 2026-11-29). The installation
  test (`packaging/install_test.sh`, `install-test.yml`) still measures and reports the installed size
  but no longer has `--max-core-mib` / `--size-gate` or a size verdict.
- `[privacy] local_models_only` no longer treats a `kind = "local"` provider on a private-network
  address (`10.x`, `192.168.x`, `gpu-box`, `*.local`) as local unless the user marked it
  `self_hosted`. Loopback addresses (`localhost`, `127.0.0.1`, `::1`, e.g. an `ssh -L` tunnel) are
  still local. The refusal (`models.local_only`) now names the fix: `orange provider self-hosted ID`.
- Run artifacts (`experiments/*/runs/*/artifacts/`) are git-ignored.
- New workspaces also ignore `papers/packs/` (writing packages); the first export adds it to older ones.
- **Novelty literature lookup** (explore card screen and quick verification; M0 P0-1 ①,
  `docs/dev/NOVELTY-RETRIEVAL.md`): besides the short all-terms keyword queries, one any-term query of
  the card's strongest keywords (only words the other queries send anyway), 20 instead of 10 works per
  query and source, the OpenAlex citation-graph neighbours of the first hits (works the best hits
  cite in common, works citing two of them; only public ids are sent, ≤ 3 credits), and a local BM25
  ordering of the whole pool against the full card on this machine. Privacy defaults are unchanged;
  with `external_search = "full"` OpenAlex also gets one semantic search of the card. Measured live on
  2026-11-29 (`keywords_only`): novelty-prior recall@10 0.2 → 1.0 on the gold set and 0/5 → 4/5 on the
  reviewer's cards — both development sets, not a held-out result; the offline gate, first measured on
  fixtures without abstracts (retrieval order only: 0.2), now replays the live ranking (1.0, see the
  abstract profiles below). A lookup costs ≤ 23 OpenAlex credits instead of 20.
- Evals: the novelty-prior and novelty-fresh fixtures were re-recorded with OpenAlex (2026-11-29);
  `summary.json` names the replayed recording of each literature set (`fixture_digest`). A
  re-recorded set is still compared with its baseline; only a fixture whose header names the
  recording it replaces (`replaces`) is a warning instead. novelty-fresh's fixture declares 6 OpenAlex
  list calls it could not record yet (`not_recorded`; credits), reported in a note.
- **Evals: the offline novelty gate replays the live ranking** (`docs/dev/NOVELTY-RETRIEVAL.md` §8).
  The local ordering reads an abstract only through its term profile (length, word count, term counts;
  `orange_core.literature.terms.AbstractProfile`), built from the text on this machine or read from a
  stored profile in the record (`Work.abstract_profile`) — one code path for the pipeline and the evals;
  no live ranking changed (56 item replays of the raw recordings, identical). Recordings of the novelty
  sets now store, in place of each abstract, its profile over the set's card terms only (salted 48-bit
  hashes; no text, no word or word pair that is not a card term), and every fixture loses free-text
  affiliations and e-mail addresses (contact data). On every raw recording of 2026-11-28/29 the
  sanitised replay gives the same complete ranking and the same requests as the live one (56/56,
  `evals/replay_equivalence.py`). The novelty-prior fixture was rebuilt (`evals/rebuild_fixture.py`):
  offline recall@10 0.2 → **1.0**, every source at its live rank; np-02's two OpenAlex list calls stay
  declared as not recorded (no credits left on 2026-11-29). novelty-fresh keeps a fixture without
  profiles until it is re-recorded (its OpenAlex part was recorded before profiles existed); its report
  says so. No privacy default changed. Review fixes: the fixture tests now refuse a profile vocabulary
  wider than the set's current card terms (the salt is public, so that restriction is what protects
  the abstracts); re-sanitising a fixture drops the keys of terms a card lost and re-hashes kept ones
  under a new salt, and its header names only the terms every profile keeps; the `incomplete` mark of
  a fixture's profiles follows the exchanges recorded before it had profiles (`no_abstract_profiles`)
  instead of never clearing.

### Fixed

- **Novelty lookup** (review of the change above): an agent point's search queries no longer include
  the lookup's own any-term query or, with `external_search = "full"`, the semantic search's card
  text (later verifications re-sent them as keyword queries); a work whose record has no abstract
  keeps its retrieval place when its title contains every key term of a query, instead of always
  falling behind the works with an abstract.
- Evals: novelty-fresh no longer expands the citation graph from the source paper or from works
  published after the cutoff; `evals/run.py --record-missing` no longer lets the local OpenAlex credit
  gate refuse requests the fixture holds, and never adds a 429 to a fixture.

- **Budget ledger after a crash**: a model request in flight when the server died, and a call
  re-executed because its step was not recorded, were billed by the provider but missing from the
  ledger (the first drill run measured 7.3 % under the bill, with 8 kills). Every execution of a
  durable call is now charged; one that never returned is charged as `interrupted` (estimated, with
  the cost of the execution that followed). After the fix the drill measures 0.000 %.

- `install.sh` stopped with `unbound variable` on macOS whenever its messages were in Chinese (the
  default for a Chinese locale): `$VAR（` made bash read the full-width parenthesis as part of the name.
- `install.sh` created `~/.orange` with mode 0755; it is now 0700, as Orange expects (§5.17).

### Known limitations

- Third-party packages are pinned by version but not hash-checked at install time (`uv tool install`
  ignores hashes in constraint files).

## [0.1.0] — 2026-11-27

First build: the M0 technical validations, M1a node 1 (the research-point engine, driven from the
CLI) and parts of node 2 (the web board). For personal use.

### Added

- **Workspace and state** (§5.1, §5.19): `orange init` creates the project layout. An append-only
  event log (`.orange/events/YYYY-MM.jsonl`) with idempotency keys is the source of truth, and a
  rebuildable SQLite projection (`.orange-cache/state.db`) sits on top of it. Also: `orange.toml`
  with a schema version, `orange migrate`, `orange doctor --rebuild`, `orange export`.
- **Research direction** (§5.5): a 6-item clarification checklist computed by an analyze job. A
  rough direction gets a domain scan (OpenAlex retrieval plus an LLM synthesis of 3–8
  sub-directions whose key works must come from the retrieved set) and a scope question. A detailed
  direction gets one blocking question per missing item, and the answers go to
  `direction/clarifications.md`.
- **Autonomous exploration** (§5.5), as durable DBOS jobs, in rounds:
  - three explorer perspectives;
  - fuzzy deduplication against points and negative memory;
  - a literature novelty screen that discards hallucinated keys;
  - judge-panel scoring (≥ 3 judges, ≥ 2 families);
  - UCB top-k selection;
  - verification and venue assessment.

  Stops at the time window, budget, round limit or idle rounds. Pause / resume / cancel; reports in
  `direction/reports/<job>.md`; live `job.progress` with stable phase and activity keys.
- **Verification**: quick depth (wider literature search, novelty re-check, reasoning verification
  by ≥ 2 model families). Standard and deep fall back to reasoning verification and record why; deep
  adds a third family and assesses every target.
- **Research points** (§5.2–§5.4): the full state machine with flags (needs_input, paused, failed,
  stale), seven scoring dimensions with evidence, graded conclusions, user-added points (card
  completion, point-level questions), pin / select / archive / restore, generated
  `points/<id>-<slug>/point.md` views and `orange point sync`.
- **Venues** (§5.4): 15 tier profiles (CCF A/B/C, SCI JCR Q1/Q2, EI, PKU core, workshop) and 3
  venue profiles (NeurIPS, ICLR, JCP), target venues with priorities (`orange venue …`), the save
  rule, gap lists.
- **Questions** (§5.6): a typed inbox. Code rules decide what blocks; a point-level question
  blocks only its point. `orange inbox` / `orange answer`.
- **Models** (§5.7, §5.9): Model Registry with 16 provider presets, a models.dev catalog snapshot,
  three-level role routing, fallbacks, judge-panel diversity rules, keys in the system keyring
  (encrypted-file fallback, `ORANGE_SECRET_<ID>` for CI). Only `orange-runtime` imports pydantic-ai.
- **Literature** (§5.8): OpenAlex, Crossref, arXiv and DBLP sources with rate limits, an HTTP
  cache, polite-pool e-mail and a keywords-only privacy mode; `orange api` also stores Unpaywall and
  Semantic Scholar credentials.
- **Budget** (§5.9): metered runtime, cost ledger by role / stage / point / model / day, a job pauses
  when its budget is exhausted, `orange budget raise`.
- **Knowledge packs and skills**: built-in, user and project layers, `orange kb`, `orange skill`,
  built-in skills under `content/skills/`.
- **Local server** (§5.17): FastAPI on 127.0.0.1 only, Host / Origin checks, `X-Orange-Client` on
  mutations, a 0600 token file, a single-use web login code → HttpOnly cookie, REST + SSE
  (contiguous `seq`), app settings API (`GET/PATCH /api/config`), AG-UI chat with approvals, orphaned-job
  handling, zero telemetry.
- **CLI** (Typer + Rich): every command above, `--json` output, English and Chinese.
- **Web board** (React + Vite): workspaces, overview, point board and detail, inbox, direction,
  exploration panel, settings (including target venues), chat; English and Chinese.
- **Demo mode** (`ORANGE_RUNTIME=demo`): the whole flow offline with scripted models and canned
  literature, no API keys.
- **M0 validations as tests**: DBOS crash recovery (P0-2), runtime contract tests (P0-3), web
  skeleton (P1-6), security self-test (P1-8). About 3,900 tests, none of which call an LLM or the network.
- **Packaging** (§5.16): `scripts/build_release.sh` builds five wheels; the web UI is in the
  orange-server wheel and the content (prompts, locales, venue profiles, catalog, skills) in the
  orange-core wheel. `constraints.txt` is exported from `uv.lock`, and `SHA256SUMS` lists the
  checksums. `packaging/install.sh` is a one-line installer: pinned uv, Python 3.12, mirror
  support, no automatic updates. `packaging/smoke_test.sh` runs a sandboxed install test.
- **Docs**: README (Chinese and English), user guides (`docs/user-guide/`), engineering contract
  (`docs/dev/ARCHITECTURE.md`), pipeline design (`docs/dev/EXPLORE-PIPELINE.md`), CI and licence
  policy (`docs/dev/CI.md`).

### Not yet built

MVE experiment runner (only a local-subprocess `RunSpec` skeleton), writing and LaTeX, the Word
channel, review, Docker / SSH executors, Elo tournament, Zotero, optional components (local
embeddings, MinerU, GROBID, TeX), desktop shell, TUI chat, native Windows, downloads by `orange self
update` (it only prints instructions).

### Known limitations

- Releases ship wheels only: an sdist of orange-core cannot rebuild its bundled content (see
  `packaging/README.md`).
- Installs from git include no web UI, because the built assets are not committed.
- `orange self update` suggests `uv tool upgrade orange-cli`. That command is a no-op for
  installer-based installs; re-run the installer with `--force` instead.

[0.1.0]: https://github.com/BennettL569/Orange-agent/releases/tag/v0.1.0
