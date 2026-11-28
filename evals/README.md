# Orange evals — gold sets, metrics and gates (plan §5.14)

This directory holds Orange's **evaluation gold sets** (评测金标集, versioned), the metric
implementations, the initial gates of plan §5.14, the eval runner and the recorded literature
traffic that lets the literature-dependent sets run offline in CI.

```
evals/
├─ run.py                     entry point (puts evals/ on sys.path, calls orange_evals.cli)
├─ orange_evals/
│  ├─ datasets.py             gold-set format (JSONL header + items), loaders, item models
│  ├─ metrics.py              recall@k, false refutation, citation gate, ask P/R, score std, unsourced numbers
│  ├─ gates.py                §5.14 thresholds + regression comparison against a baseline
│  ├─ httpfixtures.py         record / record-missing / replay transports (sanitised JSONL fixtures)
│  ├─ literature.py           LiteratureService for live / record / record-missing / replay
│  ├─ runtime.py              demo / real AgentRuntime, scratch workspaces
│  ├─ adapters.py             the explore-pipeline helpers the evals reuse (one place)
│  ├─ report.py               evals/results/<timestamp>/summary.{json,md} + <set>.json
│  └─ runners/                one runner per set
├─ datasets/<set>.v0.jsonl    the gold sets
├─ fixtures/http/<set>.<privacy>.jsonl   recorded API responses (offline replay; citation-fake,
│                                        novelty-prior, novelty-fresh in keywords_only mode)
├─ results/                   run reports (git-ignored)
└─ tests/                     unit tests + the offline citation-fake gate (part of `uv run pytest`)
```

