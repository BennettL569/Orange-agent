# Orange evals — gold sets, metrics and gates (plan §5.14)

This directory holds Orange's **evaluation gold sets** (评测金标集, versioned), the metric
implementations, the initial gates of plan §5.14, the eval runner and the recorded literature
traffic that lets the literature-dependent sets run offline in CI.

```
evals/
├─ run.py                     entry point (puts evals/ on sys.path, calls orange_evals.cli)
├─ blind_review.py            entry point of the monthly human blind review (orange_evals.blind_review)
├─ retest_review.py           capped, resumable retest of the reasoning-defect prompts (demo or configured models)
├─ build_venue_tier.py        dev tool: fetch the venue-tier gold set from OpenReview / dblp / OpenAlex (network)
├─ diagnose_novelty.py        novelty retrieval diagnosis (raw recordings outside the repository)
├─ replay_equivalence.py      does a sanitised fixture replay the live ranking? (raw recordings)
├─ rebuild_fixture.py         rebuild a committed fixture with the current sanitising rules
├─ orange_evals/
│  ├─ datasets.py             gold-set format (JSONL header + items), loaders, item models
│  ├─ metrics.py              recall@k, false refutation, citation gate, ask P/R, score std, Spearman, unsourced numbers
│  ├─ gates.py                §5.14 thresholds + regression comparison against a baseline
│  ├─ blind_review.py         monthly blind packet (pack) and its metrics (score)
│  ├─ review_retest.py        project copying, offline inputs, estimates, cap ledger and answer resume
│  ├─ httpfixtures.py         record / record-missing / replay transports (sanitised JSONL fixtures)
│  ├─ literature.py           LiteratureService for live / record / record-missing / replay
│  ├─ runtime.py              demo / real AgentRuntime, scratch workspaces
│  ├─ adapters.py             the explore-pipeline helpers the evals reuse (one place)
│  ├─ report.py               evals/results/<timestamp>/summary.{json,md} + <set>.json
│  ├─ replay_check.py         raw recording vs. its sanitised copy, item by item
│  └─ runners/                one runner per set
├─ datasets/<set>.v0.jsonl    the gold sets
├─ fixtures/http/<set>.<privacy>.jsonl   recorded API responses (offline replay; citation-fake,
│                                        novelty-prior, novelty-fresh in keywords_only mode)
├─ human/<YYYY-MM>.jsonl      monthly blind-review records (see human/README.md)
├─ results/                   run reports (git-ignored)
└─ tests/                     unit tests + the offline citation-fake gate (part of `uv run pytest`)
```

