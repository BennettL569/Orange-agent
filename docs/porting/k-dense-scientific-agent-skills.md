# Porting note — K-Dense Scientific Agent Skills

| | |
|---|---|
| Source | Scientific Agent Skills, https://github.com/K-Dense-AI/scientific-agent-skills |
| Upstream commit | `4c84072e38c381581b8217a314211d24cc20a4d3` (2026-11-30), retrieved 2026-12-04 |
| License | MIT, verified from the repository's `LICENSE.md` file at the commit ("Copyright (c) 2025 K-Dense Inc."); the ported skill declares `license: MIT license`, `skill-author: K-Dense Inc.` |
| Plan | §5.8 builtin skill seeds, D1′ "研究类 Skill" |
| Method | direct port (Markdown skill text, adapted; four reference files copied with a header) |
| Records | `third_party/scientific-agent-skills/` — `LICENSE`, `UPSTREAM.md` (files + sha256, files left out), `CHANGES.md` |
| Tests | `packages/orange-core/tests/porting/test_research_skills_port.py` |

## What was taken

| Upstream skill | Orange skill | Stage | Main adaptation |
|---|---|---|---|
| `skills/scientific-critical-thinking` (SKILL.md + `common_biases.md`, `logical_fallacies.md`, `statistical_pitfalls.md`, `experimental_design.md`) | `claim-appraisal` | `verify` | appraisal workflow rewritten for CS / AI / computational engineering; Orange rules (appraise only retrieved material, no invented numbers, the critique never changes scores or status, ask when a missing detail decides); the optional figure step (a Python script calling OpenRouter), the clinical risk-of-bias section and the instruction to add a citation to the user's manuscript removed |

The upstream asks to be cited when it materially contributed to a manuscript (Kassis et al., 2026,
arXiv:2609.00065). Orange does not add references on its own; the request is recorded in
`third_party/scientific-agent-skills/UPSTREAM.md` so the user can decide.

## What was checked and not taken, and why

- **Reference files** `core_capabilities.md` and `scientific_method.md` (duplicate the SKILL.md),
  `evidence_hierarchy.md` (the clinical evidence hierarchy and GRADE) and `review_sources.md` (clinical
  appraisal tools and their versions).
- **The other K-Dense skills** (176 at this commit, 121 of them with a `scripts/` folder: domain databases, lab instruments, bioinformatics, chemistry,
  clinical tools, figure generation …) — domain tools outside Orange's CS / AI / computational
  engineering focus, and most ship scripts or call paid APIs; Orange's builtin layer runs no scripts.
  The ideation and review skills (`scientific-brainstorming`, `hypothesis-generation`, `peer-review`,
  `scholar-evaluation`) overlap with `research-brainstorming`, `idea-tournament` and
  `adversarial-self-review`.
- **AutoResearchClaw's `.claude/skills`** were checked too: several carry K-Dense names without a
  per-skill provenance record, and they are tied to that project's pipeline — not ported
  (`docs/porting/autoresearchclaw.md`).
