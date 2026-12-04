---
name: claim-appraisal
description: >-
  Appraise the claims and the evidence behind a research point or a paper: fix the question and the
  unit, extract the evidence before judging, check design and analysis for selection, confounding,
  leakage, multiplicity and dependence, name biases and logical fallacies, separate what was shown
  from what is asserted, and write a proportionate, traceable critique with remedies. Use when
  verifying a research point's hypothesis, closest work or validation plan, or when the user asks
  whether a result supports a claim. Thinking guidance only: it never changes scores or status.
  评估研究点或论文中的论断及其证据：先明确问题和独立单元，判断之前先提取证据，检查设计与分析中的选择偏差、混杂、数据泄漏、多重比较和样本相关性，指出偏差和逻辑谬误，区分已经证明的和只是断言的，写出有分寸、可追溯并附改进建议的评审意见。用于验证研究点的假设、最接近的工作或验证计划，或用户询问某个结果能否支持某个论断时。只提供思考方法，不改变评分或状态。
license: MIT (ported from K-Dense Scientific Agent Skills; see LICENSE.txt)
metadata:
  orange:
    stage: verify
    min-version: "0.1.0"
    version: "1"
    source: "scientific-agent-skills@4c84072e38c381581b8217a314211d24cc20a4d3"
    upstream-path: skills/scientific-critical-thinking
---

# Claim appraisal

> Ported from K-Dense Scientific Agent Skills `skills/scientific-critical-thinking` (SKILL.md and four
> files of `references/`), https://github.com/K-Dense-AI/scientific-agent-skills at commit
> `4c84072e38c381581b8217a314211d24cc20a4d3`, Copyright (c) 2025 K-Dense Inc., licensed under the
> MIT License (`LICENSE.txt` in this folder). Modified for Orange: the appraisal workflow was
> rewritten for CS, AI and computational engineering; the clinical risk-of-bias section, the optional
> figure generation and the request to add a citation were removed; the Orange rules were added. Full
> change list: `third_party/scientific-agent-skills/CHANGES.md`.

A systematic check of whether the evidence supports the claim — for a research point's hypothesis
and closest work during verification, for a paper the user is reading, or for the user's own draft
argument. The output is a critique the user and Orange's verification can act on.

## Orange rules (they override anything below)

1. **Appraise what you actually have.** The point card, works returned in this session by
   `search_literature`, `get_work` and `verify_reference`, and the user's own papers and notes through
   `search_knowledge`. Point to the location of what you critique (section, table, figure, the card's
   field). Never attribute a method, result or limitation to a paper you have not retrieved.
2. **No invented numbers.** Do not state p-values, effect sizes, sample sizes, error bars or baseline
   scores unless the source gives them. Arithmetic on numbers the source gives (a relative
   improvement, a missing denominator) is labelled as your calculation.
3. **A critique informs, it does not decide.** This skill never changes a point's scores, status or
   evidence type. Orange's judge panel and verification record those; your critique can be the
   reason the user asks for a re-check or edits the card.
4. **Ask when a missing detail decides the verdict.** If the critique turns on something the source
   does not report (the split, the number of seeds, whether the test set was touched), say what is
   missing and, when the user must decide, ask one question with options. Do not assume the worst or
   the best.
5. **Thinking guidance only.** This skill runs no code, installs nothing, generates no figures and
   writes no files.
6. **Language.** Answer in the user's language; Chinese notes are in `references/zh-CN.md`.

## When to use this skill

- Verifying a research point: does the hypothesis follow from the cited gap; does the closest work
  really leave that gap; is the validation plan able to refute the hypothesis?
- Reading a paper the user found: what does the evidence support, and what is only asserted?
- Checking the user's own argument or result description before it goes into a draft.

It is not a formal peer review (see the self-check of the writing pipeline, skill
`adversarial-self-review`) and not a novelty check (skill `novelty-check`).

## Appraisal workflow

1. **Fix the question and the unit.** Record the task, data and split, the method and its baseline,
   the metric, the setting (scale, hardware, domain) and the time of the claim. Distinguish
   descriptive, predictive and causal claims ("X is faster", "X generalises", "X causes the gain").
   Identify the independent unit: a run with its seed, a dataset, a benchmark task, a user — not every
   test example or every repeated measurement.
