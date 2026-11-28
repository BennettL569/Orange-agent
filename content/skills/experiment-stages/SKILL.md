---
name: experiment-stages
description: >-
  Run the experiments of a selected research point as four ordered stages with attempt budgets and
  pre-registered gates: reproduce the baseline, tune it, validate the proposed method, ablate every
  claimed component. Each attempt follows plan, run, record, diagnose, revise; numbers come only from
  the evidence ledger, the evaluator and data splits stay read-only, and gates or budgets change only
  with the user's approval. Use after a point is selected and its experiment contract exists; for the
  quick verification MVE use research-point-card instead.
  把已选研究点的实验分成四个有序阶段执行，每阶段有尝试次数预算和预先登记的通过条件：复现基线、调参、验证所提方法、对每个声称的组件做消融。每次尝试都按“计划、运行、记录、诊断、修正”进行；数字只来自证据账本，评估器和数据划分只读，改通过条件或预算必须经你同意。用于研究点选定且实验契约已就绪之后；快速验证阶段的小实验请用 research-point-card。
license: Apache-2.0 (ported from EvoSkills; see LICENSE.txt)
disable-model-invocation: true
metadata:
  orange:
    stage: experimenting
    min-version: "0.1.0"
    version: "1"
    source: "EvoSkills@85ad685d1df5ed1d7fe641564d04bb8a3dec8f28"
    upstream-path: skills/experiment-pipeline
---

# Experiment stages

> Ported from EvoSkills `skills/experiment-pipeline` (SKILL.md and
> `references/attempt-budget-guide.md`), https://github.com/EvoScientist/EvoSkills at commit
> `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28`, Copyright 2026 EvoScientist, licensed under the Apache
> License 2.0 (`LICENSE.txt` in this folder). Modified for Orange: experiments run under Orange's
> experiment contract, RunSpec and evidence ledger; evo-memory and experiment-craft were replaced by
> Orange's point records and an inline diagnosis; gates and budgets became pre-registered, user-owned
> settings. Full change list: `third_party/EvoSkills/CHANGES.md`.

A structured four-stage way to execute the experiments of a research point, from baseline
reproduction to ablation, with attempt budgets and gate conditions that prevent wasted effort.

**Milestone note.** Orange runs full experiment pipelines from M1b (experiment runner and ledger, plan
§5.10). In M1a only the verification MVE runs; the MVE is a signal check within the MVE caps, not this
pipeline (see "Relation to the MVE" below). Until M1b this skill is left out of the model's skill
catalog (`disable-model-invocation: true`); a person can still open it.

## Orange rules (they override anything below)

1. **Contract first.** Before Stage 1 the point has an experiment contract (`contract.yaml`:
   hypothesis, metrics, baselines, ablation plan, datasets, budget, stop-loss rules — plan §5.2),
   approved by the user when the project requires approval. Gates and per-stage attempt budgets are
   written into the contract **before the first run**.
2. **Changing a gate, metric, dataset, baseline or budget after seeing results is the user's decision.**
   Ask (in a background job: an inbox question; only the affected point waits) and record the change;
   never swap a metric silently (rigor item `no_post_hoc_metric_swap`).
3. **The evaluator and the data splits are Orange-managed and read-only** (rigor items
   `sealed_evaluator`, `no_leakage`). Never edit the evaluator, never look at or tune on the test split,
   never copy test data into training code.
4. **Numbers come from the ledger.** Every run goes through a RunSpec and leaves a `run.json`; metrics
   reach `results/ledger.jsonl` only through analysis code. Reports quote ledger values by run id;
   never type or estimate a metric by hand, never drop a failed run from the record.
5. **Two budgets apply.** The attempt budget below counts runs per stage; Orange's money and time budget
   (and the MVE caps during verification) still applies. Exhausting either stops the stage; extending
   either is the user's decision.
6. **Third-party baseline code**: check its license before copying it into the project; code under
   GPL / AGPL or without a license is run from its own checkout, not pasted in (plan D12).
