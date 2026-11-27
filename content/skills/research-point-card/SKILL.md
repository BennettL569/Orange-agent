---
name: research-point-card
description: >-
  Write a research point card that can be tested: a falsifiable hypothesis with a metric and a
  threshold, the closest verified prior work, the claimed delta, and a minimum viable experiment
  (MVE) that fits the default caps. Use when generating, completing or reviewing a point.
  撰写可检验的研究点卡片：带指标和阈值的可证伪假设、已核验的最接近工作、声称的增量，以及符合默认上限的最小可行实验（MVE）方案。用于生成、补全或审阅研究点。
metadata:
  orange:
    stage: explore
    min-version: "0.1.0"
    version: "1"
---

# Research point card

A point card is a promise that can be checked. Every field should help someone decide, quickly and
cheaply, whether the idea survives contact with data or with the literature.

## Fields

| Field | What to write | Test of a good answer |
|---|---|---|
| Title | ≤ 15 words, names the object and the change | Could be a section heading |
| Problem | Who has the problem and what fails today | Mentions a concrete setting |
| Hypothesis | "If we do X in setting S, metric M changes by at least Δ compared with baseline B" | Has X, S, M, Δ and B; a result could contradict it |
| Motivation | Why the hypothesis is plausible: mechanism, prior evidence, observation | Points to a reason, not to hype |
| Closest work | 1–5 works with verified keys and a one-line difference each | Keys came from real lookups |
| Claimed delta | What is new relative to the closest work, by dimension (problem / method / data / finding) | Matches the difference table |
| Method | The intervention in enough detail to implement | A colleague could start coding |
| Validation | `experiment` or `reasoning`, and why | Fits the evidence the claim needs |
| MVE plan | Smallest experiment that can falsify the hypothesis | Within the caps below |
| Success / stop rule | Thresholds decided **before** running | Numeric where possible |
| Resources | Data, compute, software, people | Each item available or marked missing |
| Risks | What could make the result meaningless | Includes leakage and unfair baselines |
| Open questions | Decisions only the user can make | Phrased as questions with options |

## Making the hypothesis falsifiable

- Name the metric and how it is computed (dataset split, averaging, number of seeds).
- Name the baseline and keep it fair: same data, same tuning budget, same evaluation code.
- Give a threshold (Δ) and a direction. "Improves performance" is not falsifiable; "raises top-1
  accuracy on the held-out split by ≥ 1.0 point over B, averaged over 3 seeds" is.
- State the setting that limits the claim (data regime, scale, domain). A narrow claim that can be
  tested beats a broad one that cannot.
- If you cannot write a result that would refute the hypothesis, the point is not ready: add an
  open question instead of a vague hypothesis.

## Designing the MVE

Default caps (a project may change them): ≤ 2 hours wall-clock per run, ≤ 1 GPU-hour (CPU only when
no GPU), ≤ 10 CNY of LLM spend per point, public dataset subsets or synthetic data only. The MVE only has to show
whether a signal exists.

1. Pick the cheapest setting where the effect should already be visible.
2. Fix the metric, the baseline, the seeds (at least 3) and the stop rule before running.
3. Keep the evaluator read-only and separate from the code being tested.
4. Plan one ablation that removes the proposed ingredient; without it the result cannot be attributed.
5. Write down what each outcome would mean: signal, no signal, or inconclusive (could not run).

For `reasoning` validation (no experiment), the MVE section lists the literature chain, the
derivation or complexity argument, the counterexample search, and the smallest experiment that would
upgrade the evidence later.

## Anti-patterns

- Hypotheses that restate the method ("using X will work").
- Thresholds chosen after seeing results, or a metric swapped mid-way.
- Baselines taken from another paper's table but run under different conditions.
- Closest-work entries without verified keys.
- Open questions hidden as assumptions. If a choice changes the hypothesis, metric, dataset, target
  venue, budget or an ethical judgement, it must be asked, not assumed.
