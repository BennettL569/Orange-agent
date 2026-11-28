# Changes made by Orange to material from SakanaAI/AI-Scientist-v3

Upstream commit: `f8ae47d324edcb6c0d430552f1c7729748c0d411` (see `UPSTREAM.md`). License: Apache-2.0.
This file is the "prominent notice of changes" required by Apache-2.0 §4(b).

## 2026-11-27 — initial port (contracts only)

Location of the ported material: `schemas/third_party/ai-scientist-v3/`.

### Copied verbatim (no modification)

- `claims_grounding.schema.json` (from `src/agents/skills/write-paper/templates/`).
- `examples/idea_bundle.circpack.json`, `examples/target_rubrics.circpack.json`
  (from `examples/circpack/idea_example.json`, `rubrics_example.json`; renamed only).
- `examples/venue.iclr.yaml`, `examples/venue.alife.yaml` (from `configs/venue/`; renamed only).
- `LICENSE`.

### New files derived from upstream code / docs (modified works)

Upstream defines these contracts in Python validators, Pydantic models and prompt text rather than
as JSON Schema files. Orange restated them as JSON Schema (draft-07):

- `idea_bundle.schema.json` — from `normalize_idea_bundle()` plus the prompt contract in
  `src/prompts/idea.md`. Changes in meaning: the schema describes the **normalized** form and
  requires all six keys (the upstream normalizer would fill a missing `idea_id` / `notes_for_agent`);
  the prompt rule "at least one `metric` and one `implementation` rubric" is enforced with `contains`
  (upstream checks it only in prompts, not in the normalizer).
- `target_rubrics.schema.json` — from `normalize_target_rubrics()`. Canonical list form only (the
  `{"target_rubrics": [...]}` wrapper upstream also accepts on input is not described); rubric `id`
  must already be the normalized snake_case slug; `verification` only on `implementation` rubrics
  (as upstream).
- `evaluation_evidence.schema.json` — from `src/investigation/evaluation_evidence.py`. Limits that
  JSON Schema cannot express (finite numbers, unique seeds, nesting depth 12, 100,000 total
  timeseries rows, 16 MiB, regular file, no duplicate keys, integer-typed JSON for `seed`/`step`) are
  listed in the schema's `$comment` and are **not** checked by the schema.
- `paper_review.schema.json` — from the `ReviewIssue` / `ReviewScore` / `ReviewPayload` models and
  `validate_review_payload()`. Cross-field rules `pass ⇒ no major_comments`, `revise ⇒ ≥ 1 major
  comment`, `major comment ⇒ ≥ 1 evidence item` are expressed with `if`/`then`/`allOf`; unique issue
  ids are not expressible. Score `label` examples come from upstream test fixtures and prompts; the
  label set is not closed upstream.
- `venue.schema.json` — from `parse_venue_spec()` / `_parse_page_budget()`. Applies to the decoded
  YAML mapping. File-existence checks for `brief` / `author_block`, regex compilation of
  `latex_markers`, `name == file stem` and `min_body_pages <= max_body_pages` are not expressible.
  `checks` is the closed set upstream implements at this commit (`alife_framing`).
- `examples/evaluation_evidence.example.json` (from `docs/evaluation_evidence.md`),
  `examples/claims_grounding.example.json` (from `src/prompts/paper_standalone.md`),
  `examples/paper_review.example.json` (assembled from fixtures in `tests/paper/test_paper_review.py`).
- Every derived schema gained `$id` (placeholder host `orange.local`), `title`, `description` and a
  `$comment` naming its upstream source.

### Tests

Upstream tests are Python but exercise upstream code that Orange did not port. Their payload cases
were translated into schema tests in
`packages/orange-core/tests/porting/test_ai_scientist_v3_schemas.py` (valid examples pass; the
schema-expressible invalid cases from `test_paper_review.py` and `test_evaluation_evidence.py` fail).

### Deliberately not ported (this round)

- Upstream code of any kind (validators, normalizers, pipeline, run inspector, prompts).
- `rubric_status.json` (attempt-level pass/fail per rubric, `src/orchestrator/rubrics.py`),
  `references_provenance.json` (`src/agents/skills/retrieve-references/templates/provenance.schema.json`),
  `figure_manifest.schema.json`, final-manifest schema 3 / evaluation sealing, and the multi-level
  reference fallback retrieval. The plan's D1′ row also mentions sealing and reference retrieval; they
  are behaviour, not schemas, and are left for a later reference rebuild (see
  `docs/porting/ai-scientist-v3.md`).
- Venue briefs / LaTeX templates referenced by the venue YAMLs (`src/templates/paper_venues/*`,
  `templates/iclr`, `templates/alife`): the example YAMLs are kept only as structure examples.

## 2026-11-27 — review fixes (same upstream commit `f8ae47d324edcb6c0d430552f1c7729748c0d411`)

- **Trailing newlines.** Python validators (`re.search`, as used by python-jsonschema) let `$` match
  before a final `\n`, so `"loss\n"`, `"idea_1\n"` or a venue name `"iclr\n"` passed the anchored
  patterns, while ECMA-262 validators and upstream (`fullmatch` / `\Z`, or a slug normalizer) reject or
  never produce them. Every anchored pattern (`idea_id`, rubric `id` and `type`, evidence `name`,
  venue `name`, `relativePath`) now sits next to `"not": {"pattern": "\\n"}`; noted in each `$comment`.
- **Rubric `type` (idea_bundle, target_rubrics) — Orange is stricter than upstream.** Upstream's
  `normalize_target_rubrics()` keeps any non-empty string (stripped and lower-cased, e.g.
  `code-check`); the schemas allow only `^[a-z0-9_]+$`. The description that claimed otherwise was
  corrected; the tightening is stated in the field description and the `$comment`.
- **Venue `page_budget.body_columns`** no longer accepts `null` (upstream computes
  `int(raw.get("body_columns", 1))`, which raises `TypeError` on `null`); omitting it still means 1.
- **Venue `$comment`** now records that integer-valued floats such as `9.0` pass the schema's
  `integer` type but are rejected upstream (`type(value) is int`), and no longer claims that rejecting
  booleans is "not expressible" (draft-07 `integer` already rejects them).
- **Copies shipped with skills.** The orange-core wheel packages `content/` but not `schemas/` or
  `third_party/`, so the two contracts the ported EvoSkills skills point the agent at were copied
  byte-for-byte into the skills, with the upstream license:
  `content/skills/adversarial-self-review/references/paper_review.schema.json`,
  `content/skills/paper-drafting/references/claims_grounding.schema.json` (the verbatim upstream file)
  and `content/skills/{adversarial-self-review,paper-drafting}/references/AI-Scientist-v3-LICENSE.txt`.
  `packages/orange-core/tests/porting/test_evoskills_port.py` keeps the copies identical to
  `schemas/third_party/ai-scientist-v3/`.
