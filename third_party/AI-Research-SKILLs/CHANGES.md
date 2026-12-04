# Changes made by Orange to material from Orchestra-Research/AI-Research-SKILLs

Upstream commit: `773a52944ba4747a18bd4ae9ade53fff041adcbc` (see `UPSTREAM.md`). License: MIT. Each modified file says at its top
that it was modified.

## 2026-12-04 — initial port of two research-ideation skills

### Common to both skills

- **Renamed** to Orange names that do not collide with upstream or other builtin skills:
  `brainstorming-research-ideas` → `research-brainstorming`, `creative-thinking-for-research` →
  `creative-research-thinking`.
- **Front matter** rewritten for Orange (plan §5.8): bilingual (English + Chinese) `description` of at
  most 1024 characters; `license` names the upstream and `LICENSE.txt`; upstream `version`, `author`,
  `tags` and `dependencies` removed; `metadata.orange.stage: explore`, `min-version`, `version`,
  `source: "AI-Research-SKILLs@<commit>"` and `upstream-path` added.
- **Attribution header** added below the title; `LICENSE.txt` (the upstream MIT license, verbatim)
  added to each skill folder, because `content/` ships inside the orange-core wheel and
  `third_party/` does not.
- **"Orange rules" section** added at the top, overriding the upstream text: cite only works returned
  by Orange's literature tools in the session (the historical examples are illustrations, not
  sources); no invented numbers; ask the user instead of guessing goal, constraints and venue tier;
  ideas become research-point cards judged by Orange's novelty check, panel and verification; the
  skill runs no code, installs nothing and writes no files.
- **"How this fits Orange" section** added (relation to `idea-tournament`, `research-point-card` and
  each other).
- **References to other skill collections replaced**: `scientific-skills:literature-review` → Orange's
  literature tools; "domain-specific skills" → Orange's verification and the card's validation plan;
  the brainstorm skill is named by its Orange name.
- **Agent steps that kept files** ("maintain a written list") changed to lists in the conversation.
- The upstream body is otherwise unchanged.
- An Orange-authored `references/zh-CN.md` was added to each skill.

### research-brainstorming (from brainstorming-research-ideas)

- "Do NOT use" list: the methodology and literature bullets now point to Orange's verification,
  skill `claim-appraisal` and the literature tools.
- Usage instructions, step 6: kept ideas are written as research-point cards with the user's agreement.

### creative-research-thinking (from creative-thinking-for-research)

- "Do NOT use" list and "Relationship to Brainstorm skill": Orange skill names.
- Usage instructions, steps 5 and 7: the running list lives in the answers; the hand-off goes to
  `research-brainstorming` and then to research-point cards.
