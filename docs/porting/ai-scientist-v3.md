# Porting note — Sakana AI-Scientist-v3 contract schemas

| | |
|---|---|
| Source | The Agentic Scientist (AI-Scientist-v3), https://github.com/SakanaAI/AI-Scientist-v3 |
| Upstream commit | `f8ae47d324edcb6c0d430552f1c7729748c0d411` (2026-11-20), retrieved 2026-11-27 |
| License | Apache-2.0, verified from the repository's `LICENSE` file ("Copyright 2026 Sakana AI") and `CITATION.cff`; no NOTICE file. (AI-Scientist v1 / v2 are separate repositories under a RAIL-style license: ideas only.) |
| Plan | D1′ row "契约 schema" → direct port of schemas, M1a; appendix: "只取 schema，不拷其余代码" |
| Method | direct port of contracts: `claims_grounding` verbatim; `idea_bundle`, `target_rubrics`, `evaluation_evidence`, `paper_review`, venue YAML restated from upstream Python / prompts as JSON Schema (draft-07). No upstream code copied. |
| Records | `third_party/AI-Scientist-v3/` — `LICENSE`, `UPSTREAM.md` (files + sha256), `CHANGES.md` |
| Files | `schemas/third_party/ai-scientist-v3/*.schema.json`, `examples/` |
| Tests | `packages/orange-core/tests/porting/test_ai_scientist_v3_schemas.py` |

## What was taken

| Contract | Upstream artifact | Upstream definition | Orange file |
|---|---|---|---|
| idea bundle | `idea_bundle.json` | `src/orchestrator/idea_bundle.py`, `src/prompts/idea.md` | `idea_bundle.schema.json` |
| target rubrics | `target_rubrics.json` | `src/orchestrator/idea_bundle.py` | `target_rubrics.schema.json` |
| evaluation evidence | `evaluation_evidence.json` | `src/investigation/evaluation_evidence.py`, `docs/evaluation_evidence.md` | `evaluation_evidence.schema.json` |
| claims grounding | `claims_grounding.json` | `src/agents/skills/write-paper/templates/claims_grounding.schema.json` | `claims_grounding.schema.json` (verbatim) |
| paper review | `paper_review.json` | `src/orchestrator/paper_review.py`, `src/agents/skills/review-paper/SKILL.md` | `paper_review.schema.json` |
| venue | `configs/venue/<name>.yaml` | `src/orchestrator/paper_venues.py` | `venue.schema.json` |

Rules that JSON Schema cannot express (unique ids / seeds, finite numbers, file limits, cross-file
equality, file existence) are listed in each schema's `$comment`; if Orange adopts a contract, Orange
code must enforce them.

## What was not taken, and why

- Upstream code (orchestrator, validators, normalizers, prompts, run inspector) — plan: schemas only.
- `rubric_status.json`, `references_provenance.json`, `figure_manifest.schema.json`, final manifest
  schema 3 — not named in the plan's list; candidates when Orange's experiment and writing pipelines
  (M1b) need them.
- Evaluation sealing and multi-level reference retrieval — behaviour, not schemas; later reference
  rebuild.
- Venue briefs and LaTeX templates referenced by the venue YAMLs — only the YAML structure was taken.

## Mapping: Orange ↔ AI-Scientist-v3 contracts

No mapping code exists yet; this section is the specification for it. Orange types:
`ResearchPoint` (`packages/orange-core/src/orange_core/points/model.py`), `WorkRef` / `VenueVerdict`
(`orange_core/shared_types.py`) and `VenueProfile` (`orange_core/venues/schema.py`).

General differences that every mapping must respect:

- **Orange cites only verified works.** Upstream `claims_grounding.citation_keys` need only exist in
  `references.bib`; Orange requires `WorkRef.verified` / a verified library entry.
- **Orange never invents numbers.** Upstream fills defaults (e.g. `idea_<cycle>`); an Orange exporter
  must not fill a scientific field it does not have — it reports the gap or asks the user.
- **Orange never emits acceptance probabilities.** The review `score` (1–10) is a reviewer rating only.

### ResearchPoint → `idea_bundle.json`

| `idea_bundle` field | Orange source | Notes |
|---|---|---|
| `idea_id` | `ResearchPoint.id` (+ `slug`) | normalize to `^[a-z0-9]+(_[a-z0-9]+)*$`: lower-case, `-` → `_` (e.g. `P0007` + `graph-pruning` → `p0007_graph_pruning`) |
| `title` | `title` | same meaning |
| `hypothesis` | `hypothesis` | Orange's is stricter (falsifiable: setting, change, metric, baseline, threshold) |
| `implementation_plan` | `method`, `validation.mve_plan` | **gap**: Orange has free text, upstream an ordered list of steps; splitting needs the user or an agent step with review — never invented |
| `target_rubrics` | see next table | |
| `notes_for_agent` | `risks`, `resources` (datasets, compute, `est_cost_cny`), `ethics_block`, `closest_work` keys | free text in upstream |
| — (not representable) | `problem`, `motivation`, `claimed_delta`, `closest_work` difference tables, `scores` (N S F V C E with evidence and judges), `rigor`, `venue_fit`, `evidence_type`, `reasoning_reviews`, `refuted_by`, `conclusion`, lifecycle and provenance | Orange-only; keep them in Orange, export only by reference (point id) |

### ResearchPoint.validation → `target_rubrics.json`

