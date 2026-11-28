# AI-Scientist-v3 contract schemas (ported)

JSON Schemas (draft-07) for the artifact contracts of
[SakanaAI/AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3) at commit
`f8ae47d324edcb6c0d430552f1c7729748c0d411`, licensed Apache-2.0 (Copyright 2026 Sakana AI; a copy of
the license is in `LICENSE` next to this file and in `third_party/AI-Scientist-v3/LICENSE`).
Plan reference: D1′ row "契约 schema" (milestone M1a). Only the contracts are ported; no upstream
code is copied into Orange.

| File | Upstream source | How it was ported |
|---|---|---|
| `claims_grounding.schema.json` | `src/agents/skills/write-paper/templates/claims_grounding.schema.json` | verbatim copy (byte-identical) |
| `idea_bundle.schema.json` | `src/orchestrator/idea_bundle.py` `normalize_idea_bundle`, `src/prompts/idea.md` | restated from Python as JSON Schema |
| `target_rubrics.schema.json` | `src/orchestrator/idea_bundle.py` `normalize_target_rubrics`, `src/prompts/idea.md` | restated from Python as JSON Schema |
| `evaluation_evidence.schema.json` | `src/investigation/evaluation_evidence.py`, `src/prompts/shared/evaluator_evidence.md`, `docs/evaluation_evidence.md` | restated from Python as JSON Schema |
| `paper_review.schema.json` | `src/orchestrator/paper_review.py` (Pydantic models + `validate_review_payload`), `src/agents/skills/review-paper/SKILL.md` | restated as JSON Schema |
| `venue.schema.json` | `src/orchestrator/paper_venues.py` `parse_venue_spec`, `configs/venue/*.yaml` | restated as JSON Schema for the decoded YAML mapping |
| `examples/idea_bundle.circpack.json` | `examples/circpack/idea_example.json` | verbatim copy |
| `examples/target_rubrics.circpack.json` | `examples/circpack/rubrics_example.json` | verbatim copy |
| `examples/venue.iclr.yaml`, `examples/venue.alife.yaml` | `configs/venue/iclr.yaml`, `configs/venue/alife.yaml` | verbatim copies |
| `examples/evaluation_evidence.example.json` | example in `docs/evaluation_evidence.md` | copied from the doc |
| `examples/claims_grounding.example.json` | contract example in `src/prompts/paper_standalone.md` | copied from the prompt |
| `examples/paper_review.example.json` | `MAJOR` / `MINOR` / `_review()` fixtures in `tests/paper/test_paper_review.py` | assembled from the test fixtures |

Every derived schema carries a `$comment` naming its upstream source and listing the rules that
JSON Schema cannot express (those stay enforced only by upstream code, and must be enforced by
Orange code if Orange adopts the contract). The `$id` URIs use the placeholder host
`orange.local`; they are identifiers, not URLs that resolve.

How Orange's research-point card and venue profiles map onto these contracts is documented in
`docs/porting/ai-scientist-v3.md`. Change log: `third_party/AI-Scientist-v3/CHANGES.md`.
Tests: `packages/orange-core/tests/porting/test_ai_scientist_v3_schemas.py`.

`schemas/` is not packaged in the orange-core wheel. The two contracts that ported skills use are
therefore also shipped inside those skills, byte-identical (checked by
`packages/orange-core/tests/porting/test_evoskills_port.py`):
`content/skills/adversarial-self-review/references/paper_review.schema.json` and
`content/skills/paper-drafting/references/claims_grounding.schema.json`, each next to
`references/AI-Scientist-v3-LICENSE.txt`. Edit the schema here, then copy it there.
