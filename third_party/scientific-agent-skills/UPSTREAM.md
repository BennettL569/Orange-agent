# Upstream: K-Dense-AI/scientific-agent-skills

| Field | Value |
|---|---|
| Project | Scientific Agent Skills — a library of procedural knowledge for research agents, by K-Dense |
| Repository | https://github.com/K-Dense-AI/scientific-agent-skills |
| Commit | `4c84072e38c381581b8217a314211d24cc20a4d3` |
| Commit date | 2026-11-30T09:18:38Z ("chore: update security scan report [skip ci]") |
| Retrieved | 2026-12-04 (single files at the commit, raw.githubusercontent.com) |
| License | MIT — verified from the repository's `LICENSE.md` file at this commit (sha256 `09b02a3c9df3053c55531d503357a9c7cde275970e6c3ceaa1ddf5f0e90b40c1`, "Copyright (c) 2025 K-Dense Inc."); GitHub reports `MIT`; the ported skill declares `license: MIT license` and `skill-author: K-Dense Inc.` and ships no scripts |
| NOTICE | none — MIT has no NOTICE requirement; the repository has no NOTICE file at this commit |
| Port method | direct port of skill content (Markdown), adapted — plan §5.8 builtin skill seeds, D1′ "研究类 Skill" |

The upstream asks that work the skills materially contributed to cites: Kassis, T., Agarwal, V., He,
Y., Patel, D., & Brueckner, A. M. (2026). Scientific Agent Skills: A Library of Procedural Knowledge for
Research Agents. arXiv:2609.00065. Orange records this here and in `docs/porting/`; the skill itself
does not add references to the user's work (Orange's citation rules).

## Files ported (sha256 of the upstream file at the commit above)

| Upstream path | sha256 | Orange path (under `content/skills/`) |
|---|---|---|
| `LICENSE.md` | `09b02a3c9df3053c55531d503357a9c7cde275970e6c3ceaa1ddf5f0e90b40c1` | `third_party/scientific-agent-skills/LICENSE` and `claim-appraisal/LICENSE.txt` (verbatim) |
| `skills/scientific-critical-thinking/SKILL.md` | `563af70571b7dcd6a96bf2e303bedfdcba623b4e9f082d58f04aacbc961fdae4` | `claim-appraisal/SKILL.md` (adapted) |
| `skills/scientific-critical-thinking/references/common_biases.md` | `641e8e8e6dfadac1643ea8691b7d3e4e58cf013f134cd42c71301878096a5a39` | `claim-appraisal/references/common-biases.md` |
| `skills/scientific-critical-thinking/references/logical_fallacies.md` | `becfc5bfac7b831dca67cc442cd0fcb42d8eea527a6fc2921c1b704e592ff593` | `claim-appraisal/references/logical-fallacies.md` |
| `skills/scientific-critical-thinking/references/statistical_pitfalls.md` | `0c43204a0a81110cfeb7c982fa4caa89f274bdcebf096e09e5adfccf31241cb9` | `claim-appraisal/references/statistical-pitfalls.md` |
| `skills/scientific-critical-thinking/references/experimental_design.md` | `eca7e42025393984c07676f3d4bc354d217e5604dc2209c76215d31953a7c74c` | `claim-appraisal/references/experimental-design.md` |

## Files checked and not ported

| Upstream path | sha256 | Why |
|---|---|---|
| `skills/scientific-critical-thinking/references/core_capabilities.md` | `0f337b96aa2d7453433a17824368fbd0638b9469d4f90a5fd23f4167c9dee180` | duplicates the capability list of the SKILL.md |
| `skills/scientific-critical-thinking/references/scientific_method.md` | `5aa925b97c7a916f819dafc8b42a9c24e4bd3eb2836594e724f1e7f9ae75ea0f` | general overview, duplicates the SKILL.md |
| `skills/scientific-critical-thinking/references/evidence_hierarchy.md` | `534fbe991ecfb2d162f755004dc528118ce74a78862917c2911595a522d76e6c` | built on the clinical evidence hierarchy and GRADE; its general validity questions are covered by the SKILL.md and `experimental-design.md` |
| `skills/scientific-critical-thinking/references/review_sources.md` | `71e75106f36f3e69b28959ad1fec503ccdb21b7f5361ab230173e4812accbf62` | a list of clinical appraisal tools and their versions (RoB 2, ROBINS-I, QUADAS-3, AMSTAR 2, CONSORT …) |

`claim-appraisal` also has an Orange-authored `references/zh-CN.md`.

## Updating

Fetch the files at a newer commit, compare with the hashes above, port the relevant changes by hand,
bump `metadata.orange.version`, update this file and `CHANGES.md`, and regenerate
`content/skills/SHA256SUMS.json` (`uv run python -m orange_core.skills.manifest`).