7. **Missing infrastructure is reported, not imitated.** The experiment contract (`contract.yaml`),
   the RunSpec runner and the ledger (`results/ledger.jsonl`) arrive with M1b. If one of them does not
   exist in this workspace, tell the user which piece is missing and stop at planning: do not create a
   stand-in ledger or contract file, do not run experiments outside Orange's runner, and report no
   result numbers.

## Four stages

Each stage repeats **plan → run → record → diagnose → revise** per attempt:

| Stage | Goal | Default budget | Default gate (proposed in the contract) |
|---|---|---|---|
| 1. Baseline reproduction | Get baseline code running and reproduce known results | ≤ 20 attempts | Primary metric within 2 % of the reported value as a relative gap, \|m − m_rep\| / \|m_rep\| ≤ 2 % (or within the reported variance) |
| 2. Tuning | Find a stable configuration for this setup | ≤ 12 attempts | Coefficient of variation (std / mean) of the primary metric < 5 % over ≥ 3 seeds |
| 3. Proposed method | Implement and validate the method | ≤ 12 attempts | Beats the tuned baseline on the primary metric, consistently across ≥ 3 seeds |
| 4. Ablation | Show each claimed component's contribution | ≤ 18 attempts | Every claimed contribution backed by a controlled experiment |

The defaults (62 attempts in total) come from upstream EvoSkills and are starting proposals, not
standards: the user may change them in the contract before Stage 1. The contract states each gate
exactly: the metric, the seeds, and whether a gap is relative (the default above) or in absolute
percentage points (for metrics that are already percentages, such as accuracy, say which one).
A "seed" is an independent run with a different random seed; "≥ 3 seeds" means at least three.
Rationale and adjustment rules: `references/attempt-budgets.md`. Each stage writes its artifacts under
the point's experiment folder, one subfolder per stage.

Gates and Orange's evidence score E (plan §5.3) line up as follows: meeting the Stage 3 gate with ≥ 3
seeds corresponds to E = 3; adding Stage 4 ablations or robustness checks supports E = 4; a significance
test on top supports E = 5. The E score is still assigned by Orange's scoring, with evidence.

### The stage loop

1. **Plan**: state the hypothesis of this attempt and what you expect to see.
2. **Run**: launch it through a RunSpec; the exact configuration and code version are recorded.
3. **Record**: log the attempt immediately (format below), with the run id.
4. **Diagnose**: compare with the expectation. If it matches, check the gate. If not, run the diagnosis
   below before the next attempt.
5. **Revise**: advance (gate met) or plan the next attempt (gate not met).

## Stage 1: Baseline reproduction

**Why**: if the baseline cannot be reproduced, every later comparison is meaningless. This stage
validates the data pipeline, the evaluation path and your understanding of prior work.

