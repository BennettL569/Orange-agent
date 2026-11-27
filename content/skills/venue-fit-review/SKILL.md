---
name: venue-fit-review
description: >-
  Compare a research point with a venue or tier profile and report a verdict (meets / borderline /
  below / out of scope) plus a concrete list of what is still missing. Never states acceptance
  probabilities. Use when assessing target journals or conferences for a point.
  将研究点与期刊、会议或等级画像对照，给出结论（达标 / 边缘 / 未达标 / 不在范围）和具体的“还缺什么”清单；绝不输出录用概率。用于评估研究点的目标期刊或会议。
metadata:
  orange:
    stage: venue
    min-version: "0.1.0"
    version: "1"
---

# Venue fit review

The question is not "will this be accepted" — nobody can know that — but "what does this point lack
for this target, and is it in scope at all". The answer is a verdict level and a gap list that the
user can act on.

## Inputs

- The point card (hypothesis, claimed delta, scores with evidence, validation status).
- The venue or tier profile: scope summary and link, typical topics, article types and length
  limits, review criteria and weights, evidence expectations, language, AI-use policy, warnings.
- Tier profiles written by Orange are empirical summaries, **not official standards**; say so when
  you rely on one.

## Steps

1. **Scope.** Compare the point's problem and method with the profile's scope summary and recent
   topics. Decide `in scope`, `adjacent` or `out of scope`, and quote the scope text you relied on.
   Out of scope ends the review with verdict `out_of_scope` and a suggestion of what kind of venue
   would fit.
2. **Bar.** Compare novelty (N), significance (S) and, after verification, evidence strength (E)
   with what the profile expects. Use the point's recorded scores and their evidence; do not
   rescore silently. Note any criterion the profile weighs heavily (for example reproducibility or
   real-world validation).
3. **Simulated review.** Go through the profile's review criteria one by one and write the strongest
   objection a careful reviewer would raise, with the evidence that would answer it.
4. **Feasibility of submission.** Article type, page or word limits, required artefacts (code, data
   statements), language, template, AI-use policy, ethics requirements. Flag hard blockers.
5. **Verdict.** Choose one level:
   - `meets` — in scope, the bar is met on current evidence, no hard blockers;
   - `borderline` — in scope, the bar is met only partly or depends on evidence still to be produced;
   - `below` — in scope, but clear gaps remain on the main criteria;
   - `out_of_scope` — the topic does not belong there.
6. **Gaps.** List what is missing to reach the target, most important first. Each gap is an action
   with an observable outcome ("add a 3-seed ablation of component X", "compare with method Y on
   benchmark Z"), not a feeling ("needs more novelty").
7. **Confidence.** `low`, `medium` or `high`, with the reason. Use `low` for profiles without
   public review data (many non-CS venues and Chinese-language journals) and say that the estimate
   is uncalibrated.

## Output

```
target: <profile id> (<profile version>)
scope: in scope | adjacent | out of scope — "<quoted scope text>"
verdict: meets | borderline | below | out_of_scope
gaps:
  1. <action> — <criterion it addresses>
  2. ...
review notes: <criterion>: <strongest objection> / <evidence that would answer it>
blockers: <format or policy problems, or "none">
confidence: low | medium | high — <reason>
```

## Rules

- Never output or imply an acceptance probability, percentage or odds.
- Compare levels only within the same rating system (for example two CCF classes), never across systems.
- Do not invent profile facts (acceptance rates, APCs, review times). If the profile lacks a field,
  write "not in profile".
- Disagreement between judges is reported, not averaged away.
