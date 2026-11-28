---
name: rebuttal-planning
description: >-
  Plan and write a rebuttal after real peer reviews arrive: diagnose what drives each score,
  colour-code every comment (score-driving, addressable, minor, positive), consolidate shared
  concerns, arm the positive reviewer, then answer each concern with acknowledge, respond, action.
  Existing evidence first, new ledger-backed experiments second, scoped promises last; never invent
  results, citations or commitments. Use when the user has reviewer comments; for pre-submission
  self-review use adversarial-self-review.
  收到真实审稿意见后规划并撰写 rebuttal：先判断每位审稿人打分的真正原因，给每条意见分级（决定分数的、可解决的、次要的、正面的），合并多位审稿人的共同关切，为持正面意见的审稿人提供可引用的论据，再按“认可、回应、改动”逐条作答。优先引用论文已有证据，其次是账本支撑的新实验，最后才是有范围的承诺；绝不编造结果、引用或承诺。用于你已收到审稿意见时；投稿前自审请用 adversarial-self-review。
license: Apache-2.0 (ported from EvoSkills; see LICENSE.txt)
metadata:
  orange:
    stage: reviewing
    min-version: "0.1.0"
    version: "1"
    source: "EvoSkills@85ad685d1df5ed1d7fe641564d04bb8a3dec8f28"
    upstream-path: skills/paper-rebuttal
---

# Rebuttal planning

> Ported from EvoSkills `skills/paper-rebuttal` (SKILL.md and `references/rebuttal-tactics.md`),
> https://github.com/EvoScientist/EvoSkills at commit `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28`,
> Copyright 2026 EvoScientist, licensed under the Apache License 2.0 (`LICENSE.txt` in this folder).
> Modified for Orange: Orange's evidence rules (ledger numbers, verified citations) were added,
> commitments and concessions became user decisions, and wording about odds of acceptance was
> removed. Full change list: `third_party/EvoSkills/CHANGES.md`.

A systematic way to respond to peer reviews. The goal is not to defend every point but to resolve
the concerns that actually drive the decision.

## Orange rules (they override anything below)

1. **Work from the actual reviews.** Quote reviewer text exactly; never paraphrase a comment into a
   stronger or weaker claim, and never attribute a statement to the wrong reviewer.
2. **Numbers come from the ledger.** Any result in the rebuttal — old or new — is a ledger value with
   its run id. A new experiment is run through `experiment-stages` (or a scoped MVE) before it is
   reported; never estimate, extrapolate or round a result to make a point. The ledger and the full
   experiment pipeline arrive with M1b: if this workspace has no ledger, tell the user so, quote only
   numbers that already appear in the submitted paper (with their location), and report no new result
   number — mark the place `[result pending: no ledger]` instead.
3. **Citations are verified library entries** (same gate as `paper-drafting`); a work a reviewer
   names is looked up and verified before it is discussed.
4. **Commitments are the user's.** Conceding a point, narrowing a claim, promising an experiment or a
   code release, and anything that changes what the paper asserts is decided by the user. Draft the
   options; ask (in a background job: an inbox question).
5. **No odds talk.** Do not estimate the probability of acceptance or describe scores as odds. Score
   diagnosis is about which concerns drive which decision.
6. **Respect the venue's rules**: length or word limits, whether new results or links are allowed in
   the response, anonymity.

## Step 1: Diagnose the reviews

Before writing a word, answer for each reviewer: **why did they give this exact score?** Not what they
wrote — what drove the score.

### Score diagnosis

Typical situations on a 1–10 conference scale (map other scales accordingly):

| Score range | Typical situation | Strategy |
|---|---|---|
| 7+ | already your champion | give them arguments for the discussion phase |
| 5–6 | on the fence; 1–2 concerns hold them back | identify and resolve those concerns |
| 3–4 | fundamental objection | decide whether it is addressable; if not, focus elsewhere |
| 1–2 | strong rejection | find the one or two objections that drive the score, not every point raised |

### Colour-code every comment

| Colour | Meaning | Action | Share of the response |
|---|---|---|---|
| **Red** | score-driving concern | answer first, with maximum evidence | ~60 % |
| **Orange** | addressable concern | concrete data or a revision | ~30 % |
| **Gray** | minor or cosmetic | acknowledge briefly, confirm the fix | ~10 % |
| **Green** | praise | keep as material for your champion | — |

### Which concerns are red

Mark a concern red only if both hold:

1. **You can name the decision it drives** — "without this, R3 stays at 3" or "the AC's cited concern
   stays open". Any one of these is enough: the meta-review or AC comment names it as unresolved (only
   when such a comment is actually in the input); it is the core objection of a reviewer recommending
   rejection; a fence-sitter ties it to their reservation; two or more reviewers raise the same
   fundamental issue independently; if true, it would change the paper's main conclusion.
2. **It is still unresolved.** A concern the paper already answers is not score-driving however
   fundamental it sounds: point to the evidence and mark it orange.

