# Explore / verify / scan pipelines — design (build v0.1)

Plan references: §5.5 (long-running exploration), §5.2–§5.4 (state machine, scoring, venue fit),
§5.6 (questions), D5 (durability), D1′ (DeepScientist funnel, OpenCode /goal verdicts, OpenScience
StudyDriver ideas). Code lives in `orange_core/explore/` (pipelines) and is driven through
`orange_core.jobs.JobContext` (ARCHITECTURE §6). **Flow is deterministic code; only judgments
are LLM calls** (plan §3 principle 2).

## 1. Direction intake

* `direction/direction.md` is user-authored and authoritative (file authority rule §5.1).
  `DirectionService.set_text()` writes it and commits `direction.set {text_sha256}`.
* **Analyze** (LLM, role `direction_clarifier`, prompt `direction_clarifier/analyze`): returns the
  6-item checklist `domain, problem, method, data, metric, compute`, each
  `{present: bool, value: str|None, evidence: str|None}`. `missing >= 3` ⇒ **coarse**, else
  **detailed** (computed in code from the checklist, not by the model). Commit `direction.analyzed`.
* **Detailed**: for every missing item ask one blocking question (category map: domain→scope,
  problem→hypothesis, method→other, data→dataset, metric→metric, compute→budget). Answers and
  sourced assumptions are rendered into `direction/clarifications.md`.
* **Coarse** ⇒ **scan job**: deterministic literature retrieval (OpenAlex: last 3 years, top cited +
  newest, via `LiteratureService`), then LLM synthesis (`direction_clarifier/scan_synthesis`) of
  3–8 sub-directions `{title, summary, heat, competition, compute_need, venue_match, key_works[]}`
  where `key_works` must be keys of retrieved works (others are dropped and logged). Write
  `direction/scan.md`, commit `direction.scanned`, then ask a blocking `scope` question whose
  options are the sub-directions (answer may list several: "1,3"). The explore job does not start
  layer 1 until it is answered (`direction.subdirections_selected`).

## 2. Explore job (rounds)

Params: `hours, budget (display currency), max_rounds (<=50), depth quick|standard|deep, top_k,
explorers, keep_awake`. Defaults from `[explore]`/`[budget]` in `orange.toml`.

Each round `r`:

1. `ctx.checkpoint()`; stop checks (code): time window (`ctx.now()` vs start + hours), budget
   (`BudgetService.check`), `max_rounds`, `idle_rounds >= idle_rounds_stop`. Round verdict follows
   the /goal contract: `done | continue | blocked | paused | wait` (blocked = waiting on a
   direction-level question; paused = budget exhausted or user pause).
2. **Context** (step): direction + clarifications + selected sub-directions, existing point titles &
   hypotheses, negative memory (archived negative points with reasons), findings memory (lessons
   from previous rounds, max ~20 bullet lines).
3. **Layer 1 — explorers** (parallel steps, `asyncio.gather` over `ctx.step`): perspectives
   `gap` (literature gaps), `transfer` (method transfer), `data` (new data / benchmark). Each runs
   with a clean context and returns `<= cards_per_explorer` `ExplorerCard`s (≤ ~2k tokens):
   `title, problem, hypothesis (falsifiable), motivation, method, datasets, claimed_delta,
   validation_idea, search_queries (2–4), risks`.
4. **Dedupe** (pure code): against existing points, negative memory and the round itself
   (rapidfuzz `token_set_ratio` on title + hypothesis ≥ 85 ⇒ drop with `duplicate_of`).