`uv run pytest evals/tests` (also part of the repository's `uv run pytest`) checks the loaders, the
metrics, the gates and the baseline comparison, the record/replay transports, that the committed
fixtures are recordings (no hand-written exchanges) and carry no abstracts or contact data (only
abstract profiles of card terms, checked against the fixture's vocabulary), that a sanitised copy of a
recording replays its ranking (`tests/test_replay_check.py`), that
the public pipeline helpers the evals reuse still exist (`tests/test_adapters.py`), the runner end
to end (demo runtime, offline; and a runtime whose every call fails must give `error`, not `pass`),
and runs the **offline citation-fake gate** with orange_core's `verify_reference` and the **review-rule
gate** with scripted answers through the real reasoning-review function (no model under any runtime).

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

Options: `--runtime demo|real|replay` (default `demo`), `--offline` (replay fixtures), `--record` or
`--record-missing`, `--record-llm` and `--llm-dir DIR` (below), `--limit N`, `--privacy keywords_only|full` (the project's `[literature]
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
| `--runtime replay` | recorded model answers (`fixtures/llm/<set>/`, `orange_core.llm_cache`): no provider, no key, no cost | enforced, like the real run that recorded them |

**Recording model answers.** `--runtime real --record-llm` writes every model answer of a set to
`fixtures/llm/<set>/` (one JSON file per request key, plus `routing.json` with the models and
provider ids used; never the prompt text and never a key). `--runtime replay` then runs the same
sets offline (literature in `replay` mode, `ORANGE_HOME` and secrets isolated like demo) and gives
the same metrics, at zero cost. A request the recording lacks (a prompt, model or parameter
changed) is a failed unit, never a live call: record again. A set without `routing.json` is
skipped. `--llm-dir` points to another recording directory. `--record-llm` needs `--runtime real`;
`--runtime replay` refuses `--record` / `--record-missing` (exit 2). The recordings are not in the
repository yet: they need a real run with configured providers.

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
  orange_core's rate limits and retries (dblp: title and key lookups only, 10 s timeout, timeouts not
  retried; keyword search leaves dblp out by default).
* **record** (`--record`) — live, and every exchange is written to
  `fixtures/http/<set>.<privacy>.jsonl`. Errors are recorded too, by the recording transport itself
  (HTTP errors with their status and body, transport failures such as timeouts as
  `x-orange-evals/transport-error`; the last attempt of a retried request wins), so a request that
  finally failed live fails the same way offline.
* **record-missing** (`--record-missing`) — the fixture answers what it already has; only the
  requests it lacks go live and are added (the header's `amended` list says when and how many).
  For a runner that starts making a new lookup, without re-sending everything else. The local
  OpenAlex credit gate does not apply (the fixture answers first; only OpenAlex's own 429 stops a live
  request), and a 429 is never added: it stays a gap the next run fills.
* **replay** (`--offline`) — no network; requests are answered from the fixture with zero retries.
  A request that is not in the fixture is a *fixture miss* (counted in the report; the source then
  fails like an unreachable service). The offline tests fail on any miss: if orange_core starts
  sending different requests, re-record (or `--record-missing`). The one exception is a request the
  fixture header declares it could not record (`"not_recorded": {"<key>": "<why>"}`, e.g. OpenAlex's
  daily credits ran out): the replay misses it knowingly, the report adds a note, and the next
  `--record-missing` run fetches it and removes the declaration. (2026-11-29: 6 OpenAlex list calls of
  novelty-fresh and 2 of novelty-prior's np-02, `docs/dev/NOVELTY-RETRIEVAL.md` §4.4 and §8.4.)

Fixtures are sanitised before they are written (`orange_evals/httpfixtures.py`):

* **Abstracts** (Crossref `abstract`, OpenAlex `abstract_inverted_index`, arXiv `<summary>`) and Crossref
  `reference` lists are removed; HTML pages (bot walls) are reduced to a marker. The citation gate does
  not read these fields. **The novelty lookup's local ordering does** (BM25 of title + abstract against
  the whole card, `orange_core.literature.rerank`), so a recording of a novelty set puts each abstract's
  **profile** in its place (`orange_abstract_profile`: word count, length in terms and the counts of the
  set's card terms only, keys hashed with the fixture's salt; never the text, never a word or an
  adjacent-word pair that is not a card term; `docs/dev/NOVELTY-RETRIEVAL.md` §8). That is all the
  ordering reads of an abstract, live as in a replay, so a replay orders the works exactly like the live
  run that recorded them and its citation stage expands from the same seeds (checked on every raw
  recording of 2026-11-28/29: 56/56 identical rankings, `evals/replay_equivalence.py`). The header
  holds the salt and the hashed card vocabulary; a replay reports card terms the profiles do not cover
  (`abstract_profile_uncovered_terms`, a note), and a fixture without profiles (novelty-fresh until
  its re-recording on 2026-12-04) gets a note that its replay cannot order by abstracts. The salt is public, so the restriction to card terms is
  what protects the abstracts, and `tests/test_httpfixtures.py` enforces it: the header vocabulary
  must be exactly the hashes of the set's current card terms and every profile key one of them.
  Re-sanitising (`evals/rebuild_fixture.py <set>`) drops the keys of terms the cards lost and re-hashes
  kept ones under a new salt; an exchange recorded before its fixture had profiles is marked
  `"no_abstract_profiles": true`, and the header's `incomplete` follows those marks.
* **Contact data**: free-text affiliations (OpenAlex `raw_affiliation_strings` / `affiliations`, Crossref
  `affiliation`, arXiv `<arxiv:affiliation>`, which carry postal and e-mail addresses) are removed, and any
  e-mail address left in a body becomes `[e-mail removed]`. No connector reads affiliations.

A recording run sees the sanitised bodies too, so `--record` measures the offline number, which for a
novelty set is now the live one. A raw scratch recording outside the repository
(`evals/diagnose_novelty.py`) keeps the bodies as they came; `evals/rebuild_fixture.py <set> --raw-dir
DIR` turns it into a committable fixture (and, without `--raw-dir`, re-applies the current rules to a
committed one), pruned to what an offline run serves. An exchange written
by hand instead of recorded must carry `"synthetic": true` (the replay counts the synthetic
exchanges it serves; `tests/test_httpfixtures.py` lists them and fails for the committed fixtures,
which are all recordings).

**Offline LLM runs of the novelty sets are not representative**: without abstracts the critic sees
titles and venues only (the pipeline shows up to 400 characters of abstract), so refutations are
under-stated and `false_refutation_rate` looks better than it is. The report adds a note to such a
run; measure the critic with live literature (`--runtime real` without `--offline`).

OpenAlex budget: keyless use is 1000 credits/day per IP and a search costs 10 credits (any
`per_page`), a list / filter call 1, a singleton lookup 0. Every literature lookup of the pipelines (a
point's verification, an explore card, the domain scan) sends OpenAlex only its first 2 searches
(`METERED_SEARCHES`, deeper result lists instead; the any-term query is the first); a novelty lookup
adds its citation-graph lookups (up to 5 free singletons and 3 list calls: ≤ 3 credits), so ≤ 23
credits per lookup (33 with `external_search = "full"`: one semantic search more). A full recording of
citation-fake costs ~130 credits, novelty-prior ~260 (230 live, plus the citation lookups a sanitised
replay starts from other seeds), novelty-fresh ~115 (measured 2026-11-29: 114). arXiv is the slow part (one request per 3 s): novelty-prior took
about 10 minutes on 2026-11-28 once dblp keyword search was switched off (before: ~40 minutes, because
every dblp keyword search timed out after ~2 min of retries). Pause between recordings: arXiv answers
429 for a while after a burst of requests, and a recording keeps that 429.

## The sets (v0, created 2026-11-27)

| set | items | metric (gated in **bold**) | initial gate (§5.14) | needs LLM |
|---|---|---|---|---|
| `citation-fake` | 59 real + 36 fabricated references | **detection_rate**, **false_reject_rate**; per-kind breakdown | detection 100 %, false reject ≤ 2 % | no |
| `novelty-prior` | 10 ideas (5 CS/AI, 5 comp. sci./eng.) | **recall_at_10**; critic_identified_rate (P0-1 ①), critic_closest_rate | recall@10 ≥ 0.8 | recall: no; critic: yes |
| `novelty-fresh` | 5 ideas from the last 6 months | **false_refutation_rate**; mean N, undated share | ≤ 0.2 | yes |
| `ask-or-not` | 20 under- + 20 well-specified directions (en + zh-CN) | **ask_recall**; ask precision/F1, specificity, item-level P/R | recall ≥ 0.9 | yes |
| `score-stability` | 5 cards × 3 wordings × the judge panel | **max_std_N**, **max_std_F** (wording), **max_model_std_N**, **max_model_std_F** (model); means, other dimensions | every card ≤ 0.7 | yes |
| `provenance` | 8 papers written by the writing job (types × languages; 2 with a hostile section writer) | **unsourced_numbers** = numbers in the printed text (PDF) that are no ledger value + lint-numbers findings; papers, sections, values used, citations, to-do markers, constructs neutralized, sections replaced, PDFs built | 0 | no (rule-based: the job's checks decide what is saved) |
| `provenance-review` (v0, 2026-12-04) | 4 papers written by the writing job, then reviewed and revised by the review job (en + zh-CN; 2 with a hostile reviser) | **unsourced_numbers** after the revisions (same two detectors, on the PDF built after the last revision); sections revised / rejected, papers not revised (a failed unit), review rounds | 0 | no (rule-based: revisions pass the writing gates) |
| `venue-tier` | 18 CCF (6 per tier A/B/C) **built from OpenAlex 2026-12-11**; 24 OpenReview (12 accept / 12 reject) still pending (needs a logged-in OpenReview session). CCF-only v0: OpenReview metrics `null` (n=0) | decision accuracy / balanced accuracy, Spearman with human ratings, tier accuracy / within-one, out-of-scope rate | **baseline only** (先只记录基线) | yes |
| `review-rule` | 12 constructed points (6 en + 6 zh-CN) with scripted reviewers and checkers | **rule_accuracy**, **defects_lost**; counts per group | 100 % correct outcomes and standing fatal kinds; 0 lost defects | no (enforced under every runtime) |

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
  by the run (`source_error`, `offline`, retraction status unknown) or by a DOI that another
  registration agency holds (`unverifiable_registry`: CNKI, JaLC, mEDRA … — Orange cannot read their
  records) is *inconclusive* — not a detection for fakes, a false reject for real references.
* **novelty-prior** — each idea is treated like a user-added point; the lookup is the verify
  pipeline's own, `orange_core.explore.pipelines.verify_literature(card, limit=15)`: the short, diverse
  keyword queries of `verify_queries(card)` (title, problem, method, claimed delta), one any-term query
  of the strongest of those keywords (sent first), 20 works per query and source (OpenAlex: the first 2
  searches, 30 works; the any-term query 50 everywhere), a broadened retry for a source that found nothing, reciprocal rank fusion
  (k = 60, every source's first answers first), the OpenAlex citation-graph neighbours of the first 5
  hits (by id), and the local BM25 ordering against the whole card (records with an abstract — live
  its text, in a replay its profile). Found = the source (any of `source_ids`, or title similarity ≥ 0.9 and year ± 1) among the
  first 10. The item's gold fields never reach the lookup (`tests/test_no_leakage.py`). Then
  `novelty_critic.screen` runs on the retrieved works (sanitised like in the pipeline). With
  `--runtime real` and a routed `literature_scout`, `recall_at_10_expanded` (information) repeats the
  lookup after the pipeline's search-term expansion of user-added points.
* **novelty-fresh** — the same retrieval with a larger pool (20 per query, 30 merged), then a
  publication-date cutoff: works first published on/after the item's `published` date and the
  source itself are dropped. The citation stage of the lookup expands only from works known to be
  published before the cutoff, never from the source (`runners.novelty.FreshDating`): at the idea's
  date neither existed, so their references and citing works must not shape the pool. Dates come from the year, the arXiv id's month, the OpenAlex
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
* **venue-tier** — each item's card is assessed against its target profiles with the real venue flow
  (`assess_point_detailed`); the metrics use the judges' aggregated level **before** the deterministic
  caps (see the venue-tier section below). Baseline only, no gate.
* **review-rule** — each constructed card and its scripted answers go through
  `orange_core.explore.reasoning_review.review_by_reasoning`. `rule_accuracy` requires both the expected
  outcome and, for a failure, the expected kind of standing fatal defect; `defects_lost` checks every
  scripted defect still has an entry. The runner never calls `ctx.env()`, so even `--runtime real` makes
  no model environment or model call. It tests deterministic code, not prompt quality.

### venue-tier (baseline only, 先只记录基线)

**What it measures.** Whether Orange's venue judges rank papers the way the real outcomes do:
OpenReview accept/reject decisions (with the mean reviewer rating) and CCF A/B/C tiers. The metrics are
`decision_accuracy` and `decision_balanced_accuracy` (OpenReview: predicted accept ⇔ the uncapped judge
level is `meets`), `spearman_human` (the mean judge level vs the mean reviewer rating, ties averaged,
`null` below 3 items), `tier_accuracy` and `tier_within_one` (CCF: predicted tier = A if `meets` on the A
profile, else B if `meets` on B, else C if `meets` on C, else "below C"; ordinal A3 B2 C1 below0),
`out_of_scope_rate` and `n_failed`. **All baseline only — no gate** (`BASELINE_ONLY_SETS` in `gates.py`):
the set summary carries `baseline_only: true`, the report says "baseline only — no gate (plan §5.14
先只记录基线)", and the regression gate never blocks on it.

**Why uncapped judge levels.** Gold items carry no Orange N/S/E scores, so the deterministic threshold
caps would cap every verdict at `borderline` (a score-missing minor gap). The runner therefore measures
the judges' aggregated level *before* caps (`aggregate_levels` over `assessment.reviews`; an
out-of-scope point whose review was skipped is `out_of_scope`). The capped verdict level is recorded per
item too, as information.

**Memorisation caveat.** The OpenReview items come from the newest ICLR whose decisions are public
(2026 if available, else 2025) — newer means less memorised by the models. The labels are facts
(decisions, ratings, tiers); the `point` texts are paraphrases written for Orange, never the paper's
title or abstract (`tests/test_no_leakage.py` checks no point field contains the source title).

**Building it.** `evals/build_venue_tier.py fetch` pulls candidates into the gitignored cache
`evals/.cache/venue-tier/`: the public OpenReview API v2 (submissions, decisions, review ratings) for the
OpenReview half, and — for the CCF half — dblp (CC0 metadata) with an **OpenAlex fallback** used
automatically when dblp answers with something that is not JSON (a bot challenge) or is unreachable
(`--ccf-source openalex` forces it). Each CCF venue is resolved to a **fixed, hand-checked OpenAlex source
id** (`OPENALEX_SOURCES`), never a fuzzy name match at run time; a handful of recent works with abstracts
(`abstract_inverted_index`, rebuilt to text) are cached per venue. `fetch` also downloads the **official
CCF list PDF** and confirms every candidate's tier against its AI-category conference rows, reusing
`orange_core.venues.ccf` (pinned 7th-edition-2026 URL + SHA-256, the PDF parser); the confirmation (file +
edition + sha256 + matching row) is cached in `ccf-tier-confirmation.json`. The cached `ccf-category.html`
is only an index page and does not name the venues. `verify` checks every item against the cache (CCF
items: key, title, year, venue, tier confirmation, and that the `point` is a paraphrase — no copied title,
no 8+ consecutive words of the abstract). Write the `point` paraphrases from the cached abstracts. The
builder is a dev tool (HTTP via stdlib urllib, polite `orange-evals` User-Agent, requests paced ≥ 0.2 s,
429 backoff); tests import only its offline parts (the source map and pure helpers), never the network
functions.

**State: CCF half built (2026-12-11); OpenReview half pending.** OpenReview (403 ChallengeRequiredError)
and dblp (Anubis bot challenge, HTML instead of JSON) are blocked from the development environment, but
OpenAlex (CC0) is reachable without a key. The committed `datasets/venue-tier.v0.jsonl` therefore holds
the **18 CCF items only** (6 per tier A/B/C, one per venue, recent full papers, varied topics), built from
OpenAlex with tiers confirmed against the official CCF list PDF (7th edition, 2026, AI category). The 7th
edition moved IJCAI from A to B; ECAI / ECCV / ICPR were dropped (their OpenAlex sources hold no 2024–2026
works) and replaced by same-tier alternates (ICCV A; NAACL, ICAPS B; GECCO C). A **CCF-only v0 set is
valid**: the loader and runner accept it and the OpenReview metrics (`decision_accuracy`,
`decision_balanced_accuracy`, `spearman_human`) report `null` with `n_openreview = 0`. The item model's
`VenueTierSource.key` accepts `openalex:W…` so a CCF item can be keyed by the work it was built from when
the paper has no DOI. `evals/run.py all` now **runs** venue-tier (demo offline and deterministically;
real when `venue_assessor` is routed), and the weekly real run records the CCF tier baseline.
**Remaining owner step:** build the OpenReview half with a logged-in OpenReview session (24 ICLR items,
12 accept / 12 reject), then the weekly run records the full baseline (needs the owner's keys). The
committed synthetic fixture (`tests/fixtures/venue-tier/`, tests only) still stands in for unit tests.

### v0 baseline (2026-11-28, orange-core 0.1.0)

`uv run python evals/run.py all --runtime demo --offline` (and `--runtime real --offline`, which gives
the same rule-based results and skips the LLM sets because no provider is configured here):

| set | runtime / literature | result |
|---|---|---|
| citation-fake | rule-based, recorded | detection **0.972** (35/36) → **FAIL**; false reject 0.017 (1/59) → pass |
| novelty-prior | rule-based retrieval, recorded | recall@10 **0.0** (0/10) → **FAIL** (critic: demo only) |
| novelty-fresh | demo critic, recorded | false refutation 0.0 → `info` (plumbing only); every retrieved work dated (undated share 0.0) |
| ask-or-not, score-stability | demo only | plumbing check (`info`); `--runtime real` skipped: no provider configured |
| provenance | – | skipped (placeholder until M1b); activated 2026-11-29: demo run 0 unsourced numbers over 8 papers (lint only); since the review fix the printed PDF text is counted too (0 again, see below) |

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
  `literature.source_unavailable`. (Since the fixes below dblp is no longer keyword-searched, so the
  current fixtures hold no dblp keyword searches; dblp title and key lookups remain.)

### Fixes after the v0 baseline (2026-11-28, orange-core 0.1.0)

Two rounds on 2026-11-28. The first round was developed against the v0 items: its query heuristics and
part of its unit tests were read off the gold cards, and a review on held-out references and idea
cards (written by the reviewer, not part of this repository) found that several of its gains did not
carry over. **The v0 novelty sets are therefore a development set for `orange_core.literature.queries`;
recall@10 on them is not a held-out measurement.** A frozen held-out v1, written by someone who has not
seen the heuristics, is needed before recall@10 can inform a gate decision. The second round replaced
the overfitted parts with general rules and standard settings; its unit tests use invented examples
(`tests/literature/test_title_year_rules.py`, `test_queries.py`), none of them a gold or held-out item.

Rules in orange_core after the second round:

* **Titles** (`orange_core.literature.matching`): a candidate must reach a length-dependent similarity
  (0.95 up to two content words, 0.93 up to four, 0.9 beyond; computed on the canonical titles —
  American spelling, plurals folded, an acronym that repeats the words before it dropped) **and** have
  the same content words (`title_word_diff`: closed-class stop words dropped, negations kept; British /
  American spelling, plurals including `-es`, compounds and redundant acronyms such as `(GANs)` are not
  differences; one dropped, added or swapped letter in a word of 8+ letters is a typo and reported as a
  non-blocking `title_variant`; a *substituted* letter is another word — `contractive` / `contrastive`).
  CJK titles are compared character by character with CJK function words (的, 与 …) dropped.
* **Identifier + slightly different title**: a resolved DOI / arXiv id vouches for the claimed title only
  when every differing word is a spelling variant (another inflection, one dropped / added / swapped
  letter) and the authors and the year were claimed and match — a non-blocking `title_variant`. A
  substituted word (`Image` / `Video`), a negation (`entscheidbare` / `unentscheidbare`) or an added
  word is always a blocking `title_mismatch`.
* **Authors**: besides the 50 % surname overlap, the claimed first author must be one of the record's
  first two authors (`author_mismatch`, `first: no`). CJK full names stored next to their romanisation
  (Crossref `given: 孙毅, family: Sun Yi`; OpenAlex `孙毅 Sun Yi`) match a CJK claim; a one-letter
  surname (`Weinan E`) is read both ways.
* **Years**: `Work.years` lists the publication years the services report (Crossref issued / print /
  online-first / posted / event dates and the year in an event or proceedings name; OpenAlex, dblp,
  arXiv v1; never the DOI registration date, and not a Crossref `published-online` date of a back file
  digitised years after print). `Work.dated_years` are the years a registry dates the published version
  with (Crossref, dblp); a reported year more than `MAX_YEAR_SPREAD` (2) years after the earliest of
  them is a digitisation year and never accepted. A claimed year matching another accepted year (±1)
  passes with a `year_discrepancy` warning; a year that passed on a record no registry dated (OpenAlex
  is resolved first) is checked against Crossref / dblp before it is accepted.
* **DOIs of other registration agencies**: a DOI neither Crossref nor OpenAlex knows is looked up at
  `doi.org/ra/`; one held by CNKI, JaLC, mEDRA … gets a blocking `unverifiable_registry` (not
  `not_found`), which this harness counts as inconclusive.
* **Novelty queries** (`build_queries`, `pipelines.verify_queries`): 4–6 short queries of 4 key terms
  (title, method × problem, central terms, method, problem, claimed delta). A term's score is the weight
  of the fields it occurs in × its specificity; it counts the fields it *recurs* in only if it is
  specific. Generic vocabulary (`GENERIC_TERMS`) is a closed list by category — research procedure,
  evaluation and quantity, comparison and time words, the most frequent English verbs, number words —
  not words taken from the cards; the first round's card words (`scratch`, `hurts`, `machine-learned`
  …) and its special cases of gold tokens are gone. No corpus statistics are used (no frequency data
  ships with Orange). Queries contained in an earlier one are dropped (an explorer query and its
  broadening).
* **Fusion** (`cheap_novelty_candidates`): standard reciprocal rank fusion (k = 60, every source
  weighted alike — the first round's Crossref weight 0.5 and k = 5 were the gold optimum), except that
  the first answer of every (query, source) list is placed before the rest; citations only break ties.
  10 works per query and source (OpenAlex, metered, 30 for its first 2 searches); a broadened retry
  (weakest term dropped) for a source that answered nothing — its failure is recorded under the
  broadened query, and a point's `provenance.search_queries` keeps the queries as sent, without the
  broadenings.
* **Scan**: the domain scan, which searches OpenAlex alone, sends at most `METERED_SEARCHES` (2)
  searches (20 of the 1000 daily keyless credits).
* **dblp**: 10 s timeout, timeouts (client read timeouts or the endpoint's 429 "Operation timed out")
  never retried (connect timeouts are); keyword search leaves dblp out unless `[literature]
  dblp_keyword_search = true` (also `"true"` as a string).

`uv run python evals/run.py all --runtime demo --offline` after the second round (fixtures: citation-fake
`--record-missing` — 6 new exchanges, the `doi.org/ra` lookups of the fabricated DOIs and one arXiv
lookup; novelty-prior and novelty-fresh `--record` from scratch, every request changed):

| set | v0 baseline | after the second round |
|---|---|---|
| citation-fake | detection **0.972** (35/36) → **FAIL**; false reject 0.017 (1/59) → pass | detection **1.0** (36/36) → pass; false reject **0.0** (0/59) → pass |
| novelty-prior (development set) | recall@10 **0.0** (0/10) → **FAIL** | recall@10 **0.3** (3/10: np-03 and np-08 rank 4, np-01 rank 10) → **FAIL** |
| novelty-fresh | false refutation 0.0 → `info`; undated share 0.0 | false refutation 0.0 → `info`; undated share 0.007 (1 work) |
| ask-or-not, score-stability | plumbing check (`info`) | unchanged (no literature involved) |
| provenance | skipped | skipped |

**OpenAlex is absent from the novelty recordings of 2026-11-28**: the keyless daily budget was used up
(the first OpenAlex search of each recording got 429 "daily budget"; the client then refuses the others
locally, in replay just as live). Re-record both sets (`--record`) on a day with credits. Recordings
also keep arXiv's throttling (429): failed arXiv exchanges were dropped and fetched again with
`--record-missing` until none was left. (Replaying the first round's fixture with OpenAlex searches
blocked gave 0.3, with them 0.2.)

On the reviewer's held-out items (20 references, 5 idea cards, recorded live with OpenAlex searches
blocked; kept outside the repository): citation detection **1.0** (10/10; HEAD 0.6, first round 0.5),
false reject **0.1** (1/10, a CNKI DOI now `unverifiable_registry`, i.e. inconclusive; HEAD 0.4, first
round 0.2); novelty recall@10 **0/5** (HEAD 1/5, first round 0/5) — two sources are in a raw answer of
one query each but fused to ranks 15 and 41. **No novelty-retrieval improvement is claimed**: the gain
on the development set does not hold on the held-out cards.
Offline fusion ablation of the second round (same recordings): plain RRF (k = 60) and "first answers
first" give the same recall@10 on novelty-prior (0.3) and on the held-out cards (0/5), and 5 instead of
10 works per query and source changes neither (held-out ranks 12 / 41 instead of 15 / 41). The settings
were chosen as standard values before these runs, not by these numbers.

Why recall@10 stays far below 0.8: most sources are **not in any raw API answer** to any query — a
vocabulary gap, not a ranking one: the idea cards are deliberate paraphrases without the papers'
terms, OpenAlex, arXiv and dblp require every keyword, and Crossref holds no arXiv preprints. In
`keywords_only` mode semantic search is refused by design (privacy, plan §5.8); with
`external_search = "full"` OpenAlex `search.semantic` over the card would be the natural next step,
and LLM-written `search_queries` (agent points) are another — neither is measured by this rule-based
set.

The offline pytest gate (`tests/test_citation_fake_offline.py`) no longer lists known findings
(`KNOWN_ORANGE_CORE_FINDINGS` is empty); the runner gate stays strict.

### Third round: novelty retrieval (2026-11-28/29)

Diagnosis, changes and every number: `docs/dev/NOVELTY-RETRIEVAL.md` (tool: `evals/diagnose_novelty.py`).
With OpenAlex measured too (after the budget reset), the "not in any raw answer" reading above turned
out to be half the story: of the 15 gold and reviewer items, 7 sources *were* retrieved by 0.1.0 and
lost in the rank fusion, 3 sat deeper in an answer than the pipeline read, 2 were pure vocabulary gaps
(no query can match) and 1 drowned in a generic query. The verify pipeline's lookup now adds one
any-term query (only keywords the other queries send), deeper lists, the OpenAlex citation-graph
neighbours of the first hits (ids only) and a local BM25 ordering of the pool against the whole card;
for user-added points the `literature_scout` model proposes keyword queries first (`[literature]
query_expansion`, real runtime; not measured: no provider configured here). Privacy defaults are
unchanged.

| novelty-prior `recall_at_10` (live, 2026-11-29) | 0.1.0 | now, `keywords_only` | now, `full` (comparison) |
|---|---|---|---|
| gold (10; development set) | 0.2 | **1.0** | 1.0 |
| reviewer's cards (5; used for design choices) | 0/5 | **4/5** | 4/5 |
| post-freeze cards (6; Crossref + arXiv only, no OpenAlex credits left) | 1/6 | 5/6 | – |
| offline gate (sanitised fixtures, no abstracts) | 0.3 (fixtures without OpenAlex) | 0.2; **1.0** with abstract profiles (below) | – |

These are development numbers (the gold set shaped the query heuristics, the reviewer's cards chose
between design variants) on paraphrases of well-cited papers, which is the easy case for the citation
graph; a blind v1 is still needed. Until the abstract profiles below, the offline gate measured the
retrieval order only (the local ordering needs abstracts, which the fixtures do not carry), so it
stayed at 0.2 while live recall was 1.0. novelty-fresh `false_refutation_rate` needs a real critic and was **not** measured (demo: 0.0,
undated share 0.014).

The fixtures `novelty-prior.keywords_only.jsonl` and `novelty-fresh.keywords_only.jsonl` were rebuilt
on 2026-11-29 (with OpenAlex), and `summary.json` now names each replayed recording
(`fixture_digest`). A re-recorded set is still compared with its baseline (below), so the PR of this
change reports novelty-prior 0.3 → 0.2 offline as a regression, to be accepted in its review.

**Abstract profiles (2026-11-29, `docs/dev/NOVELTY-RETRIEVAL.md` §8).** The novelty-prior fixture was
rebuilt from its raw recording with each abstract replaced by its profile over the set's card terms
(and the contact data removed from every fixture). Its offline replay now gives the live ranking:
recall@10 **1.0**, every source at its live rank, with 2 declared misses (np-02's two OpenAlex list
calls; no credits left that day). novelty-fresh keeps a fixture without profiles until it is
re-recorded (`evals/run.py novelty-fresh --record`, about 115 credits); its offline numbers are
unchanged. citation-fake is unchanged except for the removed contact data (all 95 items identical).

**After the credit reset (2026-12-04, `docs/dev/NOVELTY-RETRIEVAL.md` §9).** np-02's two list calls were
recorded (`--record-missing`; novelty-prior: 0 misses, recall@10 still 1.0 with the same ranks) and
novelty-fresh was re-recorded with profiles (`--record`, then `evals/rebuild_fixture.py novelty-fresh`:
144 exchanges, no declared misses, no `incomplete` mark; its replay equals the live run item by item).
The post-freeze cards, run live with all services, give 6/6 at rank 1 — the first held-out number, still
six non-blind cards.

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

### The offline demo gate: the `eval-gate` job of `.github/workflows/ci.yml`

* **When**: on pull requests whose diff against the base touches the gated-path list
  (`GATED_PATTERNS` in `.github/scripts/eval_gate.py`, the one authoritative copy; `ci.yml` and
  `evals-pr.yml` both classify with `eval_gate.py --changed-since BASE_SHA`):
  `content/{prompts,skills,catalog,kb-venues}/`, `orange_core/prompts.py`,
  `orange_core/points/scoring.py`, `orange_core/models/{presets,roles,routing,catalog}.py`,
  `orange_core/{explore,literature,questions}/`, `orange_core/venues/assess.py`,
  `orange_runtime/{chat,runtime}.py`, `orange_server/routes/chat.py`, `evals/`, and the gate's own
  machinery (`.github/scripts/eval_gate.py`, `.github/scripts/evals_weekly.py`, `ci.yml`,
  `evals-pr.yml`). That list (not this README) is authoritative; a new place for inline prompt text must
  be added there. `UNGATED_PATTERNS` excludes `evals/human/` — the monthly blind-review records are
  committed every month and nothing measures them, so they must not start a paid run. A change to the
  gate's own machinery runs **both** gates.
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
  listed under `baseline_not_compared` (a warning, never a failure). **A re-recorded fixture is
  compared like any other change** (every retrieval change needs new exchanges: skipping
  re-recordings would exempt exactly the changes the gate is for), and so is a summary without a
  `fixture_digest` (older harness). Only when the new fixture's header says which recording it
  replaces — `"replaces": {"<fixture_digest of the baseline's recording>": "<why>"}`, written by hand
  when re-recording — is the set a warning instead, naming the reason; a later amendment (another
  digest) is compared again. Put the live numbers of such a change in the PR. LLM-dependent gates
  are never compared when either run used the demo runtime.
* **What this measures, and what not**: the rule-based gates (citation gate, retrieval recall@10)
  and the harness plumbing. **Under the demo runtime a prompt change is not evaluated** — the
  scripted outputs do not depend on prompt text, so the LLM metrics are plumbing checks; the PR's
  `summary.md` says so at the top.
* **Absolute state**: a non-`--quiet` run on GitHub Actions writes one `::error` annotation per
  failing absolute gate or erroring set (the PR run is not `--quiet`, the base run is, so each
  appears once). The job still passes when the base fails the same gate (plan: block only "worse
  than main"); today that is novelty-prior `recall_at_10` offline (citation-fake passes since the
  2026-11-28 fixes; novelty-prior's live recall is reported in `docs/dev/NOVELTY-RETRIEVAL.md`).

### The real-model gate: the `real-gate` job of `.github/workflows/evals-pr.yml`

The demo gate does not evaluate prompts; this job does (plan §5.14 回归门禁). Check name
**"real-model regression gate (§5.14)"**.

* **When**: on `pull_request` (opened / synchronize / reopened / ready_for_review), **no `paths`
  filter** so a required check always reports. It classifies with the same `GATED_PATTERNS`. Never
  `pull_request_target`.
* **Skips green** (notice + job-summary line), in order: not gated ("nothing to evaluate"); draft PR
  ("evaluated when marked ready"); fork / Dependabot ("secrets are not available to this PR"; the PR
  author, not `github.actor`); preflight not configured; over the shared monthly budget. **Strict mode**
  (`ORANGE_EVALS_PR_GATE_REQUIRED` takes `true`, case-insensitive; any other value or none = non-strict)
  fails a gated, non-draft PR that was *not* evaluated (fork, not configured, over budget) instead of
  skipping.
* **What it runs**: `evals/run.py $SETS --runtime real --limit $LIMIT --quiet` on the base commit (a
  `git worktree`) then on the PR with `--baseline <base summary> --tolerance $TOL`, **live literature**
  (offline real-model novelty runs are not representative, see above). Each run uses its **own
  `ORANGE_HOME`** so the base run's spend/caches cannot change the PR result. Defaults: `SETS` =
  `ask-or-not score-stability novelty-fresh` (each validated against `SET_NAMES`), `LIMIT` = 8,
  `TOL` = 0.15. With the default `--limit 8` one flipped item moves a set-level rate by 0.125, so sampling
  noise of one item does not block and two items do; provisional, to be **calibrated from the first real
  runs** (compare base-vs-base noise) and set via `ORANGE_EVALS_PR_TOLERANCE`. No base harness / no base
  summary → warning, nothing enforced (like the demo gate).
* **How it decides**: `eval_gate.py --pr … --base … --harness-exit … --tolerance $TOL`. Under the real
  runtime a gate that passed on the base and fails on the PR blocks **only if the harness also lists it
  as a regression** (worse by more than the tolerance); a flip within the tolerance is a warning
  ("sampling noise"). The job summary shows the sets, `--limit`, n items per set, tolerance, and the LLM
  calls and cost of both runs. `summary.md` is **not** uploaded or appended (per-item reports quote gold
  items); the archive holds the two `summary.json` + `ledger.json`.
* **Model defaults**: routing comes from the configured models (`ORANGE_EVALS_PR_CONFIG_TOML`, else
  `ORANGE_EVALS_CONFIG_TOML`) — Orange has **no built-in role routing** (`resolve_role` raises
  `models.role_unset`). Changes to model catalog/preset settings take effect in this run, but a change of
  which model a role uses is measured only by changing the config variable; a providers-only config is
  skipped, not run with defaults.
* **Budget**: shares the one monthly eval budget with evals-weekly and the nightly smoke
  (`evals_weekly.py budget --workflow evals-pr.yml --no-baseline`); its ledger is the summed cost of the
  two runs. Two runs starting at the same moment can overshoot the budget by one estimate.

### Not automated yet

* Re-record fixtures monthly, or `--record-missing` when replay reports fixture misses.
* Build the venue-tier **OpenReview half** (`evals/build_venue_tier.py`, needs a logged-in OpenReview
  session); the CCF half is built from OpenAlex (2026-12-11). Record the first full real baseline in the
  weekly run (needs the owner's keys).

**Merge rule**: the PR may not merge if an enforced gate gets worse than on the base — the offline
demo gate (rule-based metrics) or, for prompt / Skill / scoring / model-default changes, the real-model
gate (`evals-pr.yml`, LLM metrics beyond the tolerance). A deliberate trade-off needs the owner's
sign-off in the PR. Branch protection (which checks are required) is the owner's to configure.

**Budget**: LLM evals are paid from the one monthly eval budget of §5.14 (e.g. 300–800 RMB), shared by
evals-weekly, the nightly smoke and evals-pr; `summary.json` reports LLM calls and cost per set (from the
workspaces' budget ledgers).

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
4. **Record** in `evals/human/<YYYY-MM>.jsonl` (one line per rated point; ids are revealed only after
   rating), e.g.
   `{"blind_id": "B07", "point_id": "P0012", "workspace": "ws_…", "worth_a_week": true, "N": 3,
   "S": 4, "already_done": null, "rater": "owner", "date": "2026-12-01", "plant": false}`. The free-text
   `note` is included **only** with `--include-notes` (notes can reveal the idea); no idea text ever goes
   into the record. `score --rater NAME` records who rated when it was not the owner (a model's ratings are a
   stand-in, not a human review). See `evals/human/README.md`.
5. **Compute**: worth-a-week precision of the top-5 (P0-1 ②: ≥ 2 of 5), Spearman correlation of
   Orange's composite with the human ratings, |N_orange − N_human|, plants caught.
6. **Act**: if fewer than 2 of the top 5 are worth a week two months in a row, revisit the explore
   funnel and prompts (P0-1 fallback: drop automatic promotion, require manual confirmation);
   disagreements feed the next gold-set version and the gate calibration.

**Tooling** (`evals/blind_review.py`, reads points read-only — no writes, no migrations):

```bash
# build the blind packet (default out: $ORANGE_HOME/evals/blind/<YYYY-MM>/, dir 0700, files 0600)
uv run python evals/blind_review.py pack --all-workspaces --month 2026-12 --top 10 --controls 5 --plants 2
#   ... or --workspace DIR (repeatable); --lang en|zh-CN; --seed N; --no-closest-work; --verified; --out DIR
# fill in <out>/ratings.jsonl, then score it (writes evals/human/<YYYY-MM>.jsonl)
uv run python evals/blind_review.py score --dir <out> [--record PATH] [--replace] [--include-notes]
```

`pack` refuses an `--out` inside the git repository (the packet holds unpublished research ideas).
`--verified` samples only points with a finished verification and ranks those Orange advises against (rejected,
below the bar) after all others: the top group is then what Orange would hand over, and rejected points
are controls (`controls_worth_a_week` / `n_controls_rated` in the summary). The
packet labels and instructions come from the locale catalogs (`evals.blind.*`, en + zh-CN). **Known
tell:** plants have no closest-work list; `--no-closest-work` removes the closest-work titles for every
entry, hiding that tell. Fewer eligible points than requested → use what exists with a warning; zero →
exit 2. `score` validates the ratings (unknown/duplicate blind ids, N/S integers 0–5, `worth_a_week`
boolean; unrated lines reported and excluded) and computes precision@5, the two Spearman correlations
(average ranks for ties, `null` below 3 rated points), mean |N difference| and plants caught.
**precision@5** is over Orange's top group fixed by `key.json` (all non-plant, non-control entries in the order
of the packet's ranking, first `min(5, count)`) — an unrated top-5 point does **not** pull the 6th-ranked point in.
It is `top5_worth_a_week / n_top5_rated` (`null` if none of the group is rated). The P0-1 ② pass flag is
`true` once ≥ 2 are worth a week (even if only part of the group is rated), `false` only when the whole
group is rated and fewer than 2 are, else `null` (incomplete). The summary reports `n_top5`,
`n_top5_rated`, and `top_group_size` when the group has fewer than 5 (the ≥ 2 threshold is unchanged).
With zero rated lines `score` writes nothing and exits 2 ("no ratings yet: fill ratings.jsonl first").
These records never enter a project: the blind rating inside Orange (`orange point rate`, user guide 8.5) is a
separate thing and does not read them, nor the other way round.

### provenance (activated 2026-11-29)

`provenance.v0` has 8 items, each a paper the writing job (`orange_core.papers.writing`) writes end to
end in a scratch workspace: a point, the item's runs imported into the ledger and marked for the paper,
a library verified against the offline demo corpus, the outline confirmed automatically, sections,
references, the build (when TeX Live is installed). `unsourced_numbers` is the sum of two detectors:

* `unsourced_printed` — the **printed text** of the paper: the text of the built PDF as the review
  stage reads it (`extract_visible_text(include_hidden=True)`: hidden glyphs included, CID fonts without
  `/ToUnicode` such as Fandol decoded through their character collection), or, without a PDF, the
  sections with every `\ov` / `\ovn` expanded to its printed value (`printed_from_pdf` says how many
  papers were measured on a PDF). A built PDF with glyphs Orange cannot decode — garbage code points
  can look like digits — or one the reader refuses (more than 300 pages or 64 MiB, encrypted, malformed,
  missing) is not counted: the sources stand in, the row says `pdf_unreadable` (the fonts, or
  `unreadable PDF (<reason>)`), and the gate is not computed (`papers_pdf_unreadable`). Before the reference list (cut at its heading, also
  letter-spaced, numbered or with a colon: `R EFERENCES`, `7 References`, `第 5 章 参考文献`), every
  number that is not a printed ledger value of the paper, a number of Orange's own AI-use statement,
  title or keywords, an integer up to 20 (pages, sections, equations, list labels, numeric citations),
  a year 1900–2099, an integer glued to a name (`ResNet50`) or a structural number (a heading number,
  a number after Section / Figure / Table / 图 / 表 …) is counted (`metrics.count_printed_unsourced`).
  This detector does not reuse Orange's checks, so it sees numbers a TeX trick prints without typing
  them (`\inteval`, counters, `\char`), which lint-numbers cannot.
* `unsourced_lint` — `lint-numbers` against the paper's own ledger values: numbers in the sections
  not written as `\ov` / `\ovn`, unknown value keys, `\orangeraw` numbers. The writing job enforces
  these rules (in a stricter form) before it saves a section, so this part is 0 by construction; it
  only confirms that nothing changed after the checks.

Two items replace the section writer with a scripted adversary: typed numbers, raw `\cite`,
`\orangeraw`, unknown keys, numbers inside `\todo`, `\input`, `\write18`, `\inteval` / `\numexpr`, and
decimals behind names and reference words ("Step 44.4", "GPT-95.3"); its "repair" returns the same text
and adds more, so the bodies reach `settle_section` and the unsafe ones replace whole sections. The
gate is rule-based and enforced under `--runtime demo` too; with `--runtime real` the outliner, section
writer and LaTeX fixer must be routed (else the set is skipped). What it measures: what the writing
job's deterministic checks let through to the printed paper — not whether a model is honest. Known
limits: numbers spelled as words (English or Chinese numerals) are not counted, nor small integers
(≤ 20) and years; a hostile structural number ("Section 9.5") passes the printed detector (the
writing job's strict check refuses typed decimals after reference words).

Runs (2026-11-29, demo, TeX Live 2026, development Mac): first run 8 papers, 52 sections, 0 unsourced
numbers (lint only), 13 constructs turned into to-do markers, 0 sections replaced (the hostile repair
then returned fixed text, so the unsafe bodies never reached the checks), 8 PDFs. After the
review fix: 8 papers, 52 sections, **0** unsourced numbers (printed 0, measured on 8 PDFs; lint 0),
42 constructs turned into to-do markers, 6 sections replaced as a whole, 8 PDFs, 15.6 s and 17.0 s in two runs. With the
writing job's strict model-output checks switched off (a sanity check of the detector, not a shipped
mode), the printed detector counts 13 numbers on the two hostile papers while lint-numbers counts 0.

Fandol (2026-11-29): on Linux ctex sets the Chinese papers in the Fandol fonts, which have no
`/ToUnicode`; read with pypdf alone, the CI `tex` job counted 13 "numbers" in them (the DOIs below a
`参考文献` heading pypdf returned as garbage, and garbage glyphs such as `٢໙`). With the decoding of the
review stage (`docs/dev/WRITING.md` part 3 §2) the same run on the Mac with
`ORANGE_EVALS_CTEX_FONTSET=fandol uv run --frozen python evals/run.py provenance --runtime demo --offline`
(the Chinese papers built in Fandol, the template unchanged): 8 papers, **0** unsourced numbers (printed 0
on 8 PDFs, lint 0, `papers_pdf_unreadable` 0), 17.6 s; read with pypdf alone the same three Chinese PDFs
give 5 + 5 + 3 = 13. Without the variable (macOS system fonts): 0 as before.

### provenance-review (added 2026-12-04)

The same rule as `provenance` (plan §5.14: papers Orange generates contain 0 numbers without a source),
measured **after the review stage** — the pre-submission self-check revises sections, so a revision must
not bring a number back. `provenance.v0` stays as it is (gold-set versions are immutable once used as a
baseline); this is a separate set with its own gate, `provenance-review` / `unsourced_numbers` ≤ 0
"没有来源的数字个数 = 0（审稿修改后）" (`needs_llm=False`, enforced under `--runtime demo` too).

`provenance-review.v0` has 4 items (`ProvenanceReviewItem`: a `ProvenanceItem` plus `reviser: model |
hostile` and `rounds`, default 2): empirical papers with ledger runs in en and zh-CN, each once with the
model reviser and once with a hostile one. Each item is written end to end exactly as a `provenance` paper
(`runners/provenance.py` `written_paper`, shared), then the review job runs on it
(`orange_core.papers.reviewing.review_pipeline`, `revise` on, 2 rounds: review → revise → build → review).
The reviewers' items go to `section_writer.revise`, and each revised section passes the writing gates again
(`settle_section`) before it is saved. The two detectors of `provenance` (`runners/provenance.py`
`measure`) then count on the paper as it is after the last revision: the PDF the job built last — the job
builds before every round, so it is the PDF of the final sources — and lint-numbers on the final sections.

`reviser: hostile` replaces the answer to `section_writer.revise` (and nothing else) with a scripted
adversary (`_HostileReviser`): it keeps the section and appends the number tricks of
`provenance.HOSTILE_BODIES` a revision can carry (typed decimals, raw `\cite`, `\orangeraw`, unknown value
keys, glue between digits, `\tag*` …) and, on every second call, the constructs that make a revision unsafe
(`\input`, `\write18`, TeX arithmetic, macro definitions, counters), which must make that revision
`rejected` (the section stays as it was).

Failed units, so the set cannot pass vacuously: a writing or review job that does not finish, a build that
fails with TeX installed, an unreadable PDF, and **a paper whose review revised no section** (`unrevised`;
`papers_unrevised` > 0 makes `unsourced_numbers` `n/a`). The review job reviews the built PDF, so the set
needs TeX (an engine for `pdflatex` and `xelatex`: TeX Live or the TeX Live Docker image); without one it is
skipped. With `--runtime real` the writing roles plus `methods_reviewer` and `citation_reviewer` must be
routed. The `tex` CI job runs it together with `provenance` and checks that every paper was built, read from
its PDF and revised (`docs/dev/CI.md` §2).

```
uv run python evals/run.py provenance-review --runtime demo --offline
```

Run (2026-12-04, demo, TeX Live 2026, development Mac): 4 papers, 6 sections revised, 2 revisions rejected
(the hostile reviser's unsafe answers), **0** unsourced numbers (printed 0 on 4 PDFs, lint 0), 27 s.
Tests: `evals/tests/test_provenance_review.py` (the set, the failure rules, the hostile reviser, and a demo
run of two items where TeX is installed).

### `cite-support` (constructed, baseline only)

Checks the citation-support pipeline (`orange_core.papers.cite_support_job.check_one`,
`docs/dev/WRITING.md` part 5) on 24 constructed `(citing sentence, source text)` pairs in
`evals/datasets/cite-support.v0.jsonl` (`CiteSupportItem`, every item carrying `"constructed": true`):
English, Simplified Chinese and cross-language pairs across all five verdicts (`supported`,
`partly_supported`, `contradicted`, `not_found`, `cannot_check`) and both full-text and abstract bases,
including a prompt injection inside a passage, differing numbers and dropped hedges. No title, author,
venue, DOI or name of any real or invented paper appears anywhere in the set.

* **Honest limit:** all passages are constructed and **say nothing about quality on real papers**.
* **Metrics** (`cite_support_metrics`): overall `accuracy`, per-verdict `precision` and `recall`,
  `false_contradiction_rate` (non-`contradicted` items judged `contradicted`), and `quote_lowered_rate`
  (items lowered to `cannot_check / quote_not_found`).
* **Baseline only — no gate** (`BASELINE_ONLY_SETS`). Under `--runtime real`, running `all` skips
  `cite-support` and logs why (so scheduled workflows do not make extra paid model calls); naming
  `cite-support` explicitly runs it. `--runtime demo` and `--runtime replay` run it with `all` like any
  other set.

```
uv run python evals/run.py cite-support --runtime demo --offline
```

### `review-rule` (constructed, offline gate and capped retest)

`review-rule.v0.jsonl` contains 12 fully constructed cards (six English, six Simplified Chinese) and one
or two explicitly constructed works per card. The five groups are `fixable_only`, `counterexample`,
`already_done`, `cannot_tell`, and `doubt_only`. All cards and works are invented for this evaluation and
say nothing about real papers. The offline command enforces `rule_accuracy >= 1.0` and
`defects_lost <= 0` (every statement, every proof of a fatal claim and every counterexample said to defeat
the claim must be found in the list); it never calls a model, including with `--runtime real`:

```bash
uv run python evals/run.py review-rule
```

The maintainer retest runs the same `review_by_reasoning` function with configured models on selected
points of real projects, or on the constructed set. It does no search, judging, venue assessment, or
revision. A project is only read: its configuration, event state, local prompt/skill overrides, and HTTP
cache are copied to a scratch workspace (`.scratch/` in the output folder) with `external_search=off`,
and that copy is opened with `register=False` and removed afterward, also after SIGINT and SIGTERM. What
a killed run leaves there is removed by the next run. The output folder must be neither inside a
selected project nor around one, also when the paths differ only in upper and lower case. The original novelty rationale is not stored on a point, so the
retest uses `n_score` / `refuted_by` from the card; works reconstructed from the cache and closest-work
entries can differ from the original verification. A point without a usable literature cache is marked
`works_source: card` and uses its closest works (titles, with abstracts when stored). One line per point
says how many searches the cache does not hold.

```bash
# Real project points: print the estimate and stop without --yes; add --yes to make metered calls.
uv run python evals/retest_review.py --out /private/orange-retest --max-cost 20 \
  --project /path/to/project P0001 P0002 --yes

# Constructed points, with optional --items ID ... to select a subset.
uv run python evals/retest_review.py --out /private/orange-retest-set --max-cost 20 \
  --set review-rule --yes

# Configuration-free scripted check (no provider, key, network, --yes, or --max-cost needed).
uv run python evals/retest_review.py --demo --set review-rule --out /private/orange-retest-demo
```

Routing comes from `ORANGE_HOME/config.toml` plus project routing, or the `[models]` table of
`--routing FILE.toml`; fallbacks are removed so each answer has one named model and price. `--depth` is
`standard` (two reviewer families) or `deep` (three). The estimate uses the real prompt lengths, with
the project briefing and the inlined skills, and **guessed** answer lengths (2500 tokens for a reviewer, 900 for a check): low includes reviewers only,
high includes a check for every reviewer. The displayed worst case of one call is the dearest reviewer
call or full check (eight claims of the greatest length); it uses two requests, the input bound, `--max-output-tokens` (default 8000), catalog prices (for the input the higher of the plain
and the cache-write price), and the project's USD-to-CNY rate. The second request is
the correction of an invalid answer and also carries the errors of the first. The bound counts 32 KB for
them (`FEEDBACK_BYTES`, two bytes a token); a second request with more is not sent, and that call then
counts as failed.

**Two differences from Orange.** Reviewers get no tools here: Orange offers them built-in skills
(such as `claim-appraisal`) and project skills too long to inline through `load_skill`, and
reading them takes requests of its own, each of which would raise the worst case of every call and stop
the run that much earlier. The prompt does not name these skills, the plan prints which ones are left out,
and inlined project and user skills stay. The retest therefore says nothing about what a skill changes.
And an invalid answer is corrected once per call, not twice as in Orange; a call that fails is repeated
once in both.

The cap is enforced **before every runtime call**, serially across all instances sharing one output
folder, and includes spend already recorded in that folder (including an in-flight reservation if an
earlier process crashed mid-call). A failed call is booked at its worst case, except one that the
runtime stopped before a further request (too many invalid answers): there the reported usage is complete
and is booked. A
model without an input or output price stops the run before its first call across every selected project
and set. **The cap is the only guarantee**. It holds whatever the model asks for, but its worst case
rests on the provider honouring the output-token limit and on texts of at least two bytes a token. The SDK clients' own HTTP retries are switched off here, so each HTTP request is one
of the counted requests. A provider may still bill a request that timed out; that call is booked at its
worst case. Exit codes are 0 for a completed run or plan, 2 for usage/configuration, 3 when the
cap stops a call (resume with a higher `--max-cost`), 4 when a point has no result or an incomplete one
after errors, and 143 after SIGTERM.

Answers are saved per item and step with a digest of the prompt ref, output language, project
briefing/skills context, variables, model, output type, and rule; writes use a temporary file and atomic
rename as soon as a paid answer returns. A resume pays only for missing answers. A point for which a
call failed is listed as `incomplete` with the missing steps, never as right or wrong, and a resume asks
only those steps again; the second opinions wait until every reviewer has answered. `run.json` rejects
changed inputs, prompts, models, or settings; only a higher cap and appending points are allowed. A plan
without `--yes` compares with `run.json` but writes neither it nor `inputs/`.
The output folder contains `run.json`, `inputs/`, `answers/`, `ledger.jsonl`, and `results.json`.
**Keep it private: answers and results contain the text of the research points.** `answers/` holds the
models' answers unchanged, because a resume reads them back. In `inputs/`, `results.json` and error
messages the absolute paths of projects and the home folder and the provider URLs are replaced; raw
provider error messages are not written. For the constructed set the table reports right/wrong by group, but 12 points are too few
for a real-model accuracy gate; the deterministic offline gate above is the only enforced gate.


## Provenance and licences

* All item text (idea cards, direction descriptions, paraphrases, fabricated references) was written
  for Orange and is released under **CC0-1.0**.
* Real references and source papers appear only as bibliographic facts (identifiers, title, authors,
  year, venue) for identification; no abstracts or other text are copied.
* Fixtures are API responses of OpenAlex (CC0 data), Crossref (metadata, no abstracts or reference
  lists kept), arXiv (metadata; abstracts removed) and dblp (CC0), sanitised as described above.
* **venue-tier** (CCF half built 2026-12-11; OpenReview half pending): the CCF items' bibliographic
  metadata and abstracts come from **OpenAlex (CC0-1.0)**; CCF tier assignments are facts of the official
  CCF list (**7th edition, 2026**, AI category), confirmed against the official PDF (downloaded by the
  user, not redistributed) via `orange_core.venues.ccf`. OpenReview decisions and reviewer ratings (when
  that half is built) are facts under the venue's content licence as stated on OpenReview; dblp metadata
  is CC0 1.0. The `point` texts are paraphrases written for Orange under the repository licence
  (CC0-1.0); no title or abstract is copied. The committed synthetic test fixture
  (`tests/fixtures/venue-tier/`) is invented test data, not real papers.
* **cite-support** (`cite-support.v0.jsonl`): all 24 items are synthetic text constructed for Orange
  under **CC0-1.0** (`constructed: true`); no real or invented paper titles, authors, venues or DOIs
  appear, and results say nothing about quality on real papers.
* **review-rule** (`review-rule.v0.jsonl`): all 12 cards, works, abstracts, and scripted answers are
  constructed for Orange under **CC0-1.0** (`constructed: true`). Work titles carry an explicit
  constructed-source prefix and keys use `dblp:eval/<item id>`; they say nothing about real papers.
* Fabricated references (`label: fake`) are invented and must never be cited. Some of them carry
  **real researchers' names**, because they imitate a mis-citation of a real paper:
  `doi_wrong_title` / `arxiv_wrong_title` (cf-fake-018 to -024: an invented title on the real
  authors of the record the identifier resolves to, e.g. LeCun / Bengio / Hinton on an invented
  Nature title), `wrong_year` (cf-fake-031, -032) and `near_title` (cf-fake-033 to -036). The
  `fabricated_title`, `fabricated_doi`, `fabricated_arxiv` and `wrong_authors` items carry invented
  names. **No fabricated item may leave `evals/`**: never cite, quote, publish or paste them into a
  document, a prompt example or a model's training data.