Common over-flagging (make these orange or gray): a rejecting reviewer's secondary asks; "it would be
stronger if…" suggestions; points that merely touch the method; minor clarifications. Red means the
concern decides the outcome, not that you can win it: when a red objection cannot be answered, propose
conceding it plainly and narrowing the claim (rule 4). There is no quota; if long reviews leave most
comments red, rerun the test — you are probably flagging by score rather than by decision.

### The invisible question

Behind each comment is an unspoken question. "The baselines are outdated" asks "is this method
competitive with current approaches?" Answer the invisible question, not only the surface request.

## Step 2: Plan the response

| Category | Strategy |
|---|---|
| Misunderstanding | clarify with a specific reference to the paper; restate the key point |
| Missing experiment | first check whether the paper or appendix already answers it — cite the exact location and restate the result; otherwise run it and show the ledger result; if it cannot be run, say so and narrow the claim; a scoped promise is the last resort |
| Missing baseline | point to the comparison if it exists; otherwise add it, or explain precisely why it does not apply |
| Writing clarity | acknowledge and give the revised text |
| Fundamental concern | technical argument **and** additional evidence |
| Minor issue | thank the reviewer and confirm the fix |

- **Common themes**: when several reviewers raise the same concern it is almost certainly a real
  weakness; answer it once in a "common response" section.
- **Actionable vs subjective**: "missing comparison with method X" can be done; "novelty is limited" is
  harder but can be reframed with evidence.
- **Champion strategy**: the real audience is the positive reviewer, who argues for the paper in the
  discussion, often quoting you. Make key arguments copy-pasteable; point out where reviewers agree;
  note contradictions between reviewers factually; lead with strengths before weaknesses.

Detailed rules: `references/rebuttal-tactics.md`.

## Step 3: Write the rebuttal

Structure:

1. **Opening**: one line thanking the reviewers.
2. **Common concerns**: issues raised by several reviewers first.
3. **Per-reviewer responses**: the remaining concerns in priority order (red → orange → gray), not in
   the order the reviewer wrote them.

Per concern:

1. **Acknowledge** — one sentence showing you understood the concern;
2. **Respond** — the answer: evidence with its location or ledger run id, clarification, new result;
3. **Action** — what changed in the revised paper (section, table, figure).

**Neutral third-party test**: someone who has not read the paper reads only the reviews and the
rebuttal; can they tell whether each concern was addressed? If not, rewrite.

## Counterintuitive principles

1. **Respond even to extreme scores.** A clear outlier reviewer may revise their view in the discussion,
   but only if the rebuttal gives the AC something to work with.
2. **Concede something small to win something big.** Acknowledging a minor weakness makes the defence
   of the major points more credible (the concession itself is the user's call, rule 4).
3. **Existing evidence first, new experiments second, promises last.** The AC can verify quoted
   evidence in the PDF they already have; a small new experiment with its result inline beats any
   argument; a promise without results is the weakest move — keep it rare and concrete (what will be
   run, on which data, by when). A rebuttal stacked with "we will add…" reads as an admission that the
   paper is incomplete.
4. **The best rebuttal is written before submission**: the prebuttal drafts from
   `adversarial-self-review` are the starting point.
5. **Do not defend every point equally**: spend the words according to the colour coding.

## Common concerns

In every row, rule 3 of the principles applies first: if the paper already answers the concern, point
to that evidence before adding anything.

| Concern | Strategy |
|---|---|
| "Limited novelty" | state the specific insight; show what prior work cannot do; narrow and sharpen the claim |
| "Marginal improvement" | other advantages (speed, generality, simplicity) — with ledger evidence; harder test cases |
| "Missing ablations" | point to them, or give the ablation table inline from the ledger |
| "Missing baselines" | point to the comparison, add it, or explain precisely why it does not apply |
| "Not reproducible" | add implementation details; a code-release commitment with a date only if the user approves |
| "Limited evaluation" | more datasets or metrics; if infeasible, explain the constraint honestly |
| "No limitation discussed" | add a limitations section in the revision |
| "Overclaimed results" | weaken the specific claims to match the evidence; show the revised wording |
| "Unfair comparison" | standard protocols; commonly reported baselines under the same budget |
| "Engineering, not research" | name the scientific insight behind the design and why the choice is non-obvious |
| "Metrics do not match claims" | align each claim with a metric; add the missing metric if feasible |
| "Related work incomplete" | add the missing verified references and explain the relationship |

## Handoff from self-review

| Artifact from `adversarial-self-review` | Use in the rebuttal |
|---|---|
| reject-first summary | the attacks you anticipated |
| claim-evidence audit | quickly check whether an "unsupported claim" concern is valid |
| prebuttal drafts | starting text for common criticisms |
| trust scorecard | weaknesses you may propose to concede |

## References

| Topic | File |
|---|---|
| 18 tactical rules, word budget, revision diff | `references/rebuttal-tactics.md` |
| Chinese notes (中文说明) | `references/zh-CN.md` |