| Rubric | Orange source | Notes |
|---|---|---|
| `type: "metric"` | `validation.success_threshold` | one rubric per pre-registered threshold; `description` is the threshold text; `id` a stable snake_case slug |
| `type: "implementation"` | `method`, `claimed_delta` | "the program implements X"; at least one is required by the upstream contract |
| `verification: source_contains` | — | upstream harness mode only; Orange has no static source checks |
| — | `validation.kill_criteria` | **Orange-only** stop-loss rule: upstream rubrics are pass conditions only; it is `stop` in the experiment plan (`contract.yaml`), do not encode it as a rubric |
| — | `rigor` (`preregistered_metric`, `fair_baseline`, `no_leakage`, `sealed_evaluator`, `no_post_hoc_metric_swap`) | process checks, not per-idea rubrics |

`contract.yaml` exists now: it is the locked experiment plan of a point (`orange_core.plans`, user guide 8.4). Its metrics,
baselines, datasets, seeds and ablations are lists. `success` and `stop` are one free text each, not lists shaped like
`target_rubrics`, as this note once recommended. Orange never evaluates them: the user gives the verdict, and no runner
reads the file. An export as `target_rubrics.json` would therefore need the user to split the success text into
rubrics. Nothing exports one today.

### Evidence ledger / E score ↔ `evaluation_evidence.json`

| `evaluation_evidence` field | Orange source (M1b ledger, plan §5.10) | Notes |
|---|---|---|
| `episodes[].seed` | run seed in `run.json` | one episode per seed of the evaluated configuration; seeds unique |
| `episodes[].score` | primary metric value in `results/ledger.jsonl` | written by Orange's analysis code from the sealed evaluator's output |
| `episodes[].correct` | evaluator validity check of the run | **gap**: Orange has exit codes and evaluator checks but no general "correct" field yet |
| `episodes[].duration_seconds` | wall time in `run.json` | measured by the runner, never reported by the experiment code |
| `episodes[].solution` | task output kept by the evaluator | optional |
| `candidate_diagnostics`, `candidate_timeseries` | metrics logged by experiment code (not by the evaluator) | must stay marked **unverified**, as upstream requires; they never support E or rigor items |
| (file metadata) | `ResearchPoint.scores["E"].evidence` (run ids), `rigor.sealed_evaluator` | E = 3 needs ≥ 3 seeds stably above the baseline (plan §5.3): count episodes, do not trust a summary |

Upstream's ownership rule ("the evaluator writes this file; the candidate cannot") is the same as
Orange's ("the evaluator and splits are read-only; only analysis code writes the ledger").

### Paper claims and card evidence ↔ `claims_grounding.json`

| `claims_grounding` field | Orange source | Notes |
|---|---|---|
| `claims[].claim` | a quantitative or comparative sentence of the manuscript | every number in it is an `\ov{}` macro (plan §5.10–§5.11) |
| `claims[].source_ids` | ledger entry ids behind the `\ov{}` values | upstream ids reference `paper_data.json` grounding sources or reference-provenance ids |
| `claims[].citation_keys` | `[@citekey]`s of verified library entries | stricter than upstream (verification required) |
| (card level analogue) | `DimensionScore.evidence` (WorkRef keys, run ids, quotes) | a score with its evidence is a grounded claim; usable for a card-level export |

### Reviews ↔ `paper_review.json`

| `paper_review` field | Orange source | Notes |
|---|---|---|
| whole object | output of the `adversarial-self-review` skill; plan §5.12 review JSON | reviewer never edits the manuscript |
| `status` | — / `ReasoningReview.passed` | `passed` → `pass`, otherwise `revise`. With a reasoning check this flag means the family has no confirmed or unsettled fatal claim. Orange computes it. |
| `summary` | `ReasoningReview.rationale` | |
| `major_comments[]` / `minor_comments[]` | findings with location, evidence, requested change | major comments need evidence (both upstream and Orange) |
| `score.value` / `label` | — | reviewer rating; never converted to a probability. `VenueVerdict` (meets / borderline / below / out_of_scope + gaps) is a different, venue-relative judgement and is not mapped onto the score |

Difference: upstream's `review-paper` skill forbids requesting new experiments (its pipeline cannot run
them at review time); Orange's self-review may request them, marked as needing new runs.

### VenueProfile ↔ venue YAML

| Venue YAML field | `VenueProfile` field | Notes |
|---|---|---|
| `name` | `id` (`venue/<slug>`) | upstream `^[a-z][a-z0-9_]{0,31}$`: use the slug with `-` → `_`; tier profiles (`tier/<slug>`) have no upstream equivalent |
| `brief` (writer brief, Markdown) | — (closest: `scope.summary`, `review_criteria`, `notes`) | **gap**: Orange profiles are assessment-oriented; a writer brief would be a new content file per venue |
| `author_block` | — | **gap**: no author block or double-blind flag in `VenueProfile` (paper metadata belongs to `paper.toml`, M1b) |
| `template_dir` | `template` | Orange stores a template name or URL, upstream a local directory |
| `latex_markers` | — | **gap**: Orange does not detect the venue from a manuscript yet |
| `page_budget.max_body_pages` | `length.pages` | e.g. Orange's `content/kb-venues/venues/iclr.yaml` has `pages: 9`; upstream `configs/venue/iclr.yaml` has `max_body_pages: 9` |
| `page_budget.min_body_pages`, `min_last_body_page_fill_ratio`, `body_columns`, `exclude_references` | `length.notes` (free text) | **gap**: not structured in Orange; add fields when the writing pipeline enforces page budgets (M1b) |
| `checks` | `warnings` (`ProfileWarning.code`) | loose: upstream checks are behavioural validators, Orange warnings are advisories |
| — | `kind`, `venue_type`, `discipline`, `issn`/`eissn`, `publisher`, `systems`, `scope`, `article_types`, `contribution_types`, `languages`, `review_criteria`, `evidence_bar`, `weights`, `acceptance_rate`, `review_cycle`, `apc`, `ai_policy`, `exemplars`, `field_provenance`, `disclaimer`, `default_confidence` | Orange-only (assessment and provenance); no upstream counterpart |
