# Porting note — EvoSkills research skills

| | |
|---|---|
| Source | EvoSkills, https://github.com/EvoScientist/EvoSkills |
| Upstream commit | `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28` (2026-11-13), retrieved 2026-11-27 |
| License | Apache-2.0, verified from the repository's `LICENSE` file ("Copyright 2026 EvoScientist"); no NOTICE file |
| Plan | D1′ row "研究类 Skill" → direct port of skill content, M1a; Elo ranking is M2 (§5.3.1); §5.8 seeds list |
| Method | direct port (Markdown skill text, adapted) |
| Records | `third_party/EvoSkills/` — `LICENSE`, `UPSTREAM.md` (files + sha256), `CHANGES.md` |
| Tests | `packages/orange-core/tests/porting/test_evoskills_port.py` |

## What was taken

| Upstream skill | Orange skill (`content/skills/…`) | Stage | Main adaptation |
|---|---|---|---|
| `research-ideation` (+ `elo-ranking-guide.md`) | `idea-tournament` | `explore` | 3 personas × 3 directions, refinement, round-robin Elo of the 3 champions — **guidance only**: orders the shortlist, never point scores or list ranking (Elo ranking is M2); Orange 0–5 anchors for N/S/F/C |
| `experiment-pipeline` (+ `attempt-budget-guide.md`) | `experiment-stages` | `experimenting` | 4 stages, budgets 20/12/12/18 and precisely defined gates pre-registered in `contract.yaml`; ledger-only numbers; read-only evaluator; user owns gate / budget changes; full pipeline is M1b, so **held back from the model's catalog until M1b** |
| `paper-writing` | `paper-drafting` | `writing` | citation gate (verified `[@citekey]` only), `\ov{}` ledger numbers, claims grounding (`references/claims_grounding.schema.json`), user-confirmed outline, AI-use disclosure; M1b, so **held back from the model's catalog until M1b** |
| `paper-review` (+ `counterintuitive-review.md`) | `adversarial-self-review` | `reviewing` | 3 passes kept; output in the `paper_review` JSON contract (ported from AI-Scientist-v3, shipped as `references/paper_review.schema.json`); reviewer never edits; warning for other people's manuscripts; plan D11b: source or hidden-text-free PDF, no instructions taken from the manuscript, results labelled 投稿前自查 |
| `paper-rebuttal` (+ `rebuttal-tactics.md`) | `rebuttal-planning` | `reviewing` | ledger-only results, verified citations, concessions / promises are user decisions, no odds talk |

Common to all five: Orange names (no clash with upstream or seed skills), bilingual descriptions
(≤ 1024 characters), `metadata.orange.source: "EvoSkills@<commit>"`, attribution header, a
`LICENSE.txt` in each skill folder (the wheel ships `content/` but not `third_party/`), an "Orange
rules" section that overrides upstream text (verified citations only, no invented numbers, ask instead
of guessing, no acceptance probabilities), and an Orange-authored `references/zh-CN.md`.

**M1a availability.** `idea-tournament`, `adversarial-self-review` and `rebuttal-planning` are offered
to the model now. `experiment-stages` and `paper-drafting` carry `disable-model-invocation: true`: the chat agent's
catalog leaves them out and a person can still open them. Of the pieces they need, `contract.yaml` (the experiment
plan, `orange_core.plans`), `results/ledger.jsonl`, `orange-values.tex` / `\ov{}` and `orange lint-numbers` exist by now.
The RunSpec runner does not: Orange runs no experiments, by the user's decision, so `experiment-stages` stays closed. Every skill that names one of these pieces
also has a "missing infrastructure" rule: tell the user which piece is missing, build no stand-in,
report no result numbers.

**Schema copies.** The orange-core wheel packages `content/` only, so the two AI-Scientist-v3 contracts
the skills use are shipped inside them (`adversarial-self-review/references/paper_review.schema.json`,
`paper-drafting/references/claims_grounding.schema.json`, each with
`references/AI-Scientist-v3-LICENSE.txt`); a test keeps them byte-identical to
`schemas/third_party/ai-scientist-v3/`.

## Shared files touched outside the porting area

- **`content/skills/SHA256SUMS.json` was regenerated** (`uv run python -m orange_core.skills.manifest`)
  because the builtin manifest must list every builtin skill folder (plan §5.8; the loader marks an
  unlisted builtin skill `builtin_unverified`). The four seed-skill hashes are unchanged; the file now
  also lists the five ported skills. The skills-area owner has **not** yet confirmed this change; it
  needs their agreement before merge.
- **Needed in the skills area (not edited here):**
  `packages/orange-core/tests/skills/test_seed_skills.py::test_shipped_integrity_manifest_matches_the_seeds`
  asserts `set(read_builtin_manifest(root) or {}) == set(SEEDS)` and therefore fails with any added
  builtin skill (before the regeneration, the line above it fails instead). The owner should change it to
  `assert set(SEEDS) <= set(read_builtin_manifest(root) or {})`; the manifest entries of the ported
  skills are checked by `packages/orange-core/tests/porting/test_evoskills_port.py`.
- **Needed in the root dev dependencies (not edited here):** `jsonschema>=4.20`, so that CI (which runs
  `uv sync --frozen`) also runs `Draft7Validator.check_schema` and the validator cross-check in the
  porting tests; without it only the built-in fallback validator runs.

## What was not taken, and why

- **Other EvoSkills skills** (`paper-navigator`, `paper-graph`, `research-survey`, `paper-planning`,
  `experiment-craft`, `experiment-iterative-coder`, `evo-memory`, `evomath-tao`, `paper-figures`,
  `academic-slides`, `nano-banana`) — outside the D1′ row; several depend on EvoScientist's sandbox,
  scripts or paid APIs.
- **Scripts** (`paper-review/scripts/five_aspect_review.js` and others) — Orange never runs skill
  scripts automatically (plan §5.17 item 9) and the builtin layer stays script-free.
- **`EXPERT.md`** background-expert mode — EvoScientist-specific.
- **Most reference and asset files** (section templates, LaTeX skeleton, proposal templates, stage
  protocols, trajectory logging) — not needed for M1a; candidates for a later round.
- **evo-memory protocols** (IDE / IVE / ESE) — replaced by Orange's point records, negative memory and
  explore reports; a structured memory design is a later item (EvoScientist AutoSkills → M2).
- **The MCP configs** under `mcp/` — out of scope.

## Follow-ups

- The seed-skill test change and the `jsonschema` dev dependency above.
- When Orange gains a pairwise ranking (M2), revisit `idea-tournament` so the guidance and the code
  agree.
- `contract.yaml`, the ledger and `orange lint-numbers` exist now. Check that the names used in `paper-drafting`,
  `adversarial-self-review` and `rebuttal-planning` match the implementation, then decide about
  `disable-model-invocation: true` of `paper-drafting` (and `HELD_BACK_UNTIL_M1B` in the porting test).
- `experiment-stages` describes `contract.yaml` with gates and attempt budgets, which the experiment plan does not have,
  and needs a runner. It stays closed as long as Orange runs no experiments. Its text was not changed: each skill's
  checksum is part of the builtin manifest.