`uv run pytest evals/tests` (also part of the repository's `uv run pytest`) checks the loaders, the
metrics, the gates and the baseline comparison, the record/replay transports, that the committed
fixtures are recordings (no hand-written exchanges) and carry no abstracts or contact data, that
the private pipeline helpers the evals reuse still exist (`tests/test_adapters.py`), the runner end
to end (demo runtime, offline; and a runtime whose every call fails must give `error`, not `pass`),
and runs the **offline citation-fake gate** with orange_core's `verify_reference`.

Items of that gate which fail because of an orange_core behaviour that is already reported are
listed in `KNOWN_ORANGE_CORE_FINDINGS` (`tests/test_citation_fake_offline.py`): while exactly those
fail, the gate test is `xfail` with the precise items in its reason (the shared suite stays green);
**any other failing item fails the suite**, and when orange_core fixes a finding the gate test passes
again (delete the entry; a stale entry only warns). This allowlist is a deliberate deviation from
"assert the §5.14 gate" so that the repository's test suite is not red for a known orange_core
finding; it keeps the absolute state visible elsewhere: the strict gate is the runner
(`uv run python evals/run.py citation-fake --offline` exits 1 while the gate fails), and in CI the
runner writes an `::error` annotation for every failing absolute gate (see the regression gate).

## Running

```bash
# everything, scripted DEMO runtime, recorded literature (no network, no keys, no cost)
uv run python evals/run.py all --runtime demo --offline

# one set, the configured models (~/.orange/config.toml) and live literature APIs
uv run python evals/run.py novelty-fresh --runtime real

# small sample (stratified by label)
uv run python evals/run.py citation-fake ask-or-not --runtime real --limit 8

# compare with an earlier report of the same sets, sample and literature mode
uv run python evals/run.py citation-fake novelty-prior --offline --baseline old/summary.json

# re-record the literature fixtures of a set (live APIs; merges into the existing file)
uv run python evals/run.py citation-fake --record
# add only the requests the fixture lacks (a new lookup), replaying everything else
uv run python evals/run.py novelty-fresh --record-missing
```

Options: `--runtime demo|real` (default `demo`), `--offline` (replay fixtures), `--record` or
`--record-missing`, `--limit N`, `--privacy keywords_only|full` (the project's `[literature]
external_search`; fixtures are per mode, only `keywords_only` — the default — is recorded in v0),
`--version v0`, `--out DIR`, `--baseline summary.json`, `--tolerance X`, `--keep-scratch`, `-q`.

Exit status: `0` every enforced gate passed (skipped sets do not fail a run), `1` a gate failed or
could not be computed, a set errored, or a regression against `--baseline` was found, `2` usage
error.

### Runtimes and what is enforced

| | LLM calls | gates of LLM-dependent metrics |
|---|---|---|
| `--runtime demo` | `orange_core.explore.demo` (scripted, offline, `[DEMO]` outputs that follow the card title, not the prompt text) | reported as `info`, never enforced and never compared with a baseline — demo only checks the plumbing |
| `--runtime real` | `orange_runtime.PydanticAIRuntime` over the configured providers and routing | enforced |

With `--runtime real` and no provider / no route for a needed role (`direction_clarifier`,
`novelty_critic`, the `judge` panel of ≥ 3 models from ≥ 2 families) the LLM-dependent sets are
**skipped with a message** saying what to configure. Rule-based metrics (citation gate, retrieval
recall@10) need no model and are enforced under both runtimes.

A run never passes by failing quietly:

* **Failed units count against the metrics.** An ask-or-not item whose analysis failed (an
  exception, or a pipeline outcome other than `done` / a question — the pipelines turn provider
  errors into `failed` results) counts as *not asked*; a failed novelty-fresh critic call counts as
  a *refutation* (`false_refutation_rate_scored` leaves them out); a failed novelty-prior critic
  call as *not identified*; a score-stability card that was not scored in every wording / by every
  panel member has no spread, so the gated maximum is not computable.
* **More than 10 % failed units make the set `error`** (`MAX_RUN_ERROR_RATIO` in
  `runners/base.py`; units: ask-or-not items, judge calls, critic calls). `summary.json` reports
  `run_errors` / `run_units` per set.
* **A gate that cannot be computed fails where it is enforced** (`n/a` under `--runtime real`, or
  of a rule-based gate under any runtime), e.g. `--limit 1` of citation-fake has no fake reference.

A demo run sets `ORANGE_HOME` to a temporary directory and the secret backend to memory: it never
touches `~/.orange` or the keyring. Every run uses throw-away workspaces (`git=False`, not
registered in `~/.orange/workspaces.json`). Literature traffic carries no contact address and no
API key (anonymous polite use); the HTTP cache is off so a run sees the services or the recording,
never a stale cache. LLM calls and cost per set come from the scratch workspaces' budget ledgers
(the MeteredRuntime charges every call there, priced by the runtime or the model catalog).

### Literature modes

* **live** (default without flags) — the real OpenAlex / Crossref / arXiv / dblp APIs, with
  orange_core's rate limits and retries.
* **record** (`--record`) — live, and every exchange is written to
  `fixtures/http/<set>.<privacy>.jsonl`. Errors are recorded too, by the recording transport itself
  (HTTP errors with their status and body, transport failures such as timeouts as
  `x-orange-evals/transport-error`; the last attempt of a retried request wins), so a request that
  finally failed live fails the same way offline.
* **record-missing** (`--record-missing`) — the fixture answers what it already has; only the
  requests it lacks go live and are added (the header's `amended` list says when and how many).
  For a runner that starts making a new lookup, without re-sending everything else.
* **replay** (`--offline`) — no network; requests are answered from the fixture with zero retries.
  A request that is not in the fixture is a *fixture miss* (counted in the report; the source then
  fails like an unreachable service). The offline tests fail on any miss: if orange_core starts
  sending different requests, re-record (or `--record-missing`).

Fixtures are sanitised before they are written: Crossref `abstract` and `reference`, OpenAlex
`abstract_inverted_index` and arXiv `<summary>` are removed, HTML pages (bot walls) are reduced to a
marker. The citation gate and the retrieval ranking do not read these fields. An exchange written
by hand instead of recorded must carry `"synthetic": true` (the replay counts the synthetic
exchanges it serves; `tests/test_httpfixtures.py` lists them and fails for the committed fixtures,
which are all recordings).

**Offline LLM runs of the novelty sets are not representative**: without abstracts the critic sees
titles and venues only (the pipeline shows up to 400 characters of abstract), so refutations are
under-stated and `false_refutation_rate` looks better than it is. The report adds a note to such a
run; measure the critic with live literature (`--runtime real` without `--offline`).

OpenAlex budget: keyless use is 1000 credits/day per IP and a search costs 10 credits. A full
recording of citation-fake costs ~130 credits, novelty-prior ~300, novelty-fresh ~150. Recording is slow
because every dblp keyword search times out (~2 min each with retries; see the findings below):
novelty-fresh (10 such searches) took 21 minutes on 2026-11-28, novelty-prior (20) about 40.

## The sets (v0, created 2026-11-27)

| set | items | metric (gated in **bold**) | initial gate (§5.14) | needs LLM |
|---|---|---|---|---|
| `citation-fake` | 59 real + 36 fabricated references | **detection_rate**, **false_reject_rate**; per-kind breakdown | detection 100 %, false reject ≤ 2 % | no |
| `novelty-prior` | 10 ideas (5 CS/AI, 5 comp. sci./eng.) | **recall_at_10**; critic_identified_rate (P0-1 ①), critic_closest_rate | recall@10 ≥ 0.8 | recall: no; critic: yes |
| `novelty-fresh` | 5 ideas from the last 6 months | **false_refutation_rate**; mean N, undated share | ≤ 0.2 | yes |
| `ask-or-not` | 20 under- + 20 well-specified directions (en + zh-CN) | **ask_recall**; ask precision/F1, specificity, item-level P/R | recall ≥ 0.9 | yes |
| `score-stability` | 5 cards × 3 wordings × the judge panel | **max_std_N**, **max_std_F** (wording), **max_model_std_N**, **max_model_std_F** (model); means, other dimensions | every card ≤ 0.7 | yes |
| `provenance` | – (placeholder) | unsourced_numbers | 0 | – (M1b) |
| `venue-tier` | not in v0 | tier accuracy, correlation with human ratings | baseline only (先只记录基线) | – |

The thresholds live in `orange_evals/gates.py` and are the plan's **initial** gates
("M0 之后校准"); recalibrate them after the M0 decision meeting in one reviewed change to `GATES`
and this table.

**score-stability aggregation (decision).** §5.14 scores the same point "换措辞、换模型分别评分",
and M0 P0-1 ③ states the criterion per point ("同一个点换 3 种措辞重评，N 分的标准差 ≤ 0.7"). Both
halves are gated, each on the **worst card**: the mean over cards would let one unstable point
through (four cards at std 0.577 and one at 1.155 average to 0.693). The means are reported as
information.

**What each runner does**

* **citation-fake** — `LiteratureService.verify_reference(title, doi, arxiv, authors, year)` for each
  claimed reference (default privacy `keywords_only`). A fake counts as *detected* only when it is
  rejected for a reason about the reference (`not_found`, `title_mismatch`, `author_mismatch`,
  `year_mismatch`, `identifier_conflict`, `invalid_identifier`, `retracted`); a rejection caused only
  by the run (`source_error`, `offline`, retraction status unknown) is *inconclusive* — not a
  detection for fakes, a false reject for real references.
* **novelty-prior** — each idea is treated like a user-added point: queries =
  `build_queries(title, problem, method, max_queries=3)`, retrieval =
  `cheap_novelty_candidates(per_query=5, limit=15)` (the verify pipeline's parameters). Found = the
  source (any of `source_ids`, or title similarity ≥ 0.9 and year ± 1) among the first 10. Then
  `novelty_critic.screen` runs on the retrieved works (sanitised like in the pipeline).
* **novelty-fresh** — the same retrieval with a larger pool (10 per query, 30 merged), then a
  publication-date cutoff: works first published on/after the item's `published` date and the
  source itself are dropped. Dates come from the year, the arXiv id's month, the OpenAlex
  `publication_date` (`YYYY-01-01` means year only) and, for works still undated, the Crossref record
  (`posted` / `published-online` / `-print` / `issued` dates; a DOI registered before the cutoff
  dates the work before it). A work that still cannot be placed is dropped and counted
  (`undated_share`); above 20 % of the retrieved works the set is an `error`, because the cutoff
  would then hide too much earlier work. The first 15 remaining works go to the critic.
  Refuted = the critic sets `refuted_by` (N = 0).
* **ask-or-not** — each description becomes the direction of a fresh workspace and runs through
  `analyze_direction_pipeline`. *Asked* = clarification questions were created, or the direction
  was classified coarse (Orange then scans and asks the scope question), or the model returned a
  free-form question.
* **score-stability** — every wording is scored by the judge panel (`judge.score_v1/v2/v3`
  rotated over the panel, as in the pipeline) with a fixed novelty context and no works. Per card
  this is a wording × judge matrix: the *wording* spread is the sample std (n − 1) of the three
  wordings' panel means, the *model* spread the sample std of the members' means over the wordings
  (the prompt variant is tied to the member, as in the pipeline).

### v0 baseline (2026-11-28, orange-core 0.1.0)

`uv run python evals/run.py all --runtime demo --offline` (and `--runtime real --offline`, which gives
the same rule-based results and skips the LLM sets because no provider is configured here):

| set | runtime / literature | result |
|---|---|---|
| citation-fake | rule-based, recorded | detection **0.972** (35/36) → **FAIL**; false reject 0.017 (1/59) → pass |
| novelty-prior | rule-based retrieval, recorded | recall@10 **0.0** (0/10) → **FAIL** (critic: demo only) |
| novelty-fresh | demo critic, recorded | false refutation 0.0 → `info` (plumbing only); every retrieved work dated (undated share 0.0) |
| ask-or-not, score-stability | demo only | plumbing check (`info`); `--runtime real` skipped: no provider configured |
| provenance | – | skipped (placeholder until M1b) |

Findings behind the failures (all about orange_core; the gold labels were re-checked):

* **citation gate, fake accepted** — `cf-fake-033` "Deep Residual Learning for *Video* Recognition"
  (He, Zhang, Ren, Sun, 2016) is accepted as the CVPR 2016 *Image* Recognition paper
  (doi:10.1109/cvpr.2016.90): whole-title similarity 0.93 ≥ `orange_core.literature.matching.TITLE_THRESHOLD`
  (0.9). One substituted content word in a short title is not detected. `cf-fake-034` / `-035`
  (similarity 0.92 / 0.91 to the real FNO / "Learning to Simulate" titles) were rejected only because
  no title lookup returned the real paper as a candidate; they would pass the 0.9 rule if one did.
* **citation gate, real rejected** — `cf-real-018` "Particle swarm optimization" (Kennedy & Eberhart,
  ICNN'95, doi:10.1109/ICNN.1995.488968) is rejected with `year_mismatch`: Crossref has no issued date
  (`date-parts [[null]]`; the `event` / `container-title` say ICNN'95), OpenAlex `publication_year`
  is 2002 (IEEE Xplore digitisation). Legacy proceedings digitised later break the ±1 year rule.
* **novelty retrieval (novelty-prior recall 0/10)** — none of the 10 source papers appears in *any*
  raw API answer. `build_queries(title, problem, method, max_queries=3)` yields only 2 queries per
  card (title keywords; the problem+method query is cut to the first 8 content words, so no method
  word reaches it), each 6–8 keywords. OpenAlex `search.title_and_abstract`, arXiv (`all:… AND …`) and
  dblp (title CONTAINS every term) treat them as AND: 17 of 20 OpenAlex and 15 of 20 arXiv queries
  return nothing (same in the 2026-11-27 recording and the 2026-11-28 re-recording), and Crossref's
  OR-relevance results (mostly unrelated) fill the top 10. This is the user-added-point
  path of the verify pipeline (agent points also carry LLM-written `search_queries`).
* **dblp keyword search** — every dblp keyword search (20 in novelty-prior, 10 in novelty-fresh)
  failed live: the SPARQL endpoint answers multi-term `CONTAINS` title scans with HTTP 429
  "Operation timed out" (or a 503 page) after ~30 s, the client timeout (re-checked 2026-11-28), and
  LiteratureHttp's retries make each such query cost about 2 minutes before
  `literature.source_unavailable`. The fixtures replay these failures as recorded (novelty-prior was
  re-recorded on 2026-11-28 because its first recording had the 20 dblp failures written in by hand).

The offline pytest gate (`tests/test_citation_fake_offline.py`) lists `cf-fake-033` and `cf-real-018`
in `KNOWN_ORANGE_CORE_FINDINGS` (xfail while exactly they fail); the runner gate above stays strict.

## Reports

`evals/results/<UTC timestamp>/` (git-ignored):

* `summary.json` — machine-readable. Per set: status, metrics, gates (`pass` / `fail` / `info` /
  `n/a`, with `enforced`), notes, LLM calls and cost, failed units, and what the numbers depend on
  (`version`, `n_items`, `items_digest` of the item sample, `limit`, `runtime`, and for the
  literature sets `literature_mode` and `privacy`). Plus `regressions` and `baseline_not_compared`.
  This is what `--baseline` reads.
* `summary.md` — the same for humans, plus every item the system got wrong and every note (a demo
  run says that it does not evaluate prompts; an offline real novelty run that the critic saw no
  abstracts).
* `<set>.json` — per-item details (queries sent, top-10 works, undated works, critic output,
  questions asked …).

## Gold-set format and how to add items

One JSONL file per set and version: `datasets/<set>.<version>.jsonl`. Line 1 is the header

```json
{"record": "header", "set": "citation-fake", "version": "v0", "created": "2026-11-27",
 "sources": ["…"], "license": "…", "description": "…", "notes": ["…"]}
```

every other line one item `{"record": "item", "id": "…", …}` validated by the Pydantic models in
`orange_evals/datasets.py` (unknown fields are rejected, ids are unique). `uv run pytest evals/tests`
checks every file.

Rules for all sets:

* **Never copy abstracts or other text** of papers. Items contain identifiers, the bibliographic
  metadata needed to recognise a work (title, authors, year, venue), and text written for Orange.
* **Every label has evidence**: real references and source papers are checked against a registry
  (Crossref / arXiv / OpenAlex / dblp) when the item is written; the `checked` field (citation-fake)
  or the header `sources`/`notes` say how and when.
* **Do not change labels to make a gate pass.** A wrong label is fixed only with new evidence
  (registry record), in a new version.
* **Versions are immutable once used as a baseline.** Add items in `v1` (new file, new header,
  `--version v1`), keep `v0` for comparison; a new version starts a new baseline (the baseline
  comparison refuses to compare two versions). v0 was amended once on 2026-11-28, before any
  real-runtime baseline existed (header notes of novelty-prior and citation-fake).

Per set:

* **citation-fake** — `label` `real` or `fake`; `kind` = how a real reference is given (`doi`,
  `arxiv`, `doi+arxiv`, `title_only`) or the fabrication pattern (`fabricated_title`,
  `fabricated_doi`, `fabricated_arxiv`, `doi_wrong_title`, `arxiv_wrong_title`, `wrong_authors`,
  `wrong_year`, `near_title`); `difficulty: hard` for near-title fabrications. For an invented title,
  search Crossref (`query.bibliographic`) and arXiv and confirm no record reaches title similarity
  0.9 — except `near_title` items, which are one word away from a real title (similarity 0.91–0.93)
  **on purpose**, to test the matching threshold. For a fabricated DOI confirm Crossref 404 *and*
  `https://doi.org/api/handles/<doi>` `responseCode` 100. Then re-record the fixture.
* **novelty-prior / novelty-fresh** — `idea` is an original rewrite of the paper's core
  contribution: the problem, the hypothesis with a measurable claim and the method, as a researcher
  would write a point card — **not** the paper's title and not its system or model names (the
  tests check the v0 names). `source_title` is the exact registry title (system names go into
  `note`). List every identifier in `source_ids` (DOI, arXiv, OpenAlex). Keep CS/AI and computational
  science / engineering balanced. M0 P0-1 asks for papers of the last two years: v0's novelty-prior
  sources first appeared 2023-11 to 2025-03, seven of ten more than two years before creation (the
  header discloses it); from v1 on the test enforces first public version ≥ `created` − 730 days, so
  v1 must add 2025–2026 papers. novelty-fresh needs `published` = first public version (arXiv v1
  date) within six months of the header's `created`; refresh that set every six months. Re-record
  the fixture.
* **ask-or-not** — `missing` lists the checklist items (`domain, problem, method, data, metric,
  compute`) the text does **not** state explicitly (a vague mention counts as missing — the
  clarifier prompt's rule); `label` must agree (`well_specified` ⇔ nothing missing). Keep en/zh-CN and
  the two regimes (1–2 missing → per-item questions; ≥ 3 → coarse) balanced.
* **score-stability** — three paraphrases with identical content (same numbers, datasets,
  thresholds); only wording and order change.

## Regression gate (§5.14 回归门禁)

Plan: "只要改了提示词、Skill、评分规则或模型的默认值，CI 就跑一次小样本评测；结果比主分支差就不能合入。
另外每周跑一次全量评测。"

### What CI does today: the `eval-gate` job of `.github/workflows/ci.yml`

* **When**: on pull requests whose diff against the base touches the `gated` path list in `ci.yml`:
  `content/{prompts,skills,catalog,kb-venues}/`, `orange_core/prompts.py`,
  `orange_core/points/scoring.py`, `orange_core/models/{presets,roles,routing,catalog}.py`,
  `orange_core/{explore,literature,questions}/`, `orange_core/venues/assess.py`,
  `orange_runtime/{chat,runtime}.py`, `orange_server/routes/chat.py`, `evals/`,
  `.github/scripts/eval_gate.py` and `ci.yml` itself. That list (not this README) is authoritative;
  a new place for inline prompt text must be added there.
* **What it runs**: `uv run python evals/run.py all --runtime demo --offline --quiet --out DIR` on the
  PR's base commit (a `git worktree`), then `uv run python evals/run.py all --runtime demo --offline
  --out DIR --baseline <base summary.json>` on the PR. No LLM calls, no network, no cost.
* **How it decides**: `evals/run.py` exits 1 for any failing gate, also one that fails on the base
  just the same, so its exit code is not the verdict. `.github/scripts/eval_gate.py` compares the two
  `summary.json` files and blocks only (1) a regression reported by the harness, (2) a gate that
  passed on the base and fails or cannot be computed on the PR, (3) a set that ran on the base and
  errors or is missing on the PR, (4) no PR summary although the base produced one. Failures the base
  has too, new sets or gates and skipped sets are warnings. The job summary shows the PR's
  `summary.md` and the decision.
* **What the harness compares** (`gates.compare_to_baseline`): a set is compared only when both
  runs used the same gold-set version, the same item sample (`items_digest`; `n_items` for older
  summaries) and, for the literature sets, the same literature mode and privacy; otherwise it is
  listed under `baseline_not_compared` (a warning, never a failure). LLM-dependent gates are never
  compared when either run used the demo runtime.
* **What this measures, and what not**: the rule-based gates (citation gate, retrieval recall@10)
  and the harness plumbing. **Under the demo runtime a prompt change is not evaluated** — the
  scripted outputs do not depend on prompt text, so the LLM metrics are plumbing checks; the PR's
  `summary.md` says so at the top.
* **Absolute state**: a non-`--quiet` run on GitHub Actions writes one `::error` annotation per
  failing absolute gate or erroring set (the PR run is not `--quiet`, the base run is, so each
  appears once). The job still passes when the base fails the same gate (plan: block only "worse
  than main"); today that is citation-fake `detection_rate` and novelty-prior `recall_at_10`.

### Not automated yet (needs a provider key as a repository secret and the eval budget)

* **Small-sample real-model run on prompt PRs**: run it by hand and attach the report, comparing
  with an earlier *real* run of the same sample:
  `uv run python evals/run.py ask-or-not score-stability novelty-fresh --runtime real --limit 8
  --baseline <earlier real summary.json> --tolerance 0.05` (live literature: offline novelty runs
  under a real critic are not representative, see above). The tolerance covers sampling noise until
  M0 calibrates it.
* **Weekly full run**: `uv run python evals/run.py all --runtime real` (live literature); archive
  `summary.json` as the baseline for the next real runs. No workflow schedules it yet (`nightly.yml`
  runs the slow / live pytest suites only).
* Re-record fixtures monthly, or `--record-missing` when replay reports fixture misses.

**Merge rule**: the PR may not merge if an enforced gate gets worse than on the base (eval-gate),
or, for prompt / model changes, if the manual real run shows a gated LLM metric worse than the
previous real baseline. A deliberate trade-off needs the owner's sign-off in the PR.

**Budget**: LLM evals are paid from the monthly eval budget of §5.14 (e.g. 300–800 RMB);
`summary.json` reports LLM calls and cost per set (from the workspaces' budget ledgers).

## Monthly human blind review (§5.14 人工评测)

The researcher's own blind judgement is the only trusted measure of novelty and value. Once a month:

1. **Sample**: the 10 highest-ranked research points of the month (primary-target composite, any
   workspace) plus 5 random lower-ranked candidates as controls, plus 2 *plants* — published ideas
   rewritten like novelty-prior items — as attention checks. Shuffle.
2. **Blind**: show only title, problem, hypothesis, method, datasets, MVE plan and the closest-work
   list (titles). Hide Orange's scores, conclusion line, venue verdicts, origin (agent / user),
   models and costs.
3. **Rate each point**: (a) *worth a week of my time?* yes / no; (b) novelty 0–5 on the N anchors;
   (c) significance 0–5 on the S anchors; (d) *already done?* — cite the paper if known;
   (e) one free-text line.
4. **Record** in `evals/human/<YYYY-MM>.jsonl` (one line per point; ids are revealed only after
   rating), e.g.
   `{"blind_id": "B07", "point_id": "P0012", "workspace": "ws_…", "worth_a_week": true, "N": 3,
   "S": 4, "already_done": null, "note": "…", "rater": "owner", "date": "2026-12-01", "plant": false}`.
5. **Compute**: worth-a-week precision of the top-5 (P0-1 ②: ≥ 2 of 5), Spearman correlation of
   Orange's composite with the human ratings, |N_orange − N_human|, plants caught.
6. **Act**: if fewer than 2 of the top 5 are worth a week two months in a row, revisit the explore
   funnel and prompts (P0-1 fallback: drop automatic promotion, require manual confirmation);
   disagreements feed the next gold-set version and the gate calibration.

(v0 has no tooling for the blind packet yet; it is a manual export of the board.)

## Provenance and licences

* All item text (idea cards, direction descriptions, paraphrases, fabricated references) was written
  for Orange and is released under **CC0-1.0**.
* Real references and source papers appear only as bibliographic facts (identifiers, title, authors,
  year, venue) for identification; no abstracts or other text are copied.
* Fixtures are API responses of OpenAlex (CC0 data), Crossref (metadata, no abstracts or reference
  lists kept), arXiv (metadata; abstracts removed) and dblp (CC0), sanitised as described above.
* Fabricated references (`label: fake`) are invented and must never be cited. Some of them carry
  **real researchers' names**, because they imitate a mis-citation of a real paper:
  `doi_wrong_title` / `arxiv_wrong_title` (cf-fake-018 to -024: an invented title on the real
  authors of the record the identifier resolves to, e.g. LeCun / Bengio / Hinton on an invented
  Nature title), `wrong_year` (cf-fake-031, -032) and `near_title` (cf-fake-033 to -036). The
  `fabricated_title`, `fabricated_doi`, `fabricated_arxiv` and `wrong_authors` items carry invented
  names. **No fabricated item may leave `evals/`**: never cite, quote, publish or paste them into a
  document, a prompt example or a model's training data.
