# Upstream: Orchestra-Research/AI-Research-SKILLs

| Field | Value |
|---|---|
| Project | AI Research Skills — a library of research skills for AI agents, by Orchestra Research |
| Repository | https://github.com/Orchestra-Research/AI-Research-SKILLs |
| Commit | `773a52944ba4747a18bd4ae9ade53fff041adcbc` |
| Commit date | 2026-06-16T01:36:40Z ("release: v1.7.2 — ship Qoder agent auto-detection to npm") |
| Retrieved | 2026-12-04 (single files at the commit, raw.githubusercontent.com) |
| License | MIT — verified from the repository's `LICENSE` file at this commit (sha256 `80b5899a9ab121a2d4aae63724f0c11defba7f23da487086932bb9abfb0f2a00`, "Copyright (c) 2025 Claude AI Research Skills Contributors"); GitHub reports `MIT`; both ported skills declare `license: MIT` and `author: Orchestra Research` in their front matter and ship no scripts |
| NOTICE | none — MIT has no NOTICE requirement; the repository has no NOTICE file at this commit |
| Port method | direct port of skill content (Markdown), adapted — plan §5.8 builtin skill seeds, D1′ "研究类 Skill" |

## Files ported (sha256 of the upstream file at the commit above)

| Upstream path | sha256 | Orange path (under `content/skills/`) |
|---|---|---|
| `LICENSE` | `80b5899a9ab121a2d4aae63724f0c11defba7f23da487086932bb9abfb0f2a00` | `third_party/AI-Research-SKILLs/LICENSE` and `<skill>/LICENSE.txt` in each ported skill (verbatim) |
| `21-research-ideation/brainstorming-research-ideas/SKILL.md` | `8422a1a6dc0a88d05f02b9fbe0f8c2ae06a77024856d18125efa13d19d855d46` | `research-brainstorming/SKILL.md` |
| `21-research-ideation/creative-thinking-for-research/SKILL.md` | `ec111f9236d7f9d72c895cebbf0f534ac93f4249172607559ad4bf92aefc5310` | `creative-research-thinking/SKILL.md` |

Each ported skill also has an Orange-authored `references/zh-CN.md`.

## Updating

Fetch the two files at a newer commit, compare with the hashes above, port the relevant changes by
hand, bump `metadata.orange.version` of the affected skills, update this file and `CHANGES.md`, and
regenerate `content/skills/SHA256SUMS.json` (`uv run python -m orange_core.skills.manifest`).
