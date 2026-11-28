# Attempt budgets

> Adapted from EvoSkills `skills/experiment-pipeline/references/attempt-budget-guide.md`
> (https://github.com/EvoScientist/EvoSkills, commit `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28`,
> Copyright 2026 EvoScientist, Apache License 2.0 — see `../LICENSE.txt`). Modified for Orange: budgets
> are pre-registered in the experiment contract, extensions are the user's decision, and memory updates
> go through Orange's point records.

Upstream (following the EvoScientist paper) sets a maximum number of attempts per stage:
20 / 12 / 12 / 18 for stages 1–4. The budget exists to force systematic thinking: when attempts are
limited, each one is designed to be informative. In Orange these numbers are **defaults proposed in the
experiment contract**; the user may change them before Stage 1, and only the user may extend them
afterwards. Orange's money and time budget applies independently.

## Why these defaults

**Stage 1 — 20 attempts.** The least predictable stage: papers omit details, code depends on specific
versions, evaluation protocols differ subtly. A typical split: attempts 1–3 run the reported settings;
4–8 debug the data pipeline and evaluation; 9–14 resolve framework or version differences; 15–18 close
the remaining gap; 19–20 confirm with several seeds.

**Stage 2 — 12 attempts.** Tuning has diminishing returns. Roughly: 1–4 coarse learning-rate search;
5–7 batch size and loss weights; 8–10 regularisation and refinement; 11–12 stability check with three
seeds. Beyond twelve, either the parameters do not matter or the problem is not a tuning problem.

**Stage 3 — 12 attempts.** If the idea is sound, twelve systematic attempts should get it working:
1–3 incremental integration; 4–6 first full runs and debugging; 7–9 optimisation and comparison;
10–12 verification and edge cases. More suggests a fundamental problem, not an engineering one.

**Stage 4 — 18 attempts.** A method with four or five components needs one leave-one-out run each,
two or three interaction tests and a few verification runs (about 9–12), plus room for investigation.
Roughly: 1–5 leave-one-out; 6–8 interactions; 9–11 substitutions; 12–15 additive ablation; 16–18
verification.

**Total**: 20 + 12 + 12 + 18 = 62 attempts. Exceeding this across the pipeline is a signal to step back
and ask whether the direction is viable — and to report that to the user rather than continue.

## Adjusting the budget (before Stage 1, in the contract)

Propose an adjustment with its reason; the user approves it as part of the contract.

| Situation | Proposed adjustment |
|---|---|
| Novel or poorly documented baseline | Stage 1: +5 to +10 |
| Method with 6+ components | Stage 4: +6 to +12 |
| Several datasets to validate on | Stage 3: +3 to +5 per dataset |
| Multi-objective optimisation | Stage 2: +3 to +5 |
| Well-documented baseline with official code | Stage 1: −5 to −10 |
| Method with 1–2 components | Stage 4: −6 to −10 |
| Known-good ranges from earlier work in this workspace | Stage 2: −3 to −5 |

## Stopping early

Stop before the budget runs out when:

- **the gate is clearly met** — do not spend attempts because they are available;
- **the gate is clearly unreachable** — for example (upstream rules of thumb): Stage 1 still far from the
  reported values after 10+ attempts with different debugging strategies; Stage 2 no configuration
  meeting the stability gate (coefficient of variation over ≥ 3 seeds) after 8 attempts; Stage 3 method below the baseline after 8+ varied attempts; Stage 4
  removing a component consistently improves results;
- **returns are diminishing** — several consecutive attempts that change different things give the same
  result: the axis you are varying does not matter.

## When the budget is exhausted

1. Summarise the trajectory: what was tried, the run ids and ledger values, the patterns.
2. Classify the situation and report it to the user with options:
   - **nearly there** — ask for a small extension (upstream suggests 3–5 attempts);
   - **stuck on one issue** — propose a focused diagnosis plan;
   - **no progress despite systematic attempts** — propose recording an implementation or fundamental
     failure on the point (see the Stage 3 failure classification in `../SKILL.md`).
3. Record the outcome on the point either way: an exhausted budget is evidence about what does not work.
