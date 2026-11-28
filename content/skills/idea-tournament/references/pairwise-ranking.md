# Pairwise ranking of track champions

> Adapted from EvoSkills `skills/research-ideation/references/elo-ranking-guide.md`
> (https://github.com/EvoScientist/EvoSkills, commit `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28`,
> Copyright 2026 EvoScientist, Apache License 2.0 — see `../LICENSE.txt`). Modified for Orange: the
> 1–10 rubric was replaced by Orange's 0–5 dimension anchors; the result is an ordering aid only.

Orange M1 does not rank research points with Elo (plan §5.3.1: M1 ranks by hard gates + weighted
score + user pins; Elo ranking is an M2 feature). This file describes how the `idea-tournament` skill
orders its three-champion shortlist. The rating never leaves the shortlist.

## The Elo update

Each champion starts at 1500. After each match:

```
expected score   E_A = 1 / (1 + 10^((R_B - R_A) / 400))
rating update    R_A' = R_A + K × (S_A - E_A)
```

- `R_A`, `R_B`: current ratings of champions A and B;
- `K = 32`: the largest move a single match can cause;
- `S_A`: 1 for a win, 0.5 for a draw, 0 for a loss (and `S_B = 1 - S_A`).

With three champions and one match per pair, a champion that wins both matches ends roughly 60 points
above one that loses both; a split result stays close to 1500.

## Judging one match

Judge both ideas on four Orange dimensions using the anchors below (condensed from plan §5.3; Orange's
judge prompts `content/prompts/judge/score_v*.md` carry the full rubric, including V verifiability,
which the tournament leaves out to stay comparable with upstream's four dimensions). Give one sentence of justification and the evidence keys
for every score, then compute each idea's mean. The higher mean wins; equal means are a draw.

| Dim | Orange anchor (0–5) | Key question |
|---|---|---|
| N novelty | 0 refuted by a specific paper · 1 trivial variant · 2 increment on one minor dimension · 3 clear difference on at least one major dimension (problem, method, data, finding) · 4 no close work after ≥ 3 sources and several rephrased queries · 5 opens a new direction | Would a well-read researcher say "I have not seen this before"? |
| S significance | 0 no clear audience · 1 a small engineering detail · 2 a niche cares · 3 a recognised sub-field problem · 4 a core problem of the field, or a large effect · 5 would change common practice | Would the venues the user targets want a paper on this? |
| F feasibility | 0 data or compute unobtainable · 1 needs far more than the budget · 2 barely possible within the budget cap · 3 doable within budget · 4 easily within budget with existing baselines · 5 doable in days | If work started tomorrow, could it produce results within one research cycle? |
| C clarity | 0 only a vague topic · 1 direction clear, no concrete problem · 2 problem clear, method vague · 3 problem, method and data clear · 4 plus metrics and baselines · 5 could be written as an experiment contract now | Could the experiment plan be written right now? |

N scores must come from retrieved evidence (`novelty-check`), not from impression. If an idea already
has a card with recorded scores, reuse them rather than rescoring.

Comparison prompt (one per match):

```
Compare these two research ideas.

Idea A: <full refined idea of one track champion, with grounding keys>
Idea B: <full refined idea of another track champion, with grounding keys>

For each of N, S, F, C: one sentence of justification citing evidence keys, then a 0–5 score per
idea using the Orange anchors. Then report each idea's mean and the winner (or a draw).
```

## Round-robin

The input is the three track champions, one per direction. Matches, in this order:

1. champion 1 vs champion 2
2. champion 1 vs champion 3
3. champion 2 vs champion 3

Update both ratings after every match, in this order, before judging the next one. There are no
further rounds. All three champions are presented; the tournament decides their order and keeps the
per-dimension reasons.

Why only the champions: upstream EvoSkills reports that entering every refined version (up to 27)
cost far more comparisons and tended to fill the top three with variants of one direction. Orange keeps
the three-champion design.

## Worked example (arithmetic only)

The scores below are invented to show the arithmetic; they describe no real ideas.

Match 1, A vs B, both at 1500: A wins on mean score.

- `E_A = 1 / (1 + 10^((1500 - 1500) / 400)) = 0.5`
- `R_A' = 1500 + 32 × (1 - 0.5) = 1516`, `R_B' = 1500 + 32 × (0 - 0.5) = 1484`

Suppose A then also beats C, and B beats C:

| Match | Result | Ratings after the match |
|---|---|---|
| A vs B | A wins (E_A = 0.500) | A 1516.0, B 1484.0, C 1500.0 |
| A vs C | A wins (E_A = 0.523) | A 1531.3, B 1484.0, C 1484.7 |
| B vs C | B wins (E_B = 0.499) | A 1531.3, B 1500.0, C 1468.7 |

Final order: A (1531), B (1500), C (1469).

## Edge cases

- **Draw** (equal means): `S = 0.5` for both; each rating moves by `K × (0.5 - E)`.
- **Equal final ratings**: order by mean score across the champion's two matches, then by track
  order.
- **Cycle** (A beats B, B beats C, C beats A): all three end within a few points of 1500 and those
  points come only from the match order. Ignore the ratings, order by mean score (then track order),
  and tell the user the options are co-equal.
- **Missing evidence** for a dimension: score it conservatively, mark it "unchecked", and say so in the
  table; do not guess a higher score to break a tie.