**Process**:
1. Find the baseline code (official repository, a maintained re-implementation, or an implementation
   from the paper's description); check its license (rule 6).
2. Get it running in the experiment environment (`env/uv.lock` or `pixi.lock`).
3. Match the reported configuration: data splits, preprocessing, hyperparameters.
4. Run and compare with the reported metrics. If the gap exceeds the gate, diagnose it.
5. Usual causes: seeds, different splits, unreported augmentation, framework versions.

If the first five attempts all miss by a wide margin (upstream suggests a relative gap > 10 %), stop
trying variations and diagnose systematically before spending more attempts.

## Stage 2: Tuning

**Why**: published hyperparameters were tuned for the authors' setup; tuning now keeps a sub-optimal
baseline from inflating the method's apparent gain.

**Process**: identify the most sensitive hyperparameters (usually learning rate → batch size → loss
weights → regularisation → architecture-specific ones), search coarsely, narrow, then confirm the final
configuration with three independent seeds. Tune on the validation split only. If results vary wildly
across seeds (upstream suggests a coefficient of variation > 20 %), diagnose training instability
before tuning further.

## Stage 3: Proposed method

**Why**: with a verified baseline and a tuned configuration, an improvement can be attributed to the
method rather than to setup differences.

**Process**: add the method's components one at a time to the working baseline; test each integration;
run the full comparison against the Stage 2 configuration; if it underperforms, isolate which component
causes the gap. If a single component causes a large regression (upstream suggests a relative drop
> 20 %), debug it before adding the next. Never integrate the whole method in one step.

**Failure classification**: if the budget is exhausted without executable code, or the method still
underperforms the tuned baseline, classify the failure:
- **implementation failure** — bugs or missing tricks; retryable later;
- **fundamental failure** — the core idea does not work in this setting.

Record the classification and its evidence on the point. A fundamental failure is reported to the
user with the evidence; archiving the point or marking the hypothesis refuted is the user's decision for
user-added points.

## Stage 4: Ablation

**Why**: reviewers ask whether each component is necessary, and ablations tell you why the method works.

**Process**: list every component claimed to contribute; remove one at a time and measure; test
interactions where components depend on each other; check that no removal *improves* the result (that
would invalidate the claim). Three designs:
- **leave-one-out**: each component's marginal contribution;
- **additive**: start from the baseline and add components one by one;
- **substitution**: replace a component with a reasonable alternative.

If an ablation contradicts the hypothesis, diagnose before drawing conclusions, and report it.

## Diagnosis (when an attempt fails)

Upstream hands failures to a separate `experiment-craft` skill that Orange did not port. Use this short
form instead:

1. **Observe**: what exactly differs from the expectation (metric, curve, error), with run ids.
2. **Hypothesise**: list candidate causes, most likely first.
3. **Test**: design the cheapest check that separates them (a unit check, a tiny run, a log inspection).
4. **Conclude**: which cause the evidence supports.
5. **Prescribe**: the plan for the next attempt.

Reading logs and reasoning do not consume an attempt; any run launched to test a cause does, and it is
recorded like any other attempt.

## Attempt log

Record every attempt in all stages:

- stage and attempt number;
- hypothesis: what you expected and why (specific: "lowering LR from 1e-3 to 1e-4 should stop the
  oscillation seen in attempt 3", not "try a smaller LR");
- code and configuration changes (summary, plus the commit or diff hash recorded by the run);
- result: run ids and the ledger values, plus observations;
- analysis: confirmed or refuted, and what was learned; tag reusable tricks `[reusable]`.

## Counterintuitive rules

1. **Baseline reproduction is not wasted time**: most "the method does not work" bugs are baseline
   setup bugs.
2. **Budgets prevent rabbit holes**: with a fixed budget each attempt is designed to be informative;
   attempt 47 is rarely more informative than attempt 12.
3. **Stage order is non-negotiable**: skipping Stage 1 leaves Stage 3 on unverified ground; skipping
   Stage 2 confounds the method with better hyperparameters.
4. **Ablation is primary evidence, not cleanup**.
5. **Failed attempts are data**: log them; they narrow the search and inform later work.
6. **Stopping early is a feature**: when the gate is clearly met, move on; when it is clearly
   unreachable, stop and report instead of burning the remaining budget.

## Relation to the MVE (M1a)

During verification a point gets a minimal verification experiment (MVE) designed with the
`research-point-card` skill: default caps 2 h wall-clock, 1 GPU-hour (CPU only without a GPU),
≤ 10 CNY of LLM spend per point, public data subsets or synthetic data, ≥ 3 seeds, metric, baseline and
stop-loss fixed before running. It answers only "is there a signal". The four stages above start after
the user selects the point: `start_work` moves it from `selected` to `in_progress` at stage `planning`,
where the contract is drafted and approved; `advance_stage` then moves it to `experimenting`, and
Stage 1 begins.

## Handoff

| Artifact | From stage | Used by |
|---|---|---|
| Reproduced baseline results | 1 | comparison tables, setup section |
| Final configuration | 2 | reproducibility section |
| Method vs baseline comparison | 3 | main results |
| Ablation results | 4 | ablation tables, contribution claims |
| Attempt logs (all stages) | all | method details, supplementary material, `paper-drafting` |

## References

| Topic | File |
|---|---|
| Budget rationale, adjustment and early stopping | `references/attempt-budgets.md` |
| Chinese notes (中文说明) | `references/zh-CN.md` |
