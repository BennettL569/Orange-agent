---
name: idea-tournament
description: >-
  Generate, refine and compare candidate research ideas: build a challenge-insight tree from
  literature retrieved in this session, let three personas (innovator, pragmatist, critic) develop
  ideas along three directions, refine them, then run a pairwise round-robin between the three
  track champions to order the shortlist shown to the user, with reasons. In Orange M1 the
  comparison is guidance only and never replaces card scores or list ranking (Elo ranking is planned
  for M2). Use when brainstorming or comparing research directions before writing point cards.
  基于本次会话真实检索到的文献构建“挑战—洞见树”，由创新者、务实者、批评者三个角色沿三个方向生成并迭代改进想法，再让三个方向的冠军两两循环比较，确定呈现给用户的顺序和理由。在 Orange M1 中这只是指导，不替代研究点评分和列表排序（Elo 排名计划在 M2）。用于写研究点卡片之前发散和比较研究方向。
license: Apache-2.0 (ported from EvoSkills; see LICENSE.txt)
metadata:
  orange:
    stage: explore
    min-version: "0.1.0"
    version: "1"
    source: "EvoSkills@85ad685d1df5ed1d7fe641564d04bb8a3dec8f28"
    upstream-path: skills/research-ideation
---

# Idea tournament

> Ported from EvoSkills `skills/research-ideation` (SKILL.md and `references/elo-ranking-guide.md`),
> https://github.com/EvoScientist/EvoSkills at commit `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28`,
> Copyright 2026 EvoScientist, licensed under the Apache License 2.0 (`LICENSE.txt` in this folder).
> Modified for Orange: evo-memory, paper-navigator and the proposal step were replaced by Orange's
> memory, literature tools and research-point cards; Orange's evidence rules were added; the Elo
> tournament is kept as guidance only. Full change list: `third_party/EvoSkills/CHANGES.md`.

From a research goal to a small, ordered shortlist of ideas the user can choose from. The output is
a shortlist with reasons, not a ranking of research points: each idea the user keeps becomes a
research-point card (skill `research-point-card`) and goes through Orange's normal scoring and
verification.

## Orange rules (they override anything below)

1. **Cite only what a literature tool returned in this session.** Every paper in the challenge-insight
   tree, every grounding reference and every "closest work" carries a canonical key from a real lookup
   (`doi:…`, `arxiv:…`, `openalex:W…`, `dblp:…`). A paper you remember but cannot find with the tools
   is not used. A web page or blog post is not a citation.
2. **No invented numbers.** Do not state dataset sizes, prior results, speed-ups or costs unless a
   retrieved source or a tool result gives them; write "unknown" instead. Tournament ratings are
   arithmetic on your own pairwise judgements and must be labelled as such.
3. **Ask, don't guess.** The long-term goal, hard constraints (budget, data access, compute, ethics)
   and the target venue tier are the user's decisions. If the direction leaves one of them open and it
   changes which ideas are viable, ask (in a background job: create an inbox question and continue
   only with branches that do not depend on the answer).
4. **The tournament orders a shortlist; it does not score points.** Orange M1 ranks points by hard
   gates + per-target weighted score + user pins (plan §5.3.1); Elo ranking arrives in M2. Never copy a
   tournament rating into a point's scores, never sort the point list by it, and never present it as a
   quality measure or a probability.
5. **Novelty is argued, not asserted.** Before an idea is presented as new, run the `novelty-check`
   procedure for it, or say plainly that novelty is unchecked.

## Workflow

```
Step 0: Load prior knowledge (negative memory, earlier shortlists)
Step 1: Define the goal
Step 2: Literature grounding → challenge-insight tree
Step 3: Generate ideas (3 directions, innovator persona)
Step 4: Refine ideas (3 tracks × 3 iterations × 3 personas)
Step 5: Pairwise round-robin → ordered shortlist with reasons
Step 6: Record what was learned
Step 7: User selects → research-point cards
```

## Step 0: Load prior knowledge

Before generating anything, look at what the workspace already knows:

1. Archived points kept as **negative memory** (rejected, below the bar, or dropped after repeated
   rounds) and their archive reasons.
2. Existing points in the same direction, so the shortlist does not duplicate them.
3. Earlier shortlists or explore reports for this direction, if any.

Use feasible prior directions as candidate seeds in Step 3 (Step 3 still selects exactly three
directions). Prune any idea in Step 4 that matches a failure recorded as fundamental. If nothing is
recorded yet (first cycle), skip this step.

## Step 1: Define the goal

Start from the workspace direction. State a long-term goal with scientific and practical value:
ambitious enough for several papers, concrete enough to guide daily decisions. Ask: "What is the
ultimate form of this research direction? What would the world look like if this problem were fully
solved?" If the direction is too vague to answer, ask the user (rule 3) instead of picking a goal.

## Step 2: Literature grounding

Collect the relevant literature with Orange's literature tools (for example OpenAlex, Crossref,
arXiv, DBLP, OpenReview), using several phrasings per concept and at least the last 12–18 months
explicitly. Upstream aims for 30–50 relevant papers; take what the field actually has and report the
count you found. Do not substitute general knowledge for this step: ideas must be grounded in papers
that were retrieved.

### Challenge-insight tree

From the retrieved papers, build a many-to-many map between technical challenges and the insights or
techniques that address them:

- **Challenges**: what technical problem does each paper solve?
- **Insights**: what technique or key idea does it use?
- **Connections**: which insights address which challenges? Cite each edge with the paper key.

How it drives ideation:

