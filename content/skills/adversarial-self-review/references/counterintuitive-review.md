# Counterintuitive review protocol

> Adapted from EvoSkills `skills/paper-review/references/counterintuitive-review.md`
> (https://github.com/EvoScientist/EvoSkills, commit `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28`,
> Copyright 2026 EvoScientist, Apache License 2.0 — see `../LICENSE.txt`). Modified for Orange: the
> claim audit uses the ledger and the claims list; domain thresholds are labelled as upstream rules of
> thumb; "no-submit" becomes a recommendation the user decides on.

Run this protocol after the draft is complete and before the final polishing pass.

## Phase 1: Reject-first summary

Write this first, in a reviewer's voice, before any positive comment:

```
This paper should be rejected because:
1) ...
2) ...
3) ...
```

It surfaces the high-risk weaknesses quickly.

## Phase 2: Novelty stress test

Ask of the core idea: "Could a capable PhD student in this sub-field derive it in one afternoon after
reading the top related papers?" If the answer is "likely yes", recommend one of:

1. narrowing the claim;
2. emphasising the non-obvious mechanism or a theoretical justification;
3. reframing the contribution around robustness, efficiency or setting realism instead of novelty
   rhetoric.

Before / after example of a sharpened claim (illustrative wording, not a real result):

- before: "We propose a novel attention mechanism that achieves superior performance."
- after: "We show that decomposing 3D attention along axes reduces memory from O(N³) to O(N) while
  keeping reconstruction quality within the margin reported in Table 2."

## Phase 3: Claim-evidence audit

| Claim id | Claim sentence | Evidence (table / figure / section / ledger id) | Verdict |
|---|---|---|---|
| C1 | | | supported / weak / unsupported |

- `unsupported` → the claim must be deleted or rewritten (a major finding);
- `weak` → weaken the wording and add a qualifier (a minor or major finding, depending on where the
  claim appears).

Cross-check with the paper's claims list (claims-grounding contract): a quantitative claim missing
from that list is itself a finding.

## Phase 4: Trust scorecard

Score each item 0–2: fairness of the baseline comparison; reproducibility details; honest
limitations; transparency about failure cases; statistical soundness. A total below 7 / 10 means the
paper is not ready even if the headline numbers look strong — report it as a major finding.

## Phase 5: Kill-switch conditions

Recommend **not submitting yet** (the user decides) if any of these holds:

1. more than 20 % of the claims in abstract and introduction are unsupported;
2. an obvious recent baseline is missing without explanation;
3. the core contribution has no direct ablation;
4. the main gain appears only on easy subsets.

Upstream also lists domain rules of thumb for gains too small to matter; they are heuristics from the
upstream authors, not venue standards, and must be checked against the target venue's norms:

| Domain | Upstream rule of thumb |
|---|---|
| Vision | headline metric gain below roughly 0.1 dB PSNR / 0.3 % mAP on the standard split, with no visible qualitative improvement |
| NLP | accuracy / F1 gain below roughly 0.5 % without a significance test, or a core baseline missing |
| Systems | throughput gain below roughly 5 % with added complexity, and no latency or memory comparison |

## Phase 6: Prebuttal

Draft one-line answers to the likely attacks before submission: "novelty limited", "missing
baseline", "not robust", "unclear motivation". Writing them early often shows that an attack is valid
and should be fixed in the paper; if the attack comes anyway, the answer is ready for
`rebuttal-planning`.