5. **Cheap novelty screen** per card: step = literature search with the card's queries
   (keywords-only privacy mode respected) → ≤ 10 unique works; step = `novelty_critic/screen`
   (prefer a model family different from the explorer's) returns
   `{n_score, refuted_by: key|None, closest: [{key, differences{problem,method,data,finding}}],
   rationale}`. **Any key not in the retrieved set is discarded** (anti-hallucination); a
   `refuted_by` must cite a retrieved key or it is ignored.
6. **Pre-verification scoring**: judge panel (`resolve_panel('judge')`: ≥3 judges, ≥2 families,
   prompts `judge/score_v1..v3` = paraphrased variants) → per judge `{N,S,F,V,C: {value, evidence}}`.
   N is capped at the critic's `n_score` (and 0 if refuted). Aggregate with
   `points.scoring.aggregate_judges` (disagreement > 1 ⇒ needs_human_review).
7. **Create candidates** (`PointService.create_candidate`, idem `job:round:card#`) with
   scores, `closest_work` as verified `WorkRef`s, provenance (models, prompt refs, queries).
   Cards failing pre-gates are created then immediately archived as negative memory with reason
   (so they are never re-proposed).
8. **Layer 2 — selection**: among all live candidates, rank by
   `composite/100 + c * sqrt(ln(R+1) / (1 + rounds_considered))` (UCB, `c = exploration_c`), pick
   `top_k` ⇒ `enqueue`; others `rounds_unselected += 1`, aged out after
   `candidate_max_unselected_rounds` (negative memory). Verification order: selected > user-added
   > agent; pinned first (`points` priority key).
9. **Verification** of queued points (budget permitting, skipping points with `needs_input` or
   `paused`): see §3. Outcomes go through `PointService.finish_verification`.
10. **Findings memory**: append deterministic lessons (drop reasons, refuting works) —
    `memory.finding_added`.
11. **Progress**: `job.progress` events at every phase change:
    `{round, max_rounds, phase, agents:[{role, activity}], points_added, points_dropped,
    spent, budget, open_questions}`.

End of window ⇒ **report** `direction/reports/<job-id>.md` (new points ranked by composite with
one-line conclusion, dropped points + reasons, cost breakdown by role/stage, open questions) and
`report.generated`.

## 3. Verification (depths)

* **quick** (node 1): broader literature scan (extra queries from the card + closest works'
  titles) + novelty re-check + **reasoning verification** by ≥2 model families
  (`judge/reasoning_verify`): `{passes, literature_chain, argument, counterexamples_considered[],
  failure_modes[], upgrade_experiment}`. All families pass ⇒ reasoning-verified
  (`evidence_type=reasoning`, `validation.upgrade_experiment` recorded); split ⇒ `inconclusive`.
* **standard**: quick + MVE experiment when the point is experiment-verifiable within the MVE caps
  (M1b; in v0.1 falls back to reasoning and records why).
* **deep**: standard + one extra family / judge and venue fit for every target.
* Gates & outcome: `points.scoring.classify_verification` (refuted / N=0 / F<2 / ethics ⇒ rejected;
  split ⇒ inconclusive; else venue assessment ⇒ `venues.save_decision` ⇒ verified | below_bar).
* Venue assessment: for each `[venues].targets` entry, `venues.assess_point` ⇒ verdicts recorded
  with `PointService.record_venue_verdicts`; conclusion via `points.scoring.build_conclusion`.
* **User-added points**: if hypothesis/method are empty, a `explorer/complete_card` step drafts
  them; missing key info ⇒ `NeedsInput` ⇒ point-level blocking question (point gets
  `needs_input`, job continues with other points; the point is retried in a later round after
  the answer, whose text is added to its context).

## 4. Questions & waiting

* Agents may return `NeedsInput` only where `allow_needs_input=True` (clarifier, complete_card,
  verification). The blocking decision is `questions.rules.is_blocking` — never the model's.
* Point-level questions never block the job; direction-level (scope) questions block it via
  `ctx.wait_for_answer(qid)` (DBOS.recv in production).
* Non-blocking assumptions require a basis (`QuestionService.record_assumption`), else a question.

## 5. Budget, cost, failure

* All LLM calls go through `MeteredRuntime`; `BudgetExceeded` ⇒ job pauses (`job.state_changed
  paused`, reason budget) and can be resumed after `budget.raised`.
* LLM / HTTP failures inside a step are retried by the step wrapper (bounded); a point whose
  verification fails 3 times gets the `failed` flag.
* Every step that writes events passes an `idem` derived from `(job_id, round, step, item)`.

## 6. Determinism checklist (DBOS)

No clock/random/I-O outside `ctx.step`; step outputs are JSON (`model_dump(mode="json")`); the
order of `ctx.step` calls depends only on previous step results; parallel steps are started in a
fixed order (`asyncio.gather` over a list built deterministically).
