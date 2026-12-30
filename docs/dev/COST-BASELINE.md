# Cost baseline (`orange budget report`, `scripts/cost_baseline.py`)

Plan reference: M0 P1-4 ("cost and quotas: at least 20 points, 3 directions; P50 and P90 of tokens,
cost and OpenAlex calls per point; the P50 cost of verifying one point at most a target, e.g. 5 CNY;
fallback: tune the funnel so the cheap screening stops more points").

## 1. What is counted

**Background model calls** contribute one `budget.charged` event per execution of a model call
(`orange_core.budget.MeteredRuntime`), with `job_id`, `point_id`, `stage`, `role`, tokens and price.
Calls made for a card of an exploration round before the card is a point (the cheap screen and the
judges' pre-scores) also carry `card: "r<round>:<index>"` (`CallAttribution.card`; the field is
written only when set), so the report can count that work per card.
Since the crash drill (`docs/dev/M0-CRASH-DRILL.md`) an execution that never returned is charged too
(`interrupted`, estimated from the next execution), so the report matches the provider's bill.

**Reasoning checks.** Under `defects-1`, each reviewer family with fatal claims requiring a second
opinion adds one `judge.defect_check` call (role `judge`, stage `verify`, charged to the point).
One call covers up to eight claims. A pass adds 0–2 calls at `quick` or `standard` depth and 0–3
at `deep`, on top of the reviewer calls. A fresh pass after revision has the same bounds.
These are call limits. The additional token usage and cost have not been measured.

**Chat model requests** each contribute a charge through `orange_core.budget.RequestMeter`, with role
`orchestrator`, stage `chat` and the thread's `conversation_id`. They have no job or point. The
`stages[]` row for `chat` has unit `job` and groups all such requests across conversations into a
single unit. Their known costs contribute to `totals.unshared_cost`.

**Literature requests** are counted per job and point:

* `orange_core.literature.http.count_literature_calls()` is a context manager over a `ContextVar`
  (tasks started inside it, e.g. by `asyncio.gather`, add to the same counter). `LiteratureHttp`
  records every request it sends (each retry counts: it uses the service's rate limit or credits)
  and, separately, every answer served from its HTTP cache. Offline corpora (demo mode, tests) record
  each lookup as one request of their source. Nothing is logged or stored at this level.
* The three lookup steps of the explore pipelines (`orange_core.explore.pipelines`) count their
  requests and write **one** `budget.literature_used` event per step when something was counted:
  the domain scan (`stage: scan`), the cheap screen of each kept card (`screen`, no point yet, with
  the `card`) and the novelty re-check of a verification (`verify`, with the point id). A venue
  assessment step (`<tag>:venue:<j>` of a verification or an `assess` job) counts the OpenAlex requests of
  its scope similarity (`venue_assess`, with the point id; nothing without an embedder, see VENUES.md §8).
  The event's idempotency key is derived from the step's (`budget.literature_used:<job>:a<attempt>:<step>`),
  so a replayed step writes nothing new.

  ```json
  {"type": "budget.literature_used", "subject": "J0004",
   "data": {"job_id": "J0004", "point_id": "P0012", "stage": "verify",
            "requests": {"arxiv": 10, "crossref": 10, "openalex": 2}, "cache_hits": {}}}
  ```

  Volume: about one line per screened card and per verification. The demo run of §3
  (`--points 6 --rounds 1 --max-jobs 2`, one exploration) wrote 10 such events out of 114 in total:
  3,539 of 104,226 bytes (3.4 %; 3,455 of 103,806 bytes, 3.3 %, before the `card` field was added,
  which costs about 420 bytes in that run over all charge and literature events).
* The budget slice keeps the entries (`BudgetState.literature`) and which job created each point
  (`point_jobs`, from the `<job>:a<n>:` idempotency key of `point.created`).

Literature counts exclude lookups outside a job (including chat tools and `orange api test`) and
lookups from before literature metering (the report then notes `no_literature_counts`). If the process dies after a lookup step
wrote its event but before DBOS recorded the step, the re-executed step's requests are not counted
again (its event has the same idempotency key); most of them are cache hits by then.

## 2. The report (`orange_core.budget.report.build_report`)

Pure arithmetic over the projected budget slice. Filters: `job_id` (calls and lookups of one job),
`since` (on or after a UTC date). Money is converted to `[budget] currency` at report time.

| Group | One unit is | Contains |
|---|---|---|
| `per_point` | a point with attributed activity, or created by a job in the report | calls and lookups carrying its id: completing the card, novelty re-check, judges, reasoning verification, venue fit |
| `per_point_all_in` | the same points | plus an equal share of the unattributed spend of the job that created the point (idea generation, cheap screen, pre-scores of cards, which run before the point exists) |
| `per_verification` | one (point, job) pair | the verification stages `complete_card`, `verify`, `score`, `venue_assess` of one point in one job |
| `stages[]` | one row per stage **and** `unit`: `point` = one (point, job) pair; `card` = one card of an exploration round before it is a point; `job` = one job | everything of that ledger stage with that kind of attribution (`unattributed` for calls without a stage) |

Rows never mix units of different sizes: the `score` stage has a `card` row (the round's
pre-scores, three judges per card) and, when a verification re-scores a point, a separate `point` row;
`screen` is per card; idea generation (`explore`), the domain scan and the direction analysis are per
job. Pre-point work from logs written before the `card` field existed falls into a `job` row of its
stage. `verification` is true only for `point` rows of the verification stages.

Each group is a `UnitMetrics`: `units`, and `Distribution`s (`n`, `p50`, `p90`, `mean`, `max`,
`total`) of `tokens` (input + output; cache tokens are in `totals`), `cost`, `calls`, `literature`
(all services) and `literature_by_source`. Percentiles interpolate linearly between closest ranks
(numpy's default, R type 7): `[1, 2, 3, 4]` gives P50 2.5 and P90 3.7.

`target` checks plan P1-4: `p50` of `per_verification.cost` against `[budget] verify_cost_target`
(default 5.0 in the budget currency; `orange config set budget.verify_cost_target 3`, web Settings →
Budget). `status` is `pass`, `fail` or `no_data`. It is a target, not a limit. Spend of jobs that
created no point (a domain scan, a verify job's own overhead) is `totals.unshared_cost` and part of
no per-point figure. `notes`: `no_data`, `unknown_prices`, `estimated_prices`,
`no_literature_counts` (messages `budget.report.note.<code>`). The model is versioned
(`version: 1`).

Clients: `GET /workspaces/{ws}/budget/report?job=&since=`; `orange budget report [--job J]
[--since YYYY-MM-DD] [--json]` (per-point / all-in / verification table with P50, P90 and total per
quantity and service; a stage table with a "one unit is" column (point / card / job) and P50 and
P90; literature requests per stage and service); the web shows the target check and a compact
P50 / P90 table of the three groups in Settings → Budget (no stage table there).

## 3. `scripts/cost_baseline.py`

```sh
uv run python scripts/cost_baseline.py                          # demo runtime, 20 points, 3 directions
uv run python scripts/cost_baseline.py --points 30 --rounds 3
uv run python scripts/cost_baseline.py --runtime real           # configured models + live literature APIs, cap 30 CNY
uv run python scripts/cost_baseline.py --runtime real --max-cost 80
uv run python scripts/cost_baseline.py --direction "…" --direction "…"
```

It creates a scratch workspace (no git, not registered) under the results folder, explores the
directions one after the other (by default three, one of them computational engineering) with quick
verification until the workspace has `--points` points or `--max-jobs` explorations ran, answers the
scope question with the first sub-direction, and stops early when a whole pass over the directions
added nothing (`stopped: no_new_points`) or the cost cap is spent (`stopped: budget_exhausted`). Output (git-ignored): `evals/results/cost-baseline-<UTC stamp>/report.json`
(`BudgetReport`), `report.md`, `run.json`. Exit status 0, 2 when the runtime is unavailable, 1 on
other failures. With the demo runtime `ORANGE_HOME` is a temporary folder unless `--home` or
`ORANGE_HOME` is given.

`--runtime real` spends money on the configured providers and sends keyword queries to the
literature APIs (`[literature] external_search = keywords_only`); it needs routed roles and a judge
panel in `~/.orange/config.toml`. Before creating the scratch workspace it checks all selected
exploration roles, their fallback chains and judge panel members, including implicit presets.
An unknown remote price refuses the run with `budget.price_unknown` (exit 2). Set the actual
rates with `orange provider price` before retrying. The cap must be finite and positive.
For the separate capped reasoning-review retest (0–2 extra checks per standard pass, 0–3 at deep), see `evals/README.md#review-rule-constructed-offline-gate-and-capped-retest`.

Cost cap: `--max-cost <CNY>` sets the scratch workspace's `[budget] project_limit` (and
`[budget] currency = "CNY"`). It defaults to 30 CNY with `--runtime real` and to no cap with the demo
runtime. The budget is checked before every model call: once the cap is spent the exploration pauses
(`outcome: paused`, `reason: budget`) and the script stops with `stopped: budget_exhausted`. Calls that
were already running in parallel are still charged, so the total can end slightly above the cap.
`run.json` records `max_cost` and `max_cost_currency`; `report.md` shows the cap. **Not run yet**: no provider keys were available when this was
built, so there is no measured baseline of real costs.

Demo run on 2026-11-29 (`--points 6 --rounds 1 --max-jobs 2`; scripted calls at the demo price,
offline corpus, so the numbers only check the tooling): 6 points, 1 exploration, 42 model calls,
0.91 CNY; per point P50 0.03 / P90 0.10 CNY; per verification P50 0.10 CNY over 3 verifications
(target 5: pass); literature requests arxiv 41, crossref 41, openalex 20. Stage rows: `score` per
card n=6, P50 0.07 CNY (before the per-card split this was one per-job unit of 0.42 CNY); `screen`
per card n=6, P50 0.02 CNY; `verify` per point n=3, P50 0.07 CNY.

## 4. Tests

`packages/orange-core/tests/budget/test_budget_report.py` (request, retry and cache-hit counting,
concurrent tasks, events and `point_jobs`, percentiles, per point / verification / target, stage rows
per point / card / job, filters, a demo exploration that counts literature per point and per card),
`evals/tests/test_cost_baseline.py` (demo run, stop rules including the cost cap, exit codes), the API, CLI and web tests listed in `docs/dev/WRITING-PACK.md` §6.
