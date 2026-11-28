# Upstream: SakanaAI/AI-Scientist-v3

| Field | Value |
|---|---|
| Project | The Agentic Scientist (AI-Scientist-v3), Sakana AI |
| Repository | https://github.com/SakanaAI/AI-Scientist-v3 |
| Commit | `f8ae47d324edcb6c0d430552f1c7729748c0d411` |
| Commit date | 2026-11-20T17:33:25+01:00 ("Merge pull request #10 from SakanaAI/feat/paper-writing-style") |
| Retrieved | 2026-11-27 (shallow clone, `git clone --depth 1`) |
| License | Apache-2.0 — verified from the repository's `LICENSE` file at this commit (sha256 `420f6e94d4266a7628735be654b7a99ead74976feb9e99f50bd834d92d03b6e5`, "Copyright 2026 Sakana AI"); GitHub reports `apache-2.0`; `CITATION.cff` says `license: Apache-2.0` |
| NOTICE | none — the repository has no NOTICE file at this commit |
| Port method | direct port of contracts (schemas only; no code copied) — plan D1′ "契约 schema", M1a |
| Not to be confused with | SakanaAI/AI-Scientist (v1) and SakanaAI/AI-Scientist-v2, which use a custom RAIL-style license ("Other" on GitHub) and are ideas-only for Orange (plan D1′) |

Please cite the upstream work as given in its `CITATION.cff`: Lange, Grillotti, Yamada, Charakorn, Ha,
"The Agentic Scientist: Orchestrating Coding Agents for Automated Scientific (Co-)Discovery",
arXiv:2610.18933 (2026).

## Files used (sha256 of the upstream file at the commit above)

| Upstream path | sha256 | Became |
|---|---|---|
| `LICENSE` | `420f6e94d4266a7628735be654b7a99ead74976feb9e99f50bd834d92d03b6e5` | `third_party/AI-Scientist-v3/LICENSE`, `schemas/third_party/ai-scientist-v3/LICENSE`, `content/skills/{adversarial-self-review,paper-drafting}/references/AI-Scientist-v3-LICENSE.txt` (verbatim) |
| `src/agents/skills/write-paper/templates/claims_grounding.schema.json` | `d2e751eb5c2aca0ccd3a1ff56b55cea7946edf8b61d86c2328edf1603a04ad56` | `schemas/third_party/ai-scientist-v3/claims_grounding.schema.json`, `content/skills/paper-drafting/references/claims_grounding.schema.json` (verbatim) |
| `src/orchestrator/idea_bundle.py` | `aaf0531fb75d9beeeafa4b65af7e5ef3529a15fa7d38e5aa8309f84da0fea0d9` | read to derive `idea_bundle.schema.json`, `target_rubrics.schema.json` |
| `src/prompts/idea.md` | `0f0c5e91007ccbcafbe611e887da8c17a2c4cd591babf1a92a27ca71f6ffe74b` | read (agent-facing idea / rubric contract) |
| `src/agents/skills/create-idea/SKILL.md` | `0d1445fd52928ec7627b3eba29b9810ca82431c285b09c7a3e8c0699ec263eb9` | read (rubric `verification` shape) |
| `src/orchestrator/rubrics.py` | `b85d2527c50d18e33850fbc318d26e26e9aafb6bc3bae8b14518e695ce29bbff` | read only (`rubric_status.json` — not ported, see CHANGES.md) |
| `src/investigation/evaluation_evidence.py` | `1bf7433de72fa7aab462c748b6d05303ac03963a13e9f6e9268a6a6f8d71190c` | read to derive `evaluation_evidence.schema.json` |
| `src/prompts/shared/evaluator_evidence.md` | `8272afdbffd82a95444d500a6db66002c367b165041d927d6226a849256320d5` | read |
| `docs/evaluation_evidence.md` | `1a7c826c7cb3286be60fe55f6117208fe712f821febc2f9b65c2202fc6f2ef7f` | example copied to `examples/evaluation_evidence.example.json` |
| `src/prompts/paper_standalone.md` | `80821c51a5a99b24aa4371e94040bbeaa6e2d49388d6be411f270954fdf56f6a` | `claims_grounding.json` contract rules read; example copied |
| `src/orchestrator/paper_review.py` | `83e94330099b7fb06070b24e7eddc6142105ec1006f83a87f5ddcd0a1ca08aae` | read to derive `paper_review.schema.json` (also shipped as `content/skills/adversarial-self-review/references/paper_review.schema.json`) |
| `src/agents/skills/review-paper/SKILL.md` | `709c752dafd53070ded6cf0a305a3412fbc607662d756564acccdb2ffa6b1acd` | read (review output contract) |
| `src/orchestrator/paper_venues.py` | `f290a3933b84baab122e024ba61377604c22a3fc93084d0ca80b91dbc08e8afc` | read to derive `venue.schema.json` |
| `configs/venue/iclr.yaml` | `90c8b63e0d317f40c865641f8174b0ae0dc19605276f180036c39753e958d0fd` | `examples/venue.iclr.yaml` (verbatim) |
| `configs/venue/alife.yaml` | `d34f5eb64b1ddf97a0e284213d93b0f6652e2c5e4e556154c929810f0209bb30` | `examples/venue.alife.yaml` (verbatim) |
| `examples/circpack/idea_example.json` | `ba413d1913d1909315b1bc27aada0b0564b9333e4396db97982c63e3f20c4b6e` | `examples/idea_bundle.circpack.json` (verbatim) |
| `examples/circpack/rubrics_example.json` | `931fe43f516c4e338847e80b6eab747e43a500ad7525b2c43dc52893addf97ca` | `examples/target_rubrics.circpack.json` (verbatim) |
| `tests/paper/test_paper_review.py` | `f7cec51184b2df0996a5720c6778ce776e0eccd69c8a6b8db9add34c8229be55` | fixtures → `examples/paper_review.example.json`; invalid-payload cases translated into Orange tests |
| `tests/final_evaluation/test_evaluation_evidence.py` | `1a3064690e8cdfd7e584bc57fd37bb99fe2ca9d1510f6a4024bc5f06d9d4ca6a` | invalid-episode cases translated into Orange tests |

All `schemas/…` paths above are relative to `schemas/third_party/ai-scientist-v3/`.

## Updating

Re-clone at a newer commit, diff the files in the table, re-derive the schemas, update this file
(commit, date, hashes) and append to `CHANGES.md`. Never track `main`; pin a commit (plan D2/§5.16).