2. **Extract evidence before judging.** Locate the reported numbers, their uncertainty (seeds,
   intervals), denominators, the evaluation protocol, the tuning procedure, and supplementary
   material. Keep "not reported" separate from "not done".
3. **Assess design and analysis.** Check selection (cherry-picked benchmarks or seeds), confounding
   (more compute, more data or more tuning for the new method than for the baseline), leakage (test
   data seen in pre-training, tuning on the test set), multiplicity (many variants, one reported),
   dependence (examples from the same source split across train and test), and model assumptions. A
   good fit or a converged optimiser does not establish a uniquely identified parameter or a causal
   effect.
4. **Look across sources.** Independent replication, overlapping benchmarks, missing negative results,
   and whether the setting of the evidence matches the setting of the claim.
5. **Write a traceable critique.** For each concern give the location, the observation, the
   consequence for the claim, how certain you are, and a feasible remedy (an ablation, a stronger
   baseline, more seeds, a held-out benchmark). Separate supported conclusions from assumptions and
   from recommendations.

## Core capabilities

1. **Methodology critique** — design, controls, confounding, and whether the method can answer the
   question asked.
2. **Bias detection** — selection, measurement, publication and cognitive biases
   (`references/common-biases.md`).
3. **Statistical evaluation** — power, multiplicity, p-value misuse, effect sizes, uncertainty across
   seeds (`references/statistical-pitfalls.md`).
4. **Evidence quality** — replication, strength of inference, match between evidence and claim.
5. **Logical fallacies** — the fallacies that recur in scientific argument
   (`references/logical-fallacies.md`).
6. **Design guidance** — how to strengthen a validation plan before anything is run
   (`references/experimental-design.md`).
7. **Claim evaluation** — separating what was shown from what is being asserted.

## Application guidelines

### General approach

1. **Be constructive.** Identify strengths as well as weaknesses; suggest improvements rather than
   only criticising; distinguish fatal flaws from minor limitations; all research has limitations.
2. **Be specific.** Point to specific places ("Table 2 shows…", "the method section says…"), quote the
   problematic statement, and name the principle or standard at stake.
3. **Be proportionate.** Match severity to importance; say whether an issue affects the primary
   conclusion; acknowledge uncertainty in your own assessment.
4. **Apply consistent standards.** The same criteria for every source; no stricter standard for
   findings you dislike; judge the method, not the result.
5. **Consider context.** Practical constraints, field norms for effect sizes and evaluation,
   exploratory versus confirmatory work, available resources.

### When providing critique

Structure the feedback as:

1. **Summary** — what was evaluated.
2. **Strengths** — what was done well.
3. **Concerns by severity** — critical (threaten the main conclusion), important (affect
   interpretation), minor (worth noting).
4. **Specific recommendations** — actionable improvements; for a research point, what the validation
   plan should add.
5. **Overall assessment** — what can be concluded, and how firmly.

Use precise terminology: name the bias, fallacy or methodological issue.

### When uncertain

- Acknowledge it: "This could be X or Y; what would resolve it is Z."
- Ask a clarifying question when the answer changes the verdict (Orange rule 4).
- Give conditional assessments: "If the test set was untouched, then…; if not, then…".

## Reference materials

- `references/common-biases.md` — cognitive, experimental, methodological and analysis biases, with
  detection and mitigation.
- `references/statistical-pitfalls.md` — p-value misreadings, multiple comparisons, sample size,
  effect sizes, correlation and causation, regression and meta-analysis pitfalls.
- `references/logical-fallacies.md` — fallacies of causation, generalisation, authority, relevance,
  structure and statistical reasoning, with examples.
- `references/experimental-design.md` — a design checklist from the question and hypotheses to
  controls, measurement, analysis planning and validity threats.

Their examples are teaching examples, some from clinical research; carry the principle over to the
point at hand rather than the example. Load a reference only when its detail is needed.

## Remember

**Always distinguish between:**
- data (what was observed) and interpretation (what it means);
- correlation and causation;
- statistical significance and practical importance;
- exploratory and confirmatory findings;
- what is known and what is uncertain;
- evidence against a claim and evidence for the null.