- challenges with few insights → unsolved problems (candidates for Step 3);
- insights not yet applied to a challenge → cross-domain transfer opportunities (candidates for
  Step 4);
- challenges with many insights → well studied; avoid unless you have a fundamentally new angle.

Also write a short literature synthesis as context for generation.

## Step 3: Generate ideas

Pick three fundamentally different research directions from the tree and generate one idea per
direction with the **innovator** persona.

| Persona | Focus |
|---|---|
| **Innovator** | Novelty and creativity: high-risk, high-reward |
| **Pragmatist** | Feasibility: realistic and clearly executable within the project budget |
| **Critic** | Scientific value: advances understanding, rigorous, falsifiable |

Each idea follows one of two methodological paths:

- **Focused contribution**: a single new component with a clean hypothesis;
- **System contribution**: components with a tight causal interaction that yields a new capability.

Idea format:

```
# Research idea: <concise title>

## Core idea
<one paragraph: the proposal and which direction it addresses>

## Validation plan
<datasets, baselines, metrics — each named concretely; "unknown" where not yet decided>

## Grounding
<the paper keys from Step 2 this idea builds on or departs from>
```

## Step 4: Refine ideas

Run three refinement tracks, one per initial idea. Each track uses all three personas:

```
for each track:
  repeat 3 times:
    1. evaluate the current best version (novelty, feasibility, relevance, clarity)
    2. each persona writes a refined version based on the evaluation
    3. pick the best refinement as the seed of the next iteration
  track champion = the refinement picked in the last iteration
```

Five evolution strategies:

1. **Grounding**: strengthen the idea with retrieved literature.
2. **Coherence**: fix logical flaws in the mechanism.
3. **Combination**: combine with a different concept found in the literature.
4. **Simplification**: strip down to a clean, testable hypothesis.
5. **Literature-driven pivot**: abandon the mechanism and propose a new approach from the literature.

If the evaluation says an approach is a dead end, the persona must pivot: refinement is not limited
to patching. Two cohesion checks: too many variables → isolate the most promising one; disconnected
components → state the causal link between them or drop one.

## Step 5: Pairwise round-robin

Order the three track champions by pairwise comparison and present **all three**, ordered, to the
user. The comparison orders the champions and records why; it eliminates none of them (each is a
different direction, and choosing between directions is the user's call).

- Every champion meets the other two once (3 matches).
- In each match, judge both ideas on the Orange pre-verification dimensions that apply to an idea:
  **N** novelty, **S** significance (upstream "relevance"), **F** feasibility, **C** clarity, each on
  Orange's 0–5 anchors, with one sentence of justification and the evidence keys behind it. If an idea
  already has a card with recorded scores, use those scores and their evidence; do not rescore
  silently.
- The idea with the higher mean of the four scores wins the match; equal means are a draw.
- Track a rating per champion with the Elo update (start 1500, K = 32), applying matches in a fixed
  order. Rating arithmetic, tie handling and a worked example: `references/pairwise-ranking.md`.
- Sort by final rating. If two ratings are equal, or each champion won exactly one match (a cycle),
  the ratings carry no information: order by mean score (then track order) and say the options are
  co-equal.

Present the result in three parts:

1. **Comparison table** — rank, title, core mechanism, mean N / S / F / C across the champion's two
   matches, wins, and the tournament rating labelled "tournament rating (ordering aid, not a quality
   score)".
2. **Full refined ideas** — for each champion the Step 3 format, updated with everything Step 4
   changed, plus a refinement summary: what was removed and why, what was added and why, which persona
   drove the most important change, and which risks were mitigated. Do not collapse this into the
   table: the user needs the concrete version to choose.
3. **Selection prompt** — "Which idea should become a research point? (1 / 2 / 3, combine elements,
   modify, or regenerate with different constraints)". In a background job this is an inbox question
   with these options.

## Step 6: Record what was learned

Before the user selects, write a short direction summary into the explore report: the three
directions, their order and reasons, and the ideas that proved unworkable during refinement with a
classification (*fundamental*: the core idea fails; *implementation*: retryable later). Orange stores
memory through its services; do not write memory files directly.

## Step 7: User selects → research-point cards

Turn the selected idea (or the user's combination) into a research-point card with the
`research-point-card` skill: falsifiable hypothesis, closest verified work, claimed delta, validation
plan with an MVE, success and stop-loss rules. The card's scores, not the tournament, determine where
it appears in the point list. Verification then follows Orange's pipeline (quick verify → MVE or
reasoning verification).

## Counterintuitive rules

1. **Problem selection beats solution design**: choosing what to solve matters more than how.
2. **Pursue new failure cases, not increments**: look for settings where existing methods break.
3. **If a well-established solution exists, switch problems**: the remaining room is too small.
4. **Technology is creative combination, not concatenation**: a plain A→B pipeline is not a
   contribution.
5. **Quantity before quality in generation**: in every refinement round all three personas write
   their version before any is evaluated (27 versions across three tracks for three champions).
6. **Feasibility is not optional**: a brilliant but infeasible idea wastes a research cycle.
7. **The comparison finds surprises — the user decides**: take an unexpected order seriously and
   explain it, but the choice stays with the user.

## Handoff

| To | When | What |
|---|---|---|
| `novelty-check` | before an idea is called new | the idea's four dimensions (problem, method, data, finding) |
| `research-point-card` | after the user selects | the refined idea, its grounding keys, the validation plan |
| `venue-fit-review` | when a target venue matters for the choice | the card |

## References

| Topic | File |
|---|---|
| Rating formula, tie rules, worked example | `references/pairwise-ranking.md` |
| Chinese notes (中文说明) | `references/zh-CN.md` |
