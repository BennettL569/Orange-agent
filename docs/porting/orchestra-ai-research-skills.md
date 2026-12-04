# Porting note — Orchestra Research AI-Research-SKILLs

| | |
|---|---|
| Source | AI-Research-SKILLs, https://github.com/Orchestra-Research/AI-Research-SKILLs |
| Upstream commit | `773a52944ba4747a18bd4ae9ade53fff041adcbc` (2026-06-16), retrieved 2026-12-04 |
| License | MIT, verified from the repository's `LICENSE` file at the commit ("Copyright (c) 2025 Claude AI Research Skills Contributors"); the two ported skills declare `license: MIT`, `author: Orchestra Research` |
| Plan | §5.8 builtin skill seeds ("K-Dense / Orchestra / AutoResearchClaw / PaperSpine：先做许可证核查再移植"), D1′ "研究类 Skill" |
| Method | direct port (Markdown skill text, adapted) |
| Records | `third_party/AI-Research-SKILLs/` — `LICENSE`, `UPSTREAM.md` (files + sha256), `CHANGES.md` |
| Tests | `packages/orange-core/tests/porting/test_research_skills_port.py` |

## What was taken

| Upstream skill | Orange skill (`content/skills/…`) | Stage | Main adaptation |
|---|---|---|---|
| `21-research-ideation/brainstorming-research-ideas` | `research-brainstorming` | `explore` | ten ideation lenses and the diverge → converge → refine workflow kept; Orange rules (tool-returned citations only, no invented numbers, ask the user, ideas become cards judged by Orange's checks, no code / installs / files); hand-off to `research-point-card` |
| `21-research-ideation/creative-thinking-for-research` | `creative-research-thinking` | `explore` | eight creativity frameworks and the combined protocol kept; same Orange rules; hand-off to `research-brainstorming`, `idea-tournament` and cards |

Both are offered to the model (stage `explore`, no scripts). They complement `idea-tournament`
(comparing finished ideas) and `research-point-card` (writing them down).

## What was checked and not taken, and why

- **The other 21 skill groups** (96 skills at this commit: training, inference, fine-tuning, distributed systems, evaluation
  harnesses, MLOps …) — tool and library guides for running ML code, outside Orange's builtin layer,
  and many ship scripts; Orange's builtin skills stay script-free.
- **The paper-writing skills** (`20-ml-paper-writing` and related) — overlap with Orange's writing job,
  whose prompts and checks (citation gate, ledger numbers, AI-use disclosure) decide what is written;
  can be revisited as reference material later.
